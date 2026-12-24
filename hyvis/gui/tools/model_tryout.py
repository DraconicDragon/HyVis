"""
model_tryout.py — Standalone multi-image model tryout and filter sandbox window.
"""

from __future__ import annotations

import gc
import logging
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageOps, UnidentifiedImageError
from PySide6.QtCore import (
    QAbstractTableModel,
    QEasingCurve,
    QEvent,
    QModelIndex,
    QObject,
    QParallelAnimationGroup,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QRunnable,
    QSortFilterProxyModel,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QSplitter,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from vibe.results import TagResult

from hyvis.config import AppConfig, OutputFilterConfig
from hyvis.gui.base_widgets import (
    AppButton,
    Divider,
    FloatSpinBox,
    SemanticLabel,
    install_smooth_scroll,
)
from hyvis.gui.dialogs import AppMessageDialog
from hyvis.gui.schema_binding import set_combo_value
from hyvis.gui.theme import AppIcon, ButtonSize, ButtonVariant, TextRole, ThemeProperty, ThemeSubscriberMixin
from hyvis.gui.widgets import PathPickerWidget, SectionCard
from hyvis.tag_filter import build_transform_pipeline, compile_output_filter, extract_tags, resolve_effective_thresholds

logger = logging.getLogger(__name__)

FilterMode = Literal["hyvis_config", "sandbox"]
RowStatusKind = Literal["emitted", "below_threshold", "excluded", "category_filtered", "cap_limit"]

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_EMPTY_INDEX = QModelIndex()
_INSPECT_FLOOR_SCORE = 0.02

_IMAGE_FILE_FILTER = (
    "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tiff *.tif *.jxl *.avif *.heic *.heif *.ico *.qoi);;All Files (*)"
)
_KNOWN_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv", ".wmv", ".ts", ".mts", ".ogv"}
)


# region Data Models & Helpers


ModelKey = tuple[str, str | None, str | None, str, str, str | None]


@dataclass(slots=True)
class _TryoutItem:
    path: Path
    status: Literal["pending", "running", "done", "error"] = "pending"
    error_msg: str = ""


@dataclass(slots=True)
class _CachedInference:
    raw_result: TagResult
    elapsed_ms: float
    width: int
    height: int
    fmt_name: str
    is_animated: bool = False


@dataclass(frozen=True, slots=True)
class TryoutTagRow:
    display_tag: str
    raw_tag: str
    category: str
    score: float
    threshold: float | None
    status_kind: RowStatusKind
    status_text: str


def _norm_tag(text: str) -> str:
    return text.strip().lower().replace("_", " ")


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024**2:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024**3:
        return f"{num_bytes / (1024**2):.1f} MB"
    return f"{num_bytes / (1024**3):.2f} GB"


def _pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    qimg = QImage(
        rgba.tobytes("raw", "RGBA"),
        rgba.width,
        rgba.height,
        rgba.width * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()
    return QPixmap.fromImage(qimg)


def _load_preview_pixmap(path: Path, *, max_side: int = 4096) -> tuple[tuple[QPixmap, ...], int, int, str, bool]:
    """Decode image via Pillow (+ JXL/HEIF plugins) and build a Lanczos mipmap pyramid for sharp downscaling."""
    from hyvis.video.extractor import _ensure_pillow_plugins

    _ensure_pillow_plugins()
    with Image.open(path) as img:
        orig_w, orig_h = img.size
        fmt = str(img.format or path.suffix.lstrip(".") or "image").upper()
        is_anim = bool(getattr(img, "is_animated", False)) or int(getattr(img, "n_frames", 1)) > 1
        upright = ImageOps.exif_transpose(img)
        if max(upright.size) > max_side:
            upright = upright.copy()
            upright.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        if upright.mode != "RGBA":
            upright = upright.convert("RGBA")

        mips: list[QPixmap] = [_pil_to_qpixmap(upright)]
        cur = upright
        while max(cur.size) > 384:
            nw = max(1, cur.width // 2)
            nh = max(1, cur.height // 2)
            cur = cur.resize((nw, nh), Image.Resampling.LANCZOS)
            mips.append(_pil_to_qpixmap(cur))

        return tuple(mips), orig_w, orig_h, fmt, is_anim


def _slice_raw_result(raw_result: TagResult, min_score: float) -> TagResult:
    """Return a compact TagResult containing only predictions >= min_score using C-level NumPy masking."""
    if raw_result.is_array_backed and raw_result._scores is not None:
        return raw_result.select_by_mask(raw_result._scores >= min_score)
    return raw_result.filter(lambda _tag, score, _cat: score >= min_score)


def _evaluate_tryout_rows(
    session: Any,
    raw_result: TagResult,
    output_filter: OutputFilterConfig,
    *,
    include_dropped: bool,
) -> tuple[list[TryoutTagRow], int]:
    """
    Run HyVis exact VRT pipeline + Two-Stage extractor over `raw_result`.
    Returns `(rows, emitted_count)`.
    """
    compiled = compile_output_filter(output_filter)
    threshold_map, fallback = resolve_effective_thresholds(session, output_filter)
    pipeline = build_transform_pipeline(session, output_filter)

    filtered_result = pipeline(raw_result)
    emitted_records = extract_tags(filtered_result, output_filter=compiled)

    rows: list[TryoutTagRow] = []
    emitted_norms: set[str] = set()
    passed_norms: set[str] = set()

    for cat_entries in filtered_result.categories.values():
        for entry in cat_entries:
            passed_norms.add(_norm_tag(entry.tag))

    for rec in emitted_records:
        emitted_norms.add(_norm_tag(rec.raw_tag))
        thresh = threshold_map.get(rec.raw_tag, threshold_map.get(_norm_tag(rec.raw_tag), fallback))
        rows.append(
            TryoutTagRow(
                display_tag=rec.prefixed_tag,
                raw_tag=rec.raw_tag,
                category=rec.category,
                score=float(rec.score),
                threshold=thresh,
                status_kind="emitted",
                status_text="Emitted",
            )
        )

    emitted_count = len(rows)
    if not include_dropped:
        return rows, emitted_count

    # Also track pre-replacement Stage 1 survivors so replaced tags are not marked as dropped
    if output_filter.tag_replacements:
        no_replace_filter = output_filter.model_copy(
            update={"tag_replacements": {}, "category_tag_prefix_mapping": {}, "tag_prefix_overrides": {}}
        )
        for rec in extract_tags(filtered_result, output_filter=no_replace_filter):
            emitted_norms.add(_norm_tag(rec.raw_tag))

    candidates = _slice_raw_result(raw_result, _INSPECT_FLOOR_SCORE)
    allowed_cats = output_filter.allowed_categories
    for cat_name, entries in candidates.categories.items():
        for entry in entries:
            norm = _norm_tag(entry.tag)
            if norm in emitted_norms:
                continue

            thresh = threshold_map.get(entry.tag, threshold_map.get(norm, fallback))
            if norm in compiled.exclude_set:
                kind: RowStatusKind = "excluded"
                label = "Excluded"
            elif norm not in compiled.include_set and allowed_cats is not None and cat_name not in allowed_cats:
                kind = "category_filtered"
                label = "Category filtered"
            elif norm in passed_norms:
                kind = "cap_limit"
                label = "Cap limit"
            else:
                kind = "below_threshold"
                label = "Below threshold"

            rows.append(
                TryoutTagRow(
                    display_tag=entry.tag,
                    raw_tag=entry.tag,
                    category=cat_name,
                    score=float(entry.score),
                    threshold=thresh,
                    status_kind=kind,
                    status_text=label,
                )
            )

    return rows, emitted_count


# endregion


# region Background Workers


class _ModelLoadSignals(QObject):
    success = Signal(object, tuple)  # (ModelSession, ModelKey)
    error = Signal(str)


class _ModelLoadWorker(QRunnable):
    """Loads a vibe ModelSession in a background thread."""

    def __init__(self, key: ModelKey, *, auto_download: bool) -> None:
        super().__init__()
        self.key = key
        self.auto_download = auto_download
        self.signals = _ModelLoadSignals()

    def run(self) -> None:
        model_id, variant_id, backend, device, precision, source = self.key
        try:
            import vibe

            kwargs: dict[str, Any] = {
                "source": source,
                "device": device,
                "precision": precision,
                "auto_download": self.auto_download,
            }
            if backend is not None:
                kwargs["backend"] = backend
            if variant_id is not None:
                kwargs["variant"] = variant_id

            session = vibe.load(model_id, **kwargs)
            self.signals.success.emit(session, self.key)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class _TryoutInferSignals(QObject):
    item_started = Signal(str)
    item_done = Signal(str, object, float)  # (path_str, TagResult, elapsed_ms)
    item_error = Signal(str, str)  # (path_str, error_msg)
    finished = Signal(bool)  # cancelled


class _TryoutInferWorker(QRunnable):
    """Runs batched inference via session.infer_batches() on a background thread."""

    def __init__(
        self,
        session: Any,
        paths: list[Path],
        *,
        batch_size: int = 1,
        ffmpeg_fallback: bool = True,
    ) -> None:
        super().__init__()
        self.session = session
        self.paths = list(paths)
        self.batch_size = max(1, int(batch_size))
        self.ffmpeg_fallback = ffmpeg_fallback
        self.signals = _TryoutInferSignals()

    def run(self) -> None:
        from vibe.exceptions import InferenceCancelled

        def _fallback_loader(path: Path, orig_exc: Exception) -> Image.Image:
            if not self.ffmpeg_fallback or not isinstance(orig_exc, UnidentifiedImageError):
                raise orig_exc
            from hyvis.video.extractor import decode_image_ffmpeg_fallback

            return decode_image_ffmpeg_fallback(path)

        cancelled = False
        path_strs = [str(p) for p in self.paths]
        if path_strs:
            self.signals.item_started.emit(path_strs[0])

        try:
            batches = self.session.infer_batches(
                self.paths,
                refs=path_strs,
                batch_size=self.batch_size,
                on_item_error="record",
                image_fallback_loader=_fallback_loader if self.ffmpeg_fallback else None,
            )
            try:
                t_batch0 = time.perf_counter()
                for chunk in batches:
                    elapsed_ms = (time.perf_counter() - t_batch0) * 1000.0
                    per_item_ms = elapsed_ms / max(1, len(chunk.items) + len(chunk.errors))

                    for err in chunk.errors:
                        self.signals.item_error.emit(str(err.input_ref), err.message)

                    for item in chunk.items:
                        res = item.result
                        if not isinstance(res, TagResult):
                            self.signals.item_error.emit(
                                str(item.input_ref),
                                f"Expected TagResult from tagger model, got {type(res).__name__}",
                            )
                        else:
                            self.signals.item_done.emit(str(item.input_ref), res, per_item_ms)

                    t_batch0 = time.perf_counter()
            finally:
                batches.close()
        except InferenceCancelled:
            cancelled = True
        except Exception as exc:
            for ps in path_strs:
                self.signals.item_error.emit(ps, str(exc))
        finally:
            self.signals.finished.emit(cancelled)


# endregion


# region Table Model, Drawer & Preview Widget


class TryoutResultsModel(QAbstractTableModel):
    """Read-only table model displaying emitted and optional dropped TryoutTagRow entries."""

    COL_TAG = 0
    COL_CATEGORY = 1
    COL_SCORE = 2
    COL_THRESHOLD = 3
    COL_STATUS = 4

    _HEADERS = ("Tag", "Category", "Score", "Threshold", "Status")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[TryoutTagRow] = []
        self._status_colors: dict[RowStatusKind, QColor] = {}

    def set_theme_colors(self, *, success: str, muted: str, warning: str) -> None:
        self._status_colors = {
            "emitted": QColor(success),
            "below_threshold": QColor(muted),
            "excluded": QColor(warning),
            "category_filtered": QColor(warning),
            "cap_limit": QColor(warning),
        }
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(self._HEADERS) - 1))

    def set_rows(self, rows: list[TryoutTagRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def clear(self) -> None:
        self.set_rows([])

    def row_at(self, row_idx: int) -> TryoutTagRow | None:
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        return None

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _EMPTY_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _EMPTY_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(self._HEADERS)
        ):
            return self._HEADERS[section]
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_TAG:
                return row.display_tag
            if col == self.COL_CATEGORY:
                return row.category
            if col == self.COL_SCORE:
                return f"{row.score:.4f}"
            if col == self.COL_THRESHOLD:
                return f"{row.threshold:.4f}" if row.threshold is not None else "-"
            if col == self.COL_STATUS:
                return row.status_text
        elif role == SORT_ROLE:
            if col == self.COL_TAG:
                return row.display_tag.lower()
            if col == self.COL_CATEGORY:
                return row.category.lower()
            if col == self.COL_SCORE:
                return row.score
            if col == self.COL_THRESHOLD:
                return row.threshold if row.threshold is not None else -1.0
            if col == self.COL_STATUS:
                return (0 if row.status_kind == "emitted" else 1, row.status_text.lower())
        elif role == Qt.ItemDataRole.ForegroundRole:
            if col == self.COL_STATUS:
                return self._status_colors.get(row.status_kind)
            if row.status_kind != "emitted":
                return self._status_colors.get("below_threshold")
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == self.COL_TAG and row.display_tag != row.raw_tag:
                return f"Raw model tag: {row.raw_tag}"
        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (self.COL_SCORE, self.COL_THRESHOLD):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        return None


class TryoutResultsProxyModel(QSortFilterProxyModel):
    """Filters TryoutTagRow items by substring (space/underscore-insensitive) and category."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search_norm: str = ""
        self._category: str | None = None
        self.setSortRole(SORT_ROLE)

    def set_filters(self, search: str, category: str | None) -> None:
        self._search_norm = _norm_tag(search)
        self._category = category
        self.invalidateFilter()

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        del source_parent
        model = self.sourceModel()
        if not isinstance(model, TryoutResultsModel):
            return True
        row = model.row_at(source_row)
        if row is None:
            return True
        if self._category is not None and row.category != self._category:
            return False
        return not (
            self._search_norm
            and self._search_norm not in _norm_tag(row.display_tag)
            and self._search_norm not in _norm_tag(row.raw_tag)
        )


class _DrawerFrame(QFrame):
    """Opaque overlay panel that consumes mouse clicks so they never bubble out or leak underneath."""

    def mousePressEvent(self, event: QMouseEvent) -> None:
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        event.accept()


class _TopBarDragFilter(QObject):
    """Enables native window dragging from empty areas or labels on the top bar."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
            and isinstance(obj, QWidget)
        ):
            child = obj.childAt(event.position().toPoint())
            if child is not None and not isinstance(child, QLabel):
                return False
            win = obj.window()
            win_handle = win.windowHandle() if win else None
            if win_handle and win_handle.startSystemMove():
                return True
        return super().eventFilter(obj, event)


class _ImagePreviewBox(QFrame):
    """Smooth zoom/pan image viewer with Lanczos mipmaps, cursor wheel zoom, drag pan, and double-click Fit/100%."""

    files_dropped = Signal(list)
    zoom_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._mips: tuple[QPixmap, ...] = ()
        self._img_w: int = 0
        self._img_h: int = 0
        self._scale: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._dragging: bool = False
        self._drag_start = QPointF()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        self._placeholder_label = SemanticLabel(
            'Drop image(s) here or click "Add Images..."',
            role=TextRole.MUTED,
            parent=self,
        )
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._placeholder_label, stretch=1)

    def set_mips(self, mips: tuple[QPixmap, ...], placeholder: str = "") -> None:
        self._mips = mips
        self._dragging = False
        if not mips or mips[0].isNull():
            self._mips = ()
            self._img_w = 0
            self._img_h = 0
            self._scale = 1.0
            self._pan_x = 0.0
            self._pan_y = 0.0
            self._placeholder_label.setText(placeholder or 'Drop image(s) here or click "Add Images..."')
            self._placeholder_label.setVisible(True)
            self.unsetCursor()
        else:
            self._img_w = mips[0].width()
            self._img_h = mips[0].height()
            self._scale = 1.0
            self._pan_x = 0.0
            self._pan_y = 0.0
            self._placeholder_label.setVisible(False)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.update()
        self.zoom_changed.emit(self.zoom_percent())

    def _base_box(self) -> tuple[float, float, float]:
        if not self._mips or self._img_w <= 0 or self._img_h <= 0:
            return 0.0, 0.0, 1.0
        sw = max(1.0, float(self.width() - 8))
        sh = max(1.0, float(self.height() - 8))
        fit = min(sw / self._img_w, sh / self._img_h, 1.0)
        return self._img_w * fit, self._img_h * fit, fit

    def _select_mip(self, draw_w: float, draw_h: float) -> QPixmap:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        need_w = draw_w * dpr
        need_h = draw_h * dpr
        for mip in reversed(self._mips):
            if mip.width() >= need_w and mip.height() >= need_h:
                return mip
        return self._mips[0]

    def zoom_percent(self) -> int:
        if not self._mips:
            return 100
        _, _, fit = self._base_box()
        return round(self._scale * fit * 100)

    def reset_fit(self) -> None:
        self._scale = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self.update()
        self.zoom_changed.emit(self.zoom_percent())

    def set_actual_size(self) -> None:
        _, _, fit = self._base_box()
        if fit <= 0.0:
            return
        self._scale = min(20.0, max(1.0, 1.0 / fit)) if fit < 0.99 else 2.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self.update()
        self.zoom_changed.emit(self.zoom_percent())

    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        if not self._mips:
            return
        base_w, base_h, _ = self._base_box()
        if base_w <= 0.0 or base_h <= 0.0:
            return

        draw_w = base_w * self._scale
        draw_h = base_h * self._scale
        cx = (self.width() / 2.0) + self._pan_x
        cy = (self.height() / 2.0) + self._pan_y
        target = QRectF(cx - (draw_w / 2.0), cy - (draw_h / 2.0), draw_w, draw_h)
        pix = self._select_mip(draw_w, draw_h)

        painter = QPainter(self)
        painter.setClipRect(self.rect().adjusted(2, 2, -2, -2))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(target, pix, QRectF(pix.rect()))

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self._mips:
            self.update()
            self.zoom_changed.emit(self.zoom_percent())

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._mips:
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        event.accept()

        cursor_x = event.position().x() - (self.width() / 2.0)
        cursor_y = event.position().y() - (self.height() / 2.0)

        old_scale = self._scale
        factor = 1.16 ** (delta / 120.0)
        next_scale = min(20.0, max(0.2, old_scale * factor))
        ratio = next_scale / old_scale

        self._pan_x = cursor_x - (cursor_x - self._pan_x) * ratio
        self._pan_y = cursor_y - (cursor_y - self._pan_y) * ratio
        self._scale = next_scale
        self.update()
        self.zoom_changed.emit(self.zoom_percent())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._mips and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start = event.position() - QPointF(self._pan_x, self._pan_y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            delta = event.position() - self._drag_start
            self._pan_x = delta.x()
            self._pan_y = delta.y()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._mips else Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._mips and event.button() == Qt.MouseButton.LeftButton:
            if abs(self._scale - 1.0) < 0.05:
                self.set_actual_size()
            else:
                self.reset_fit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime and mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if not mime or not mime.hasUrls():
            event.ignore()
            return
        paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


# endregion


# region Main Tryout Widget & Dialog


class ModelTryoutWidget(ThemeSubscriberMixin, QWidget):
    """Reusable multi-image model inference & filter sandbox widget."""

    session_changed = Signal()

    def __init__(
        self,
        *,
        config_provider: Callable[[], AppConfig] | None = None,
        initial_model_index: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config_provider = config_provider
        self._selected_model_index: int | None = initial_model_index if config_provider else None
        self._is_syncing_ui: bool = False
        self._is_closing: bool = False

        self._session: Any = None
        self._loaded_key: ModelKey | None = None
        self._active_load_worker: _ModelLoadWorker | None = None
        self._active_infer_worker: _TryoutInferWorker | None = None

        self._items: list[_TryoutItem] = []
        self._raw_cache: dict[tuple[str, ModelKey], _CachedInference] = {}
        self._pixmap_cache: dict[str, tuple[tuple[QPixmap, ...], int, int, str, bool]] = {}

        self._drawer_expanded: bool = True
        self._drawer_slide_anim = QPropertyAnimation(self)
        self._drawer_slide_anim.setDuration(120)
        self._drawer_slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._drawer_fade_anim = QPropertyAnimation(self)
        self._drawer_fade_anim.setDuration(120)
        self._drawer_fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._drawer_anim_group = QParallelAnimationGroup(self)
        self._drawer_anim_group.addAnimation(self._drawer_slide_anim)
        self._drawer_anim_group.addAnimation(self._drawer_fade_anim)
        self._drawer_anim_group.finished.connect(self._on_drawer_anim_finished)
        self._drawer_opacity_effect: QGraphicsOpacityEffect | None = None

        self._config_refresh_timer = QTimer(self)
        self._config_refresh_timer.setSingleShot(True)
        self._config_refresh_timer.setInterval(150)
        self._config_refresh_timer.timeout.connect(self._reapply_filters)

        self.setAcceptDrops(True)
        self._setup_ui()
        self._populate_model_ids()
        self.sync_from_config(select_model_index=initial_model_index if config_provider else None)
        self.refresh_theme()

        self._top_drag_filter = _TopBarDragFilter(self)
        self.top_bar_widget.installEventFilter(self._top_drag_filter)

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        QTimer.singleShot(0, self._reposition_drawer)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Draggable Top Session Bar
        self.top_bar_widget = QWidget(self)
        top_bar = QHBoxLayout(self.top_bar_widget)
        top_bar.setContentsMargins(12, 8, 12, 8)
        top_bar.setSpacing(8)

        self.drawer_toggle_btn = AppButton(
            "☰ Model Settings ▴",
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.SM,
            parent=self.top_bar_widget,
        )
        self.drawer_toggle_btn.setToolTip("Collapse model settings drawer")
        self.drawer_toggle_btn.clicked.connect(self._toggle_drawer)
        top_bar.addWidget(self.drawer_toggle_btn)

        self.session_status_lbl = SemanticLabel(
            "Not loaded", role=TextRole.MUTED, parent=self.top_bar_widget, word_wrap=False
        )
        top_bar.addWidget(self.session_status_lbl, stretch=1)

        self.load_btn = AppButton(
            "Load Model",
            variant=ButtonVariant.PRIMARY,
            size=ButtonSize.SM,
            parent=self.top_bar_widget,
        )
        self.load_btn.clicked.connect(self._on_load_clicked)
        top_bar.addWidget(self.load_btn)

        self.unload_btn = AppButton(
            "Unload",
            variant=ButtonVariant.DANGER_GHOST,
            size=ButtonSize.SM,
            parent=self.top_bar_widget,
        )
        self.unload_btn.setEnabled(False)
        self.unload_btn.clicked.connect(self._on_unload_clicked)
        top_bar.addWidget(self.unload_btn)

        root.addWidget(self.top_bar_widget)
        root.addWidget(Divider(self))

        # 2. Body Host (edge-to-edge so flyout slides cleanly over the left margin)
        self._body_host = QWidget(self)
        body_layout = QVBoxLayout(self._body_host)
        body_layout.setContentsMargins(12, 10, 12, 10)
        body_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal, self._body_host)
        splitter.setChildrenCollapsible(False)

        # Left Pane: Test Files Tree + Image Preview
        left_pane = QWidget(splitter)
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        files_bar = QHBoxLayout()
        files_bar.setSpacing(6)
        files_bar.addWidget(QLabel("<b>Test Files</b>", left_pane))
        files_bar.addStretch(1)

        self.add_files_btn = AppButton(
            "Add Images...",
            icon=AppIcon.FILE_OPEN,
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.SM,
            parent=left_pane,
        )
        self.add_files_btn.clicked.connect(self._on_add_files_clicked)
        files_bar.addWidget(self.add_files_btn)

        self.remove_file_btn = AppButton(
            "Remove",
            icon=AppIcon.DELETE,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.SM,
            parent=left_pane,
        )
        self.remove_file_btn.setEnabled(False)
        self.remove_file_btn.clicked.connect(self._on_remove_selected_file)
        files_bar.addWidget(self.remove_file_btn)

        self.clear_files_btn = AppButton(
            "Clear",
            variant=ButtonVariant.GHOST,
            size=ButtonSize.SM,
            parent=left_pane,
        )
        self.clear_files_btn.setEnabled(False)
        self.clear_files_btn.clicked.connect(self._on_clear_files)
        files_bar.addWidget(self.clear_files_btn)
        left_layout.addLayout(files_bar)

        self.files_tree = QTreeWidget(left_pane)
        self.files_tree.setMaximumHeight(135)
        self.files_tree.setHeaderHidden(True)
        self.files_tree.setRootIsDecorated(False)
        self.files_tree.setUniformRowHeights(True)
        self.files_tree.setColumnCount(2)
        self.files_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.files_tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        f_hdr = self.files_tree.header()
        f_hdr.setStretchLastSection(False)
        f_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        f_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.files_tree.currentItemChanged.connect(self._on_tree_current_changed)
        install_smooth_scroll(self.files_tree)
        left_layout.addWidget(self.files_tree)

        self.preview_box = _ImagePreviewBox(left_pane)
        self.preview_box.files_dropped.connect(self.add_files)
        self.preview_box.zoom_changed.connect(lambda _z: self._update_preview_meta_label())
        left_layout.addWidget(self.preview_box, stretch=1)

        self.preview_meta_lbl = SemanticLabel("", role=TextRole.SECONDARY, parent=left_pane)
        left_layout.addWidget(self.preview_meta_lbl)

        splitter.addWidget(left_pane)

        # Right Pane: Filters + Tag Results
        right_pane = QWidget(splitter)
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        self.filter_card = SectionCard("Filter & Threshold Preview", parent=right_pane)
        filter_outer = QVBoxLayout()
        filter_outer.setContentsMargins(0, 0, 0, 0)
        filter_outer.setSpacing(6)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_row.addWidget(QLabel("Mode:", self.filter_card))

        self.filter_mode_combo = QComboBox(self.filter_card)
        if self._config_provider is not None:
            self.filter_mode_combo.addItem("Active HyVis Config", userData="hyvis_config")
        self.filter_mode_combo.addItem("Quick Sandbox", userData="sandbox")
        self.filter_mode_combo.currentIndexChanged.connect(self._on_filter_mode_changed)
        mode_row.addWidget(self.filter_mode_combo, stretch=1)

        self.refresh_cfg_btn = AppButton(
            "Re-apply",
            icon=AppIcon.REFRESH,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.SM,
            parent=self.filter_card,
        )
        self.refresh_cfg_btn.setToolTip("Re-apply the active filter settings to cached predictions.")
        self.refresh_cfg_btn.clicked.connect(self._reapply_filters)
        mode_row.addWidget(self.refresh_cfg_btn)
        filter_outer.addLayout(mode_row)

        # Sandbox Controls (visible only in "sandbox" mode)
        self.sandbox_widget = QWidget(self.filter_card)
        sb_form = QFormLayout(self.sandbox_widget)
        sb_form.setContentsMargins(0, 4, 0, 0)
        sb_form.setSpacing(6)

        sb_row1 = QHBoxLayout()
        sb_row1.setSpacing(10)
        self.sb_thresh_spin = FloatSpinBox(self.sandbox_widget)
        self.sb_thresh_spin.setRange(0.0, 1.0)
        self.sb_thresh_spin.setValue(0.40)
        self.sb_thresh_spin.valueChanged.connect(lambda _: self._reapply_filters())
        sb_row1.addWidget(QLabel("Threshold:", self.sandbox_widget))
        sb_row1.addWidget(self.sb_thresh_spin)

        self.sb_tlt_chk = QCheckBox("Prefer TLT", self.sandbox_widget)
        self.sb_tlt_chk.setChecked(True)
        self.sb_tlt_chk.toggled.connect(lambda _: self._reapply_filters())
        sb_row1.addWidget(self.sb_tlt_chk)

        self.sb_offset_spin = FloatSpinBox(self.sandbox_widget)
        self.sb_offset_spin.setRange(-1.0, 1.0)
        self.sb_offset_spin.setValue(0.00)
        self.sb_offset_spin.valueChanged.connect(lambda _: self._reapply_filters())
        sb_row1.addWidget(QLabel("TLT Offset:", self.sandbox_widget))
        sb_row1.addWidget(self.sb_offset_spin)

        self.sb_spaces_chk = QCheckBox("Spaces", self.sandbox_widget)
        self.sb_spaces_chk.setChecked(True)
        self.sb_spaces_chk.toggled.connect(lambda _: self._reapply_filters())
        sb_row1.addWidget(self.sb_spaces_chk)
        sb_row1.addStretch(1)

        sb_form.addRow(sb_row1)
        self.sandbox_widget.setVisible(self.filter_mode_combo.currentData() == "sandbox")
        filter_outer.addWidget(self.sandbox_widget)

        self.filter_note_lbl = SemanticLabel("", role=TextRole.MUTED, parent=self.filter_card)
        self.filter_note_lbl.setVisible(False)
        filter_outer.addWidget(self.filter_note_lbl)

        self.filter_card.setContentLayout(filter_outer)
        right_layout.addWidget(self.filter_card)

        tbl_bar = QHBoxLayout()
        tbl_bar.setSpacing(8)

        self.search_edit = QLineEdit(right_pane)
        self.search_edit.setPlaceholderText("Filter predicted tags...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_table_filter_changed)
        tbl_bar.addWidget(self.search_edit, stretch=1)

        self.category_combo = QComboBox(right_pane)
        self.category_combo.addItem("All Categories", userData=None)
        self.category_combo.currentIndexChanged.connect(self._on_table_filter_changed)
        tbl_bar.addWidget(self.category_combo)

        self.show_dropped_chk = QCheckBox("Show dropped", right_pane)
        self.show_dropped_chk.setToolTip(
            "Also show non-emitted tags scoring >= 0.02 and why they were dropped "
            "(below threshold, excluded, category filtered, or cap limit)."
        )
        self.show_dropped_chk.toggled.connect(lambda _: self._reapply_filters())
        tbl_bar.addWidget(self.show_dropped_chk)
        right_layout.addLayout(tbl_bar)

        self._table_model = TryoutResultsModel(parent=self)
        self._proxy_model = TryoutResultsProxyModel(parent=self)
        self._proxy_model.setSourceModel(self._table_model)

        self.results_table = QTableView(right_pane)
        self.results_table.setModel(self._proxy_model)
        self.results_table.setSortingEnabled(True)
        self.results_table.sortByColumn(TryoutResultsModel.COL_SCORE, Qt.SortOrder.DescendingOrder)
        self.results_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.results_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.results_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.verticalHeader().setDefaultSectionSize(24)

        hdr = self.results_table.horizontalHeader()
        hdr.setSectionResizeMode(TryoutResultsModel.COL_TAG, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(TryoutResultsModel.COL_CATEGORY, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(TryoutResultsModel.COL_SCORE, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(TryoutResultsModel.COL_THRESHOLD, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(TryoutResultsModel.COL_STATUS, QHeaderView.ResizeMode.Interactive)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_CATEGORY, 100)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_SCORE, 78)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_THRESHOLD, 82)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_STATUS, 125)

        self.results_table.doubleClicked.connect(self._on_row_double_clicked)
        self.results_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.results_table.customContextMenuRequested.connect(self._on_results_context_menu)
        install_smooth_scroll(self.results_table)
        right_layout.addWidget(self.results_table, stretch=1)

        self.results_footer_lbl = SemanticLabel(
            "Load a model and add image(s) to run inference.",
            role=TextRole.MUTED,
            parent=right_pane,
            word_wrap=False,
        )
        right_layout.addWidget(self.results_footer_lbl)

        splitter.addWidget(right_pane)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        body_layout.addWidget(splitter)

        # Floating Overlay Model Session Drawer (sits above splitter & left margin)
        self._build_session_drawer()
        root.addWidget(self._body_host, stretch=1)

        # 3. Bottom Action Bar
        root.addWidget(Divider(self))

        bottom_bar_widget = QWidget(self)
        action_bar = QHBoxLayout(bottom_bar_widget)
        action_bar.setContentsMargins(8, 8, 8, 8)
        action_bar.setSpacing(8)

        self.deck_status_lbl = SemanticLabel(
            "No images queued", role=TextRole.MUTED, parent=bottom_bar_widget, word_wrap=False
        )
        action_bar.addWidget(self.deck_status_lbl)

        action_bar.addStretch(1)

        self.cancel_infer_btn = AppButton(
            "Cancel Run",
            icon=AppIcon.CANCEL,
            variant=ButtonVariant.DANGER_GHOST,
            size=ButtonSize.MD,
            parent=bottom_bar_widget,
        )
        self.cancel_infer_btn.setVisible(False)
        self.cancel_infer_btn.clicked.connect(self._on_cancel_infer_clicked)
        action_bar.addWidget(self.cancel_infer_btn)

        self.run_all_btn = AppButton(
            "Run All",
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.MD,
            parent=bottom_bar_widget,
        )
        self.run_all_btn.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.run_all_btn.clicked.connect(self._on_run_all_clicked)
        action_bar.addWidget(self.run_all_btn)

        self.run_selected_btn = AppButton(
            "Run Selected",
            variant=ButtonVariant.PRIMARY,
            size=ButtonSize.MD,
            parent=bottom_bar_widget,
        )
        self.run_selected_btn.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.run_selected_btn.clicked.connect(self._on_run_selected_clicked)
        action_bar.addWidget(self.run_selected_btn)

        root.addWidget(bottom_bar_widget)

        self._sync_action_buttons()

    def _build_session_drawer(self) -> None:
        self._drawer_container = QWidget(self._body_host)
        self._drawer_container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        container_layout = QVBoxLayout(self._drawer_container)
        container_layout.setContentsMargins(12, 10, 20, 24)
        container_layout.setSpacing(0)

        self._drawer_frame = _DrawerFrame(self._drawer_container)
        self._drawer_shadow = QGraphicsDropShadowEffect(self._drawer_frame)
        self._drawer_shadow.setBlurRadius(24)
        self._drawer_shadow.setOffset(0, 4)
        self._drawer_frame.setGraphicsEffect(self._drawer_shadow)
        container_layout.addWidget(self._drawer_frame)
        self._drawer_frame.setObjectName("tryout_drawer")
        self._drawer_frame.setFrameShape(QFrame.Shape.StyledPanel)
        self._drawer_frame.setAutoFillBackground(True)

        drawer_layout = QVBoxLayout(self._drawer_frame)
        drawer_layout.setContentsMargins(14, 12, 14, 12)
        drawer_layout.setSpacing(10)

        d_header = QHBoxLayout()
        d_header.setContentsMargins(0, 0, 0, 0)
        d_header.setSpacing(8)
        d_title = QLabel("<b>Model Session</b>", self._drawer_frame)
        d_header.addWidget(d_title)
        d_header.addStretch(1)

        self.collapse_drawer_btn = AppButton(
            icon=AppIcon.CLOSE,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.XS,
            parent=self._drawer_frame,
        )
        self.collapse_drawer_btn.setToolTip("Collapse drawer (or click outside)")
        self.collapse_drawer_btn.clicked.connect(lambda: self.set_drawer_expanded(False))
        d_header.addWidget(self.collapse_drawer_btn)
        drawer_layout.addLayout(d_header)

        drawer_layout.addWidget(Divider(self._drawer_frame))

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.config_preset_lbl = QLabel("Configured:", self._drawer_frame)
        self.config_preset_combo = QComboBox(self._drawer_frame)
        self.config_preset_combo.currentIndexChanged.connect(self._on_config_preset_changed)
        form.addRow(self.config_preset_lbl, self.config_preset_combo)
        if self._config_provider is None:
            self.config_preset_lbl.setVisible(False)
            self.config_preset_combo.setVisible(False)

        self.model_id_combo = QComboBox(self._drawer_frame)
        self.model_id_combo.setEditable(True)
        self.model_id_combo.currentTextChanged.connect(self._on_model_id_changed)
        form.addRow("Model:", self.model_id_combo)

        self.variant_combo = QComboBox(self._drawer_frame)
        self.variant_combo.currentIndexChanged.connect(self._on_runtime_param_changed)
        form.addRow("Variant:", self.variant_combo)

        runtime_row_widget = QWidget(self._drawer_frame)
        runtime_row = QHBoxLayout(runtime_row_widget)
        runtime_row.setContentsMargins(0, 0, 0, 0)
        runtime_row.setSpacing(8)

        runtime_row.addWidget(QLabel("Backend:", runtime_row_widget))
        self.backend_combo = QComboBox(runtime_row_widget)
        self.backend_combo.currentTextChanged.connect(self._on_backend_changed)
        runtime_row.addWidget(self.backend_combo, stretch=1)

        runtime_row.addWidget(QLabel("Device:", runtime_row_widget))
        self.device_combo = QComboBox(runtime_row_widget)
        self.device_combo.setEditable(True)
        self.device_combo.addItems(["auto", "cuda", "cpu", "mps", "xpu"])
        self.device_combo.currentTextChanged.connect(self._on_runtime_param_changed)
        runtime_row.addWidget(self.device_combo, stretch=1)

        runtime_row.addWidget(QLabel("Precision:", runtime_row_widget))
        self.precision_combo = QComboBox(runtime_row_widget)
        self.precision_combo.addItems(["auto", "fp16", "bf16", "fp32"])
        self.precision_combo.currentTextChanged.connect(self._on_runtime_param_changed)
        runtime_row.addWidget(self.precision_combo, stretch=1)

        form.addRow("Runtime:", runtime_row_widget)

        self.source_picker = PathPickerWidget(
            mode="directory",
            dialog_title="Select Local Model Directory",
            path_prefix="local:",
            empty_display="Default Hugging Face repository",
            parent=self._drawer_frame,
        )
        self.source_picker.textChanged.connect(lambda _: self._on_runtime_param_changed())
        form.addRow("Source:", self.source_picker)

        drawer_layout.addLayout(form)

        self._drawer_slide_anim.setTargetObject(self._drawer_container)
        self._drawer_slide_anim.setPropertyName(b"geometry")
        self._drawer_container.raise_()

    def _drawer_target_rect(self, expanded: bool) -> QRect:
        bw = max(1, self._body_host.width())
        bh = max(1, self._body_host.height())
        pad_l, pad_t, pad_r, pad_b = 12, 10, 20, 24
        card_w = min(680, max(540, int(bw * 0.60)), max(320, bw - pad_l - pad_r))
        card_h = min(max(120, self._drawer_frame.sizeHint().height()), max(120, bh - pad_t - pad_b))
        total_w = card_w + pad_l + pad_r
        total_h = min(bh, card_h + pad_t + pad_b)
        y = 0 if expanded else -total_h
        return QRect(0, y, total_w, total_h)

    def _clear_drawer_opacity_effect(self) -> None:
        if self._drawer_opacity_effect is not None:
            self._drawer_opacity_effect.setEnabled(False)

    def _reposition_drawer(self) -> None:
        if not hasattr(self, "_drawer_container"):
            return
        if self._drawer_anim_group.state() == QParallelAnimationGroup.State.Running:
            return
        self._drawer_container.setGeometry(self._drawer_target_rect(self._drawer_expanded))
        self._drawer_container.setVisible(self._drawer_expanded)
        if self._drawer_expanded:
            self._drawer_container.raise_()

    def set_drawer_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        if self._drawer_expanded == expanded:
            return
        self._drawer_expanded = expanded
        self.drawer_toggle_btn.setText("☰ Model Settings ▴" if expanded else "☰ Model Settings ▾")
        self.drawer_toggle_btn.setToolTip(
            "Collapse model settings drawer" if expanded else "Expand model settings drawer"
        )

        self._drawer_anim_group.stop()
        open_rect = self._drawer_target_rect(True)

        if not animate or not self._body_host.isVisible():
            self._clear_drawer_opacity_effect()
            self._drawer_shadow.setEnabled(True)
            self._drawer_container.setGeometry(open_rect if expanded else self._drawer_target_rect(False))
            self._drawer_container.setVisible(expanded)
            if expanded:
                self._drawer_container.raise_()
            return

        subtle_closed = QRect(open_rect.x(), open_rect.y() - 8, open_rect.width(), open_rect.height())
        self._drawer_shadow.setEnabled(False)
        eff = self._drawer_opacity_effect
        if eff is None:
            eff = QGraphicsOpacityEffect(self._drawer_container)
            self._drawer_container.setGraphicsEffect(eff)
            self._drawer_opacity_effect = eff

        eff.setEnabled(True)
        self._drawer_fade_anim.setTargetObject(eff)
        self._drawer_fade_anim.setPropertyName(b"opacity")

        if expanded:
            eff.setOpacity(0.0)
            self._drawer_container.setGeometry(subtle_closed)
            self._drawer_container.setVisible(True)
            self._drawer_container.raise_()
            self._drawer_slide_anim.setStartValue(subtle_closed)
            self._drawer_slide_anim.setEndValue(open_rect)
            self._drawer_fade_anim.setStartValue(0.0)
            self._drawer_fade_anim.setEndValue(1.0)
        else:
            eff.setOpacity(1.0)
            start_rect = self._drawer_container.geometry()
            self._drawer_slide_anim.setStartValue(start_rect)
            self._drawer_slide_anim.setEndValue(subtle_closed)
            self._drawer_fade_anim.setStartValue(1.0)
            self._drawer_fade_anim.setEndValue(0.0)

        self._drawer_anim_group.start()

    def _on_drawer_anim_finished(self) -> None:
        self._clear_drawer_opacity_effect()
        self._drawer_shadow.setEnabled(True)
        if not self._drawer_expanded:
            self._drawer_container.setVisible(False)

    def _toggle_drawer(self) -> None:
        self.set_drawer_expanded(not self._drawer_expanded)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._reposition_drawer()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._reposition_drawer()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            self._drawer_expanded
            and self._drawer_frame.isVisible()
            and event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and isinstance(obj, QWidget)
            and QApplication.activePopupWidget() is None
            and QApplication.activeModalWidget() is None
            and obj.window() is self.window()
        ):
            global_pt = event.globalPosition().toPoint()
            local_in_drawer = self._drawer_frame.mapFromGlobal(global_pt)
            if self._drawer_frame.rect().contains(local_in_drawer):
                return super().eventFilter(obj, event)
            protected = (
                self._drawer_frame,
                self.drawer_toggle_btn,
                self.load_btn,
                self.unload_btn,
            )
            if not any(obj is p or p.isAncestorOf(obj) for p in protected):
                self.set_drawer_expanded(False)
        return super().eventFilter(obj, event)

    def refresh_theme(self) -> None:
        t = self.tokens
        self._drawer_frame.setStyleSheet(
            f"QFrame#tryout_drawer {{ background-color: {t.bg_surface}; "
            f"border: 1px solid {t.border_default}; border-radius: {t.radius_lg}px; }}"
        )
        self._drawer_shadow.setColor(QColor(0, 0, 0, 120 if t.is_dark else 55))
        self._table_model.set_theme_colors(
            success=t.status_success,
            muted=t.text_muted,
            warning=t.status_warning,
        )
        self._update_session_status_label()
        self._refresh_file_list_statuses()

    # region Config & Model Selection

    def _populate_model_ids(self) -> None:
        self.model_id_combo.blockSignals(True)
        self.model_id_combo.clear()
        try:
            import vibe
            from vibe.metadata import OutputKind

            taggers: list[str] = []
            for mid in vibe.list_models():
                if mid.startswith("generic-timm-"):
                    continue
                try:
                    desc = vibe.describe(mid)
                    kind = desc.output.kind
                    if kind == OutputKind.TAGS or getattr(kind, "value", str(kind)) == "tags":
                        taggers.append(mid)
                except Exception:
                    taggers.append(mid)
            self.model_id_combo.addItems(sorted(taggers))
        except Exception:
            self.model_id_combo.addItems(["wd-swinv2-v3", "wd-eva02-large-v3", "jtp-3", "taggerine"])
        self.model_id_combo.blockSignals(False)

    def sync_from_config(self, *, select_model_index: int | None = None) -> None:
        """Refresh configured models list and reapply active filter when MainWindow config changes."""
        if self._config_provider is None:
            return

        cfg = self._config_provider()
        models = list(cfg.inference.models)

        self._is_syncing_ui = True
        try:
            self.config_preset_combo.blockSignals(True)
            self.config_preset_combo.clear()
            for idx, m in enumerate(models):
                self.config_preset_combo.addItem(f"Model {idx + 1}: {m.model_id}", userData=idx)
            self.config_preset_combo.addItem("Custom Settings", userData=None)

            target_idx = select_model_index if select_model_index is not None else self._selected_model_index
            if target_idx is not None and 0 <= target_idx < len(models):
                self.config_preset_combo.setCurrentIndex(target_idx)
                self._selected_model_index = target_idx
                if select_model_index is not None:
                    self._apply_model_config(models[target_idx])
            else:
                self.config_preset_combo.setCurrentIndex(self.config_preset_combo.count() - 1)
                self._selected_model_index = None
            self.config_preset_combo.blockSignals(False)
        finally:
            self._is_syncing_ui = False

        if select_model_index is None and self.filter_mode_combo.currentData() == "hyvis_config":
            self._config_refresh_timer.start()

    def _apply_model_config(self, model_cfg: Any) -> None:
        set_combo_value(self.model_id_combo, str(model_cfg.model_id))
        self._refresh_backend_and_variants(
            str(model_cfg.model_id),
            preferred_backend=model_cfg.backend or "auto",
            preferred_variant=model_cfg.variant_id,
        )
        set_combo_value(self.device_combo, str(model_cfg.device or "auto"))
        set_combo_value(self.precision_combo, str(model_cfg.precision or "auto"))
        self.source_picker.setText(str(model_cfg.source or ""))
        self._sync_precision_enabled()

    def _refresh_backend_and_variants(
        self,
        model_id: str,
        *,
        preferred_backend: str | None = None,
        preferred_variant: str | None = None,
    ) -> None:
        try:
            import vibe

            variants = vibe.describe(model_id).variants
        except Exception:
            variants = ()

        found_backends: list[str] = []
        for v in variants:
            b_val = (v.backend.value if hasattr(v.backend, "value") else str(v.backend)).lower()
            if b_val not in found_backends:
                found_backends.append(b_val)

        self.backend_combo.blockSignals(True)
        self.backend_combo.clear()
        if len(found_backends) <= 1:
            only_b = found_backends[0] if found_backends else "pytorch"
            self.backend_combo.addItem(only_b)
            self.backend_combo.setCurrentText(only_b)
            self.backend_combo.setEnabled(False)
            eff_b = only_b
        else:
            options = ["auto", *sorted(found_backends)]
            self.backend_combo.addItems(options)
            eff_b = preferred_backend if preferred_backend in options else "auto"
            self.backend_combo.setCurrentText(eff_b)
            self.backend_combo.setEnabled(True)
        self.backend_combo.blockSignals(False)

        filtered = (
            list(variants)
            if eff_b == "auto"
            else [
                v
                for v in variants
                if (v.backend.value if hasattr(v.backend, "value") else str(v.backend)).lower() == eff_b
            ]
        )
        named = [v for v in filtered if v.variant_id]

        self.variant_combo.blockSignals(True)
        self.variant_combo.clear()
        if not named or len(filtered) <= 1:
            label = (
                f"{filtered[0].variant_id} (Default)" if len(filtered) == 1 and filtered[0].variant_id else "(Default)"
            )
            self.variant_combo.addItem(label, userData=None)
            self.variant_combo.setEnabled(False)
        else:
            self.variant_combo.setEnabled(True)
            for idx, v in enumerate(named):
                b_str = (v.backend.value if hasattr(v.backend, "value") else str(v.backend)).lower()
                text = f"{v.variant_id} [{b_str}] (Default)" if idx == 0 else f"{v.variant_id} [{b_str}]"
                self.variant_combo.addItem(text, userData=None if idx == 0 else v.variant_id)
            match_idx = 0
            if preferred_variant is not None:
                for i in range(self.variant_combo.count()):
                    data = self.variant_combo.itemData(i)
                    if data == preferred_variant or (i == 0 and named[0].variant_id == preferred_variant):
                        match_idx = i
                        break
            self.variant_combo.setCurrentIndex(match_idx)
        self.variant_combo.blockSignals(False)
        self._sync_precision_enabled()

    def _sync_precision_enabled(self) -> None:
        is_onnx = self.backend_combo.currentText().strip().lower() == "onnx"
        self.precision_combo.setEnabled(not is_onnx)

    def _current_model_key(self) -> ModelKey:
        model_id = self.model_id_combo.currentText().strip()
        variant_raw = self.variant_combo.currentData()
        variant_id = str(variant_raw) if variant_raw else None
        if not self.backend_combo.isEnabled():
            backend: str | None = None
        else:
            b_txt = self.backend_combo.currentText().strip().lower()
            backend = None if b_txt in ("auto", "") else b_txt
        device = self.device_combo.currentText().strip() or "auto"
        precision = self.precision_combo.currentText().strip() or "auto"
        source = self.source_picker.text().strip() or None
        return (model_id, variant_id, backend, device, precision, source)

    def _on_config_preset_changed(self, idx: int) -> None:
        if self._is_syncing_ui or self._config_provider is None or idx < 0:
            return
        data = self.config_preset_combo.itemData(idx)
        if data is None:
            self._selected_model_index = None
            return
        cfg = self._config_provider()
        if 0 <= int(data) < len(cfg.inference.models):
            self._selected_model_index = int(data)
            self._is_syncing_ui = True
            try:
                self._apply_model_config(cfg.inference.models[int(data)])
            finally:
                self._is_syncing_ui = False
            self._on_runtime_param_changed()

    def _on_model_id_changed(self, text: str) -> None:
        if self._is_syncing_ui:
            return
        pref_b = self.backend_combo.currentText().strip() if self.backend_combo.isEnabled() else "auto"
        self._is_syncing_ui = True
        try:
            self._refresh_backend_and_variants(text.strip(), preferred_backend=pref_b)
        finally:
            self._is_syncing_ui = False
        self._on_runtime_param_changed()

    def _on_backend_changed(self, _text: str) -> None:
        if self._is_syncing_ui:
            return
        model_id = self.model_id_combo.currentText().strip()
        cur_var = self.variant_combo.currentData()
        self._is_syncing_ui = True
        try:
            self._refresh_backend_and_variants(
                model_id,
                preferred_backend=self.backend_combo.currentText().strip(),
                preferred_variant=str(cur_var) if cur_var else None,
            )
        finally:
            self._is_syncing_ui = False
        self._on_runtime_param_changed()

    def _on_runtime_param_changed(self) -> None:
        if self._is_syncing_ui:
            return
        self._refresh_file_list_statuses()
        self._update_session_status_label()
        self._sync_action_buttons()
        self._reapply_filters()

    # endregion

    # region Session Loading & Cleanup

    def _update_session_status_label(self) -> None:
        model_id = self.model_id_combo.currentText().strip() or "(none)"
        if self._active_load_worker is not None:
            self.session_status_lbl.setProperty(ThemeProperty.TEXT_ROLE, TextRole.WARNING)
            self.session_status_lbl.setText(f"Loading {model_id}...")
            return

        if self._session is None or self._loaded_key is None:
            self.session_status_lbl.setProperty(ThemeProperty.TEXT_ROLE, TextRole.MUTED)
            self.session_status_lbl.setText(f"{model_id} · Not loaded")
            return

        cur_key = self._current_model_key()
        exec_info = self._session.execution_info()
        runtime = exec_info.get("runtime", {})
        if self._session.backend.value == "pytorch":
            dev = runtime.get("device", "?")
            prec = (runtime.get("precision") or {}).get("compute_dtype", "?")
            rt_txt = f"{self._session.model_id} (PyTorch {dev}, {prec})"
        else:
            providers = runtime.get("providers") or []
            ep = providers[0] if providers else "cpu"
            rt_txt = f"{self._session.model_id} (ONNX {ep})"

        if cur_key != self._loaded_key:
            self.session_status_lbl.setProperty(ThemeProperty.TEXT_ROLE, TextRole.WARNING)
            self.session_status_lbl.setText(f"Loaded: {rt_txt} [settings changed - click Load]")
        else:
            self.session_status_lbl.setProperty(ThemeProperty.TEXT_ROLE, TextRole.SUCCESS)
            self.session_status_lbl.setText(f"Loaded: {rt_txt}")

    def _on_load_clicked(self) -> None:
        if self._active_load_worker is not None or self._active_infer_worker is not None:
            return

        key = self._current_model_key()
        model_id, variant_id, backend, device, _precision, source = key
        if not model_id:
            return

        try:
            import vibe

            avail = vibe.check_availability(
                model_id,
                source=source,
                variant=variant_id,
                backend=backend,
                device=device,
            )
        except Exception as exc:
            AppMessageDialog.warning(self, "Invalid Model Configuration", str(exc))
            return

        is_local = vibe.is_local_source(source)
        if not avail.is_available:
            missing_names = [
                a.name
                for v in avail.variants[:1]
                for a in v.artifacts
                if getattr(a, "required", True) and not a.is_available
            ]
            if is_local:
                AppMessageDialog.warning(
                    self,
                    "Incomplete Local Model Folder",
                    f'Required files are missing from your local folder for "{model_id}".',
                    informative_text="Missing: " + (", ".join(missing_names) or "required artifacts"),
                )
                return

            confirmed = AppMessageDialog.confirm(
                self,
                "Download Missing Model Files?",
                f'Model "{model_id}" is not fully cached locally.',
                informative_text=(
                    "Missing files:\n  - "
                    + "\n  - ".join(missing_names or ["required weights"])
                    + "\n\nDownload them from Hugging Face and load into memory now?"
                ),
                confirm_text="Download && Load",
                confirm_variant=ButtonVariant.PRIMARY,
                cancel_text="Cancel",
            )
            if not confirmed:
                return

        self.unload_session(silent=True)

        self._active_load_worker = _ModelLoadWorker(key, auto_download=not is_local)
        self._active_load_worker.signals.success.connect(self._on_load_success)
        self._active_load_worker.signals.error.connect(self._on_load_error)
        self._update_session_status_label()
        self._sync_action_buttons()
        QThreadPool.globalInstance().start(self._active_load_worker)

    def _on_load_success(self, session: Any, key: ModelKey) -> None:
        self._active_load_worker = None
        if self._is_closing:
            try:
                session.close()
            except Exception:
                pass
            return

        self._session = session
        self._loaded_key = key
        self._populate_category_combo_from_session()
        self._update_session_status_label()
        self._sync_action_buttons()
        self._reapply_filters()
        self.session_changed.emit()

    def _on_load_error(self, err_msg: str) -> None:
        self._active_load_worker = None
        self._update_session_status_label()
        self._sync_action_buttons()
        if not self._is_closing:
            AppMessageDialog.warning(
                self,
                "Failed to Load Model",
                "Could not initialize the model session.",
                detailed_text=err_msg,
            )

    def _on_unload_clicked(self) -> None:
        self.unload_session(silent=False)

    def unload_session(self, *, silent: bool = False) -> None:
        if self._active_infer_worker is not None:
            return
        if self._session is not None:
            try:
                self._session.close()
            except Exception as exc:
                logger.debug("Error closing tryout session: %s", exc)
            self._session = None
            self._loaded_key = None

            gc.collect()
            torch_mod = sys.modules.get("torch")
            if torch_mod is not None:
                try:
                    if torch_mod.cuda.is_available():
                        torch_mod.cuda.empty_cache()
                except Exception:
                    pass

        if not silent:
            self._update_session_status_label()
            self._sync_action_buttons()
            self._reapply_filters()
            self.session_changed.emit()

    def _populate_category_combo_from_session(self) -> None:
        prev = self.category_combo.currentData()
        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        self.category_combo.addItem("All Categories", userData=None)
        if self._session is not None and self._session.is_tagger:
            cats = [c.value if isinstance(c, Enum) else str(c) for c in self._session.tagger.catalog.categories]
            for cat in sorted(cats):
                self.category_combo.addItem(cat, userData=cat)
        if prev is not None:
            idx = self.category_combo.findData(prev)
            if idx >= 0:
                self.category_combo.setCurrentIndex(idx)
        self.category_combo.blockSignals(False)

    # endregion

    # region Test Deck & Preview

    def _current_file_row(self) -> int:
        cur = self.files_tree.currentItem()
        if cur is None:
            return -1
        return self.files_tree.indexOfTopLevelItem(cur)

    def _on_add_files_clicked(self) -> None:
        paths_str, _ = QFileDialog.getOpenFileNames(self, "Select Image(s) for Model Tryout", "", _IMAGE_FILE_FILTER)
        if paths_str:
            self.add_files([Path(p) for p in paths_str])

    def add_files(self, paths: Sequence[Path]) -> None:
        if self._drawer_expanded:
            self.set_drawer_expanded(False)

        existing = {str(item.path) for item in self._items}
        added_any = False
        rejected_videos: list[str] = []

        for raw_p in paths:
            p = raw_p.resolve()
            if not p.is_file():
                continue
            if p.suffix.lower() in _KNOWN_VIDEO_EXTENSIONS:
                rejected_videos.append(p.name)
                continue
            if str(p) in existing:
                continue
            existing.add(str(p))
            self._items.append(_TryoutItem(path=p))
            added_any = True

        if rejected_videos:
            AppMessageDialog.information(
                self,
                "Video Files Not Yet Supported",
                "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                informative_text="Skipped: " + ", ".join(rejected_videos[:5]),
            )

        if added_any:
            cur = self._current_file_row()
            self._refresh_file_list_statuses(select_row=max(cur, 0))
            self._sync_action_buttons()

    def _on_remove_selected_file(self) -> None:
        row = self._current_file_row()
        if not (0 <= row < len(self._items)):
            return
        removed = self._items.pop(row)
        key_str = str(removed.path)
        self._pixmap_cache.pop(key_str, None)
        for cache_key in [k for k in self._raw_cache if k[0] == key_str]:
            self._raw_cache.pop(cache_key, None)

        next_row = min(row, len(self._items) - 1)
        self._refresh_file_list_statuses(select_row=next_row if next_row >= 0 else None)
        self._sync_action_buttons()

    def _on_clear_files(self) -> None:
        self._items.clear()
        self._raw_cache.clear()
        self._pixmap_cache.clear()
        self._refresh_file_list_statuses(select_row=None)
        self.preview_box.set_mips(())
        self.preview_meta_lbl.setText("")
        self._table_model.clear()
        self.results_footer_lbl.setText("Add image(s) to run inference.")
        self._sync_action_buttons()

    def _update_deck_status_label(self) -> None:
        if not hasattr(self, "deck_status_lbl"):
            return
        total = len(self._items)
        if total == 0:
            self.deck_status_lbl.setText("No images queued")
            return
        active_key = self._loaded_key or self._current_model_key()
        done_n = sum(1 for it in self._items if (str(it.path), active_key) in self._raw_cache)
        err_n = sum(1 for it in self._items if it.status == "error")
        pend_n = max(0, total - done_n - err_n)
        noun = "image" if total == 1 else "images"
        parts = [f"{total} {noun}"]
        if done_n:
            parts.append(f"{done_n} inferred")
        if pend_n:
            parts.append(f"{pend_n} pending")
        if err_n:
            parts.append(f"{err_n} failed")
        self.deck_status_lbl.setText(" · ".join(parts))

    def _refresh_file_list_statuses(self, *, select_row: int | None = None) -> None:
        if not hasattr(self, "files_tree"):
            return
        active_key = self._loaded_key or self._current_model_key()
        cur_row = self._current_file_row() if select_row is None else select_row
        t = self.tokens

        self.files_tree.blockSignals(True)
        self.files_tree.clear()
        for item in self._items:
            ps = str(item.path)
            cached = self._raw_cache.get((ps, active_key))
            if item.status == "running":
                status_txt = "◌ Running..."
                color = QColor(t.status_warning)
            elif item.status == "error":
                status_txt = "▲ Error"
                color = QColor(t.status_danger)
            elif cached is not None:
                status_txt = f"● {cached.elapsed_ms:.0f} ms"
                color = QColor(t.status_success)
            else:
                status_txt = "○ Pending"
                color = QColor(t.text_muted)

            tw_item = QTreeWidgetItem([item.path.name, status_txt])
            tw_item.setToolTip(0, item.error_msg or ps)
            tw_item.setToolTip(1, item.error_msg or status_txt)
            tw_item.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            tw_item.setForeground(1, color)
            self.files_tree.addTopLevelItem(tw_item)

        if self._items and cur_row is not None and 0 <= cur_row < len(self._items):
            target_item = self.files_tree.topLevelItem(cur_row)
            if target_item is not None:
                self.files_tree.setCurrentItem(target_item)
        self.files_tree.blockSignals(False)

        self._update_deck_status_label()
        self._on_item_selected(self._current_file_row())

    def _on_tree_current_changed(
        self,
        current: QTreeWidgetItem | None,
        previous: QTreeWidgetItem | None,
    ) -> None:
        del previous
        row = self.files_tree.indexOfTopLevelItem(current) if current is not None else -1
        self._on_item_selected(row)

    def _on_item_selected(self, row: int) -> None:
        if not (0 <= row < len(self._items)):
            self.preview_box.set_mips(())
            self.preview_meta_lbl.setText("")
            self._table_model.clear()
            self._sync_action_buttons()
            return

        item = self._items[row]
        ps = str(item.path)

        cached_pix = self._pixmap_cache.get(ps)
        if cached_pix is None:
            try:
                cached_pix = _load_preview_pixmap(item.path)
                self._pixmap_cache[ps] = cached_pix
            except Exception as exc:
                self.preview_box.set_mips((), placeholder=f"Preview unavailable:\n{exc}")
                self.preview_meta_lbl.setText(item.path.name)
                cached_pix = None

        if cached_pix is not None:
            self.preview_box.set_mips(cached_pix[0])
            self._update_preview_meta_label()

        self._reapply_filters()
        self._sync_action_buttons()

    def _update_preview_meta_label(self) -> None:
        row = self._current_file_row()
        if not (0 <= row < len(self._items)):
            self.preview_meta_lbl.setText("")
            return
        item = self._items[row]
        ps = str(item.path)
        cached_pix = self._pixmap_cache.get(ps)
        if cached_pix is None:
            return
        _mips, w, h, fmt, is_anim = cached_pix
        size_str = _format_bytes(item.path.stat().st_size) if item.path.exists() else "?"
        anim_note = " | Animated (frame 0)" if is_anim else ""
        active_key = self._loaded_key or self._current_model_key()
        inf = self._raw_cache.get((ps, active_key))
        inf_note = f" | {inf.elapsed_ms:.0f} ms" if inf is not None else ""
        zoom_pct = self.preview_box.zoom_percent()
        self.preview_meta_lbl.setText(f"{w}x{h} {fmt} | {size_str} | {zoom_pct}%{anim_note}{inf_note}")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime and mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if not mime or not mime.hasUrls():
            event.ignore()
            return
        paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        if paths:
            self.add_files(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    # endregion

    # region Inference Running

    def _selected_batch_size(self) -> int:
        if self._config_provider is not None and self._selected_model_index is not None:
            cfg = self._config_provider()
            if 0 <= self._selected_model_index < len(cfg.inference.models):
                return max(1, int(cfg.inference.models[self._selected_model_index].batch_size))
        return 1

    def _ffmpeg_fallback_enabled(self) -> bool:
        if self._config_provider is not None:
            return bool(self._config_provider().hyvis.ffmpeg_decode_fallback)
        return True

    def _on_run_selected_clicked(self) -> None:
        row = self._current_file_row()
        if 0 <= row < len(self._items):
            self._start_inference([self._items[row]])

    def _on_run_all_clicked(self) -> None:
        if not self._items:
            return
        key = self._loaded_key or self._current_model_key()
        pending = [it for it in self._items if (str(it.path), key) not in self._raw_cache]
        self._start_inference(pending or list(self._items))

    def _start_inference(self, targets: list[_TryoutItem]) -> None:
        if not targets or self._session is None or self._active_infer_worker is not None:
            return
        if self._loaded_key != self._current_model_key():
            AppMessageDialog.information(
                self,
                "Model Settings Changed",
                'Model settings changed since loading. Click "Load Model" before running inference.',
            )
            return

        for item in targets:
            item.status = "running"
            item.error_msg = ""
        self._refresh_file_list_statuses()

        self._active_infer_worker = _TryoutInferWorker(
            self._session,
            [it.path for it in targets],
            batch_size=self._selected_batch_size(),
            ffmpeg_fallback=self._ffmpeg_fallback_enabled(),
        )
        self._active_infer_worker.signals.item_done.connect(self._on_infer_item_done)
        self._active_infer_worker.signals.item_error.connect(self._on_infer_item_error)
        self._active_infer_worker.signals.finished.connect(self._on_infer_finished)
        self._sync_action_buttons()
        QThreadPool.globalInstance().start(self._active_infer_worker)

    def _on_infer_item_done(self, path_str: str, raw_result: TagResult, elapsed_ms: float) -> None:
        if self._loaded_key is None:
            return
        pix_info = self._pixmap_cache.get(path_str)
        w, h, fmt, is_anim = (pix_info[1], pix_info[2], pix_info[3], pix_info[4]) if pix_info else (0, 0, "", False)
        self._raw_cache[(path_str, self._loaded_key)] = _CachedInference(
            raw_result=raw_result,
            elapsed_ms=elapsed_ms,
            width=w,
            height=h,
            fmt_name=fmt,
            is_animated=is_anim,
        )
        for item in self._items:
            if str(item.path) == path_str:
                item.status = "done"
                item.error_msg = ""
                break
        self._refresh_file_list_statuses()

    def _on_infer_item_error(self, path_str: str, err_msg: str) -> None:
        for item in self._items:
            if str(item.path) == path_str:
                item.status = "error"
                item.error_msg = err_msg
                break
        self._refresh_file_list_statuses()
        row = self._current_file_row()
        if 0 <= row < len(self._items) and str(self._items[row].path) == path_str:
            self.results_footer_lbl.setText(f"Inference error: {err_msg}")

    def _on_infer_finished(self, cancelled: bool) -> None:
        self._active_infer_worker = None
        if cancelled:
            for item in self._items:
                if item.status == "running":
                    item.status = "pending"
            self._refresh_file_list_statuses()
        self._sync_action_buttons()

    def _on_cancel_infer_clicked(self) -> None:
        if self._session is not None and self._active_infer_worker is not None:
            self._session.cancel_current_inference()
            self.cancel_infer_btn.setEnabled(False)

    def _sync_action_buttons(self) -> None:
        loading = self._active_load_worker is not None
        inferring = self._active_infer_worker is not None
        has_session = self._session is not None and self._loaded_key == self._current_model_key()
        has_files = bool(self._items)
        has_sel = 0 <= self._current_file_row() < len(self._items)

        self.model_id_combo.setEnabled(not loading and not inferring)
        self.config_preset_combo.setEnabled(not loading and not inferring)
        self.device_combo.setEnabled(not loading and not inferring)
        self.source_picker.setEnabled(not loading and not inferring)
        self.load_btn.setEnabled(not loading and not inferring and bool(self.model_id_combo.currentText().strip()))
        self.unload_btn.setEnabled(self._session is not None and not loading and not inferring)

        self.add_files_btn.setEnabled(not inferring)
        self.remove_file_btn.setEnabled(not inferring and has_sel)
        self.clear_files_btn.setEnabled(not inferring and has_files)

        self.run_selected_btn.setEnabled(has_session and has_sel and not loading and not inferring)
        self.run_all_btn.setEnabled(has_session and has_files and not loading and not inferring)
        self.cancel_infer_btn.setVisible(inferring)
        self.cancel_infer_btn.setEnabled(inferring)

        if loading:
            sel_tip = all_tip = "Wait for the model to finish loading."
        elif inferring:
            sel_tip = all_tip = "Inference is currently running."
        elif self._session is None:
            sel_tip = all_tip = "Load a model first using Load Model before running inference."
        elif self._loaded_key != self._current_model_key():
            sel_tip = all_tip = "Model settings changed. Click Load Model to apply before running."
        elif not has_files:
            sel_tip = all_tip = "Add one or more images first."
        else:
            sel_tip = "Run inference on the selected image." if has_sel else "Select an image in Test Files first."
            all_tip = "Run inference on all pending images (or re-run all if already inferred)."

        self.run_selected_btn.setToolTip(sel_tip)
        self.run_all_btn.setToolTip(all_tip)

    # endregion

    # region Filtering & Results Table

    def _resolve_active_output_filter(self) -> tuple[OutputFilterConfig, str]:
        mode = self.filter_mode_combo.currentData() or "sandbox"

        if mode == "hyvis_config" and self._config_provider is not None:
            cfg = self._config_provider()
            cur_model_id = self.model_id_combo.currentText().strip()
            if (
                self._selected_model_index is not None
                and 0 <= self._selected_model_index < len(cfg.inference.models)
                and cfg.inference.models[self._selected_model_index].model_id == cur_model_id
            ):
                m_cfg = cfg.inference.models[self._selected_model_index]
                note = (
                    "Using Model-specific + Global Output Filter from HyVis."
                    if m_cfg.output_filter
                    else "Using Global Output Filter from HyVis."
                )
                return cfg.resolved_output_filter(m_cfg), note
            return cfg.output_filter, "Using Global Output Filter from HyVis."

        return (
            OutputFilterConfig(
                default_threshold=float(self.sb_thresh_spin.value()),
                prefer_tag_level_thresholds=self.sb_tlt_chk.isChecked(),
                tag_level_threshold_relative_offset=float(self.sb_offset_spin.value()),
                replace_underscores_with_spaces=self.sb_spaces_chk.isChecked(),
            ),
            "",
        )

    def _on_filter_mode_changed(self) -> None:
        mode = self.filter_mode_combo.currentData()
        self.sandbox_widget.setVisible(mode == "sandbox")
        self._reapply_filters()

    def _reapply_filters(self) -> None:
        eff_filter, note = self._resolve_active_output_filter()
        self.filter_note_lbl.setText(note)
        self.filter_note_lbl.setVisible(bool(note))

        row = self._current_file_row()
        if not (0 <= row < len(self._items)):
            self._table_model.clear()
            return

        item = self._items[row]
        if self._session is None or self._loaded_key is None:
            self._table_model.clear()
            self.results_footer_lbl.setText("Load the model to run inference and filter tags.")
            return

        cached = self._raw_cache.get((str(item.path), self._loaded_key))
        if cached is None:
            self._table_model.clear()
            self.results_footer_lbl.setText(
                f"Error: {item.error_msg}"
                if item.status == "error"
                else 'Click "Run Selected" or "Run All" to infer this image.'
            )
            return

        rows, emitted_count = _evaluate_tryout_rows(
            self._session,
            cached.raw_result,
            eff_filter,
            include_dropped=self.show_dropped_chk.isChecked(),
        )
        self._table_model.set_rows(rows)

        shown = self._proxy_model.rowCount()
        dropped_n = len(rows) - emitted_count
        if self.show_dropped_chk.isChecked():
            self.results_footer_lbl.setText(
                f"{emitted_count} emitted, {dropped_n} dropped (>= {_INSPECT_FLOOR_SCORE:.2f}) | showing {shown} rows"
            )
        else:
            self.results_footer_lbl.setText(
                f"{emitted_count} emitted tag(s) | showing {shown} (double-click or right-click to copy)"
            )

    def _on_table_filter_changed(self) -> None:
        self._proxy_model.set_filters(self.search_edit.text(), self.category_combo.currentData())
        self._reapply_filters_footer_only()

    def _reapply_filters_footer_only(self) -> None:
        row = self._current_file_row()
        if not (0 <= row < len(self._items)) or self._loaded_key is None:
            return
        if (str(self._items[row].path), self._loaded_key) not in self._raw_cache:
            return
        shown = self._proxy_model.rowCount()
        total = self._table_model.rowCount()
        self.results_footer_lbl.setText(f"Showing {shown} of {total} tag row(s)")

    def _selected_rows(self) -> list[TryoutTagRow]:
        sel = self.results_table.selectionModel()
        if sel is None:
            return []
        out: list[TryoutTagRow] = []
        for proxy_idx in sel.selectedRows():
            src_idx = self._proxy_model.mapToSource(proxy_idx)
            if src_idx.isValid():
                row = self._table_model.row_at(src_idx.row())
                if row is not None:
                    out.append(row)
        return out

    def _on_row_double_clicked(self, proxy_idx: QModelIndex) -> None:
        src_idx = self._proxy_model.mapToSource(proxy_idx)
        if src_idx.isValid():
            row = self._table_model.row_at(src_idx.row())
            if row is not None:
                QApplication.clipboard().setText(row.display_tag)
                self.results_footer_lbl.setText(f"Copied: {row.display_tag}")

    def _on_results_context_menu(self, pos: QPoint) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        menu = QMenu(self)
        act_disp = menu.addAction(f"Copy Tag ({rows[0].display_tag})" if len(rows) == 1 else f"Copy {len(rows)} Tags")
        act_raw = menu.addAction(
            f"Copy Raw Tag ({rows[0].raw_tag})" if len(rows) == 1 else f"Copy {len(rows)} Raw Tags"
        )
        chosen = menu.exec_(self.results_table.viewport().mapToGlobal(pos))
        if chosen == act_disp:
            QApplication.clipboard().setText("\n".join(r.display_tag for r in rows))
            self.results_footer_lbl.setText(f"Copied {len(rows)} tag(s) to clipboard")
        elif chosen == act_raw:
            QApplication.clipboard().setText("\n".join(r.raw_tag for r in rows))
            self.results_footer_lbl.setText(f"Copied {len(rows)} raw tag(s) to clipboard")

    # endregion

    def shutdown(self) -> None:
        """Cancel any active inference and release loaded model weights."""
        self._is_closing = True
        self._drawer_anim_group.stop()
        self._config_refresh_timer.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self._session is not None and self._active_infer_worker is not None:
            self._session.cancel_current_inference()
        if self._active_infer_worker is None:
            self.unload_session(silent=True)


class ModelTryoutDialog(ThemeSubscriberMixin, QDialog):
    """Non-modal standalone window hosting ModelTryoutWidget."""

    def __init__(
        self,
        *,
        config_provider: Callable[[], AppConfig] | None = None,
        initial_model_index: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle("Model Tryout & Filter Sandbox")
        self.resize(1160, 780)
        self.setMinimumSize(820, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.tryout_widget = ModelTryoutWidget(
            config_provider=config_provider,
            initial_model_index=initial_model_index,
            parent=self,
        )
        root.addWidget(self.tryout_widget, stretch=1)

    def select_model_index(self, model_index: int) -> None:
        self.tryout_widget.sync_from_config(select_model_index=model_index)

    def notify_config_changed(self) -> None:
        self.tryout_widget.sync_from_config()

    def closeEvent(self, event: Any) -> None:
        self.tryout_widget.shutdown()
        super().closeEvent(event)
