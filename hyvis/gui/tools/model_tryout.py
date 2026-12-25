"""
model_tryout.py — Standalone multi-image model tryout and filter sandbox window.
"""

from __future__ import annotations

import gc
import logging
import sys
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from PIL import Image, UnidentifiedImageError
from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRunnable,
    QSortFilterProxyModel,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QKeySequence, QMouseEvent, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from vibe.results import TagResult

from hyvis.config import AppConfig, OutputFilterConfig, VideoConfig
from hyvis.gui.base_widgets import (
    AppButton,
    Divider,
    FloatSpinBox,
    OverlayDrawer,
    SemanticLabel,
    install_smooth_scroll,
)
from hyvis.gui.dialogs import AppMessageDialog
from hyvis.gui.schema_binding import set_combo_value
from hyvis.gui.theme import AppIcon, ButtonSize, ButtonVariant, TextRole, ThemeProperty, ThemeSubscriberMixin
from hyvis.gui.widgets import PathPickerWidget, SectionCard
from hyvis.gui.widgets.media_viewer import (
    MediaViewer,
    decode_pyav_qimage_at,
    load_animated_qimages,
    load_preview_qimages,
)
from hyvis.tag_filter import build_transform_pipeline, compile_output_filter, extract_tags, resolve_effective_thresholds
from hyvis.video.aggregator import FrameMaxAggregator
from hyvis.video.extractor import MediaKind, MediaProbe, build_video_plan, iter_extract_frames, probe_media

logger = logging.getLogger(__name__)

FilterMode = Literal["hyvis_config", "sandbox"]
RowStatusKind = Literal["emitted", "below_threshold", "excluded", "category_filtered", "cap_limit"]

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_EMPTY_INDEX = QModelIndex()
_INSPECT_FLOOR_SCORE = 0.02

_MEDIA_FILE_FILTER = (
    "Media (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.apng *.tiff *.tif *.jxl *.avif *.heic *.heif *.ico *.qoi "
    "*.mp4 *.mkv *.webm *.mov *.avi *.m4v *.flv *.wmv *.ts *.mts *.ogv);;All Files (*)"
)


# region Data Models & Helpers


ModelKey = tuple[str, str | None, str | None, str, str, str | None]


@dataclass(slots=True)
class _TryoutItem:
    path: Path
    status: Literal["pending", "running", "done", "error"] = "pending"
    error_msg: str = ""
    progress_done: int = 0
    progress_total: int = 0


@dataclass(frozen=True, slots=True)
class _SampledFrameResult:
    index: int
    source_index: int | None
    timestamp_s: float | None
    raw_result: TagResult


@dataclass(slots=True)
class _CachedInference:
    raw_result: TagResult
    elapsed_ms: float
    media_kind: MediaKind = "image"
    frame_results: tuple[_SampledFrameResult, ...] = ()
    planned_frames: int = 1
    duplicates_skipped: int = 0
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


class _BoundedMediaCache:
    """Size- and count-bounded LRU cache using OrderedDict."""

    def __init__(self, *, max_items: int, max_bytes: int) -> None:
        self._max_items = max(1, int(max_items))
        self._max_bytes = max(1, int(max_bytes))
        self._entries: OrderedDict[str, tuple[Any, int]] = OrderedDict()
        self._total_bytes: int = 0

    def get(self, key: str) -> Any | None:
        item = self._entries.get(key)
        if item is None:
            return None
        self._entries.move_to_end(key)
        return item[0]

    def __contains__(self, key: str) -> bool:
        return key in self._entries

    def put(self, key: str, value: Any, nbytes: int) -> None:
        size = max(0, int(nbytes))
        if key in self._entries:
            _old_val, old_sz = self._entries.pop(key)
            self._total_bytes -= old_sz
        self._entries[key] = (value, size)
        self._total_bytes += size
        while len(self._entries) > 1 and (
            len(self._entries) > self._max_items or self._total_bytes > self._max_bytes
        ):
            _k, (_evicted, ev_sz) = self._entries.popitem(last=False)
            self._total_bytes -= ev_sz

    def pop(self, key: str, default: Any = None) -> Any:
        item = self._entries.pop(key, None)
        if item is not None:
            self._total_bytes -= item[1]
            return item[0]
        return default

    def clear(self) -> None:
        self._entries.clear()
        self._total_bytes = 0


def _qpixmaps_bytes(pixmaps: Sequence[QPixmap]) -> int:
    return sum(max(0, px.width() * px.height() * 4) for px in pixmaps if not px.isNull())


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
    video_cfg: VideoConfig | None = None,
    include_dropped: bool,
) -> tuple[list[TryoutTagRow], int]:
    """
    Run HyVis exact VRT pipeline + Two-Stage extractor over `raw_result`.
    Returns `(rows, emitted_count)`.
    """
    compiled = compile_output_filter(output_filter)
    threshold_map, fallback = resolve_effective_thresholds(session, output_filter, video_cfg=video_cfg)
    pipeline = build_transform_pipeline(session, output_filter, video_cfg=video_cfg)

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
                label = "Category"
            elif norm in passed_norms:
                kind = "cap_limit"
                label = "Capped"
            else:
                kind = "below_threshold"
                label = "Low score"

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


class _MediaPrepareSignals(QObject):
    ready = Signal(int, str, object, object)  # (gen, path_str, MediaProbe, payload)
    error = Signal(int, str, str)  # (gen, path_str, error_msg)
    finished = Signal(object)  # worker self


class _MediaPrepareWorker(QRunnable):
    """Background media prober & preview decoder so selecting videos/animations never blocks UI."""

    def __init__(self, gen: int, path: Path) -> None:
        super().__init__()
        self.gen = gen
        self.path = path
        self.signals = _MediaPrepareSignals()

    def run(self) -> None:
        ps = str(self.path)
        try:
            probe = probe_media(self.path)
            if probe.kind == "image":
                payload: Any = load_preview_qimages(self.path)
            elif probe.kind == "animated_image":
                payload = load_animated_qimages(self.path)
            else:
                payload = decode_pyav_qimage_at(self.path, 0.0, rotation=int(getattr(probe, "rotation", 0) or 0))
            self.signals.ready.emit(self.gen, ps, probe, payload)
        except Exception as exc:
            self.signals.error.emit(self.gen, ps, str(exc))
        finally:
            self.signals.finished.emit(self)


class _TryoutInferSignals(QObject):
    item_started = Signal(str)
    item_progress = Signal(str, int, int)
    item_done = Signal(str, object)
    item_error = Signal(str, str)
    finished = Signal(bool)


class _TryoutInferWorker(QRunnable):
    """Runs batched inference on static images and sampled video/animation frames."""

    def __init__(
        self,
        session: Any,
        paths: list[Path],
        *,
        video_cfg: VideoConfig,
        batch_size: int = 1,
        ffmpeg_fallback: bool = True,
    ) -> None:
        super().__init__()
        self.session = session
        self.paths = list(paths)
        self.video_cfg = video_cfg
        self.batch_size = max(1, int(batch_size))
        self.ffmpeg_fallback = ffmpeg_fallback
        self.signals = _TryoutInferSignals()

    def _run_static_batch(self, static_paths: list[Path]) -> None:
        def _fallback_loader(path: Path, orig_exc: Exception) -> Image.Image:
            if not self.ffmpeg_fallback or not isinstance(orig_exc, UnidentifiedImageError):
                raise orig_exc
            from hyvis.video.extractor import decode_image_ffmpeg_fallback

            return decode_image_ffmpeg_fallback(path)

        path_strs = [str(p) for p in static_paths]
        batches = self.session.infer_batches(
            static_paths,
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
                        payload = _CachedInference(
                            raw_result=res,
                            elapsed_ms=per_item_ms,
                            media_kind="image",
                        )
                        self.signals.item_done.emit(str(item.input_ref), payload)

                t_batch0 = time.perf_counter()
        finally:
            batches.close()

    def _run_multiframe_file(self, path: Path, probe: MediaProbe) -> None:
        ps = str(path)
        t0 = time.perf_counter()
        plan_cfg = self.video_cfg.to_plan_config()
        plan = build_video_plan(
            probe,
            config=plan_cfg,
            extract_keyframes=self.video_cfg.extract_keyframes,
            max_keyframes=self.video_cfg.max_keyframes,
        )
        dedup_stats: dict[str, int] = {"skipped": 0}
        frame_metas: list[tuple[int, int | None, float | None]] = []

        def _frame_images():
            for frame in iter_extract_frames(
                path,
                config=plan_cfg,
                probe=probe,
                plan=plan,
                extract_keyframes=self.video_cfg.extract_keyframes,
                max_keyframes=self.video_cfg.max_keyframes,
                deduplicate=self.video_cfg.deduplicate_frames,
                dedup_threshold=self.video_cfg.dedup_threshold,
                dedup_stats=dedup_stats,
            ):
                if self.session.is_cancellation_requested():
                    break
                frame_metas.append((frame.index, frame.source_index, frame.timestamp_s))
                yield frame.image

        def _frame_refs():
            idx = 0
            while idx < len(frame_metas):
                yield frame_metas[idx][0]
                idx += 1

        agg = FrameMaxAggregator()
        per_frame: list[_SampledFrameResult] = []
        self.signals.item_progress.emit(ps, 0, plan.target_count)

        batches = self.session.infer_batches(
            _frame_images(),
            refs=_frame_refs(),
            batch_size=self.batch_size,
            on_item_error="record",
        )
        try:
            for chunk in batches:
                if chunk.errors:
                    self.signals.item_error.emit(ps, chunk.errors[0].message)
                    return

                for item in chunk.items:
                    res = item.result
                    if not isinstance(res, TagResult):
                        self.signals.item_error.emit(
                            ps,
                            f"Expected TagResult from tagger model, got {type(res).__name__}",
                        )
                        return
                    f_idx = int(item.input_ref)
                    _, src_idx, ts_s = frame_metas[f_idx]
                    agg.update(res)
                    per_frame.append(
                        _SampledFrameResult(
                            index=f_idx,
                            source_index=src_idx,
                            timestamp_s=ts_s,
                            raw_result=res,
                        )
                    )

                self.signals.item_progress.emit(ps, agg.frame_count, plan.target_count)
        finally:
            batches.close()

        if self.session.is_cancellation_requested():
            return
        if agg.frame_count == 0:
            self.signals.item_error.emit(ps, "Decoded 0 usable frames.")
            return

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        payload = _CachedInference(
            raw_result=agg.finalize(),
            elapsed_ms=elapsed_ms,
            media_kind=probe.kind,
            frame_results=tuple(per_frame),
            planned_frames=plan.target_count,
            duplicates_skipped=dedup_stats.get("skipped", 0),
        )
        self.signals.item_done.emit(ps, payload)

    def run(self) -> None:
        from vibe.exceptions import InferenceCancelled

        cancelled = False
        static_paths: list[Path] = []
        multiframe_items: list[tuple[Path, MediaProbe]] = []

        for p in self.paths:
            try:
                probe = probe_media(p)
                if probe.kind == "image":
                    static_paths.append(p)
                else:
                    multiframe_items.append((p, probe))
            except Exception as exc:
                self.signals.item_error.emit(str(p), str(exc))

        try:
            if static_paths and not self.session.is_cancellation_requested():
                self.signals.item_started.emit(str(static_paths[0]))
                self._run_static_batch(static_paths)

            for m_path, m_probe in multiframe_items:
                if self.session.is_cancellation_requested():
                    cancelled = True
                    break
                self.signals.item_started.emit(str(m_path))
                try:
                    self._run_multiframe_file(m_path, m_probe)
                except InferenceCancelled:
                    cancelled = True
                    break
                except Exception as exc:
                    self.signals.item_error.emit(str(m_path), str(exc))
        except InferenceCancelled:
            cancelled = True
        except Exception as exc:
            for p in static_paths:
                self.signals.item_error.emit(str(p), str(exc))
        finally:
            self.signals.finished.emit(cancelled)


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
                return f"{row.score:.3f}"
            if col == self.COL_THRESHOLD:
                return f"{row.threshold:.3f}" if row.threshold is not None else "-"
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
            if col == self.COL_STATUS:
                status_tips = {
                    "emitted": "Tag passed all filters and would be emitted.",
                    "below_threshold": "Dropped: score is below the active threshold.",
                    "excluded": "Dropped: matched exclude_tags.",
                    "category_filtered": "Dropped: category is not in allowed_categories.",
                    "cap_limit": "Dropped: exceeded max_tags_per_category or max_tags_per_subset.",
                }
                return status_tips.get(row.status_kind, row.status_text)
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


# endregion


# region Main Tryout Widget & Dialog


class ModelTryoutWidget(ThemeSubscriberMixin, QWidget):
    """Reusable multi-image model inference & filter sandbox widget."""

    session_changed = Signal()
    model_loaded = Signal()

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
        self._pixmap_cache = _BoundedMediaCache(max_items=10, max_bytes=100 * 1024 * 1024)
        self._probe_cache: dict[str, MediaProbe] = {}
        self._anim_cache = _BoundedMediaCache(max_items=2, max_bytes=100 * 1024 * 1024)
        self._video_frame0_cache = _BoundedMediaCache(max_items=8, max_bytes=32 * 1024 * 1024)
        self._preview_gen: int = 0
        self._loading_preview_path: str | None = None
        self._active_prepare_workers: set[_MediaPrepareWorker] = set()

        self._config_refresh_timer = QTimer(self)
        self._config_refresh_timer.setSingleShot(True)
        self._config_refresh_timer.setInterval(150)
        self._config_refresh_timer.timeout.connect(self._reapply_filters)

        self._transient_status_msg: str | None = None
        self._transient_status_timer = QTimer(self)
        self._transient_status_timer.setSingleShot(True)
        self._transient_status_timer.setInterval(2000)
        self._transient_status_timer.timeout.connect(self._clear_transient_bottom_status)

        self.setAcceptDrops(True)
        self._setup_ui()
        self._populate_model_ids()
        self.sync_from_config(select_model_index=initial_model_index if config_provider else None)
        self.refresh_theme()

        self._top_drag_filter = _TopBarDragFilter(self)
        self.top_bar_widget.installEventFilter(self._top_drag_filter)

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
        files_bar.addWidget(QLabel("<b>Files</b>", left_pane))
        files_bar.addStretch(1)

        self.add_files_btn = AppButton(
            "Add Media...",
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
        self.files_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.files_tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        f_hdr = self.files_tree.header()
        f_hdr.setStretchLastSection(False)
        f_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        f_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.files_tree.currentItemChanged.connect(self._on_tree_current_changed)
        self.files_tree.itemSelectionChanged.connect(self._sync_action_buttons)
        QShortcut(QKeySequence.StandardKey.Delete, self.files_tree, self._on_remove_selected_file, context=Qt.ShortcutContext.WidgetShortcut)
        install_smooth_scroll(self.files_tree)
        left_layout.addWidget(self.files_tree)

        self.preview_box = MediaViewer(
            placeholder='Drop image(s) or video(s) here or click "Add Images..."',
            parent=left_pane,
        )
        self.preview_box.files_dropped.connect(self.add_files)
        self.preview_box.zoom_changed.connect(lambda _z: self._update_bottom_status_label())
        self.preview_box.tick_selected.connect(self._on_viewer_tick_selected)
        left_layout.addWidget(self.preview_box, stretch=1)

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

        self.frame_scope_widget = QWidget(right_pane)
        fs_row = QHBoxLayout(self.frame_scope_widget)
        fs_row.setContentsMargins(0, 0, 0, 0)
        fs_row.setSpacing(8)
        fs_row.addWidget(QLabel("Sampled Frame:", self.frame_scope_widget))
        self.frame_scope_combo = QComboBox(self.frame_scope_widget)
        self.frame_scope_combo.currentIndexChanged.connect(self._on_frame_scope_changed)
        fs_row.addWidget(self.frame_scope_combo, stretch=1)
        self.frame_scope_widget.setVisible(False)
        right_layout.addWidget(self.frame_scope_widget)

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
        self.results_table.setColumnWidth(TryoutResultsModel.COL_CATEGORY, 95)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_SCORE, 68)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_THRESHOLD, 74)
        self.results_table.setColumnWidth(TryoutResultsModel.COL_STATUS, 90)

        self.results_table.doubleClicked.connect(self._on_row_double_clicked)
        self.results_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.results_table.customContextMenuRequested.connect(self._on_results_context_menu)
        install_smooth_scroll(self.results_table)
        right_layout.addWidget(self.results_table, stretch=1)

        splitter.addWidget(right_pane)
        splitter.setStretchFactor(0, 50)
        splitter.setStretchFactor(1, 50)
        splitter.setSizes([700, 700])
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

        self.bottom_status_lbl = SemanticLabel(
            "No images queued", role=TextRole.MUTED, parent=bottom_bar_widget, word_wrap=False
        )
        self.bottom_status_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.bottom_status_lbl.setMinimumWidth(0)
        action_bar.addWidget(self.bottom_status_lbl, stretch=1)

        self.batch_lbl = QLabel("Batch:", bottom_bar_widget)
        action_bar.addWidget(self.batch_lbl)

        self.batch_spin = QSpinBox(bottom_bar_widget)
        self.batch_spin.setRange(1, 16384)
        self.batch_spin.setValue(1)
        self.batch_spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.batch_spin.setToolTip(
            "Max images or video frames processed per forward pass (1-16384)."
            + chr(10)
            + "Independent of your main Models configuration."
        )
        action_bar.addWidget(self.batch_spin)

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
        self.session_drawer = OverlayDrawer(
            self._body_host,
            title="Model Session",
            expanded=True,
            parent=self._body_host,
        )
        self.session_drawer.set_protected_widgets([self.drawer_toggle_btn, self.load_btn, self.unload_btn])
        self.session_drawer.expandedChanged.connect(self._on_drawer_expanded_changed)
        drawer_frame = self.session_drawer.frame()

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.config_preset_lbl = QLabel("Configured:", drawer_frame)
        self.config_preset_combo = QComboBox(drawer_frame)
        self.config_preset_combo.currentIndexChanged.connect(self._on_config_preset_changed)
        form.addRow(self.config_preset_lbl, self.config_preset_combo)

        self.config_preset_hint = SemanticLabel(
            "Synced with Models page; editing below switches to Custom.",
            role=TextRole.MUTED,
            parent=drawer_frame,
            word_wrap=False,
        )
        form.addRow("", self.config_preset_hint)
        if self._config_provider is None:
            self.config_preset_lbl.setVisible(False)
            self.config_preset_combo.setVisible(False)
            self.config_preset_hint.setVisible(False)

        self.model_id_combo = QComboBox(drawer_frame)
        self.model_id_combo.setEditable(True)
        self.model_id_combo.currentTextChanged.connect(self._on_model_id_changed)
        form.addRow("Model:", self.model_id_combo)

        self.variant_combo = QComboBox(drawer_frame)
        self.variant_combo.currentIndexChanged.connect(self._on_runtime_param_changed)
        form.addRow("Variant:", self.variant_combo)

        runtime_row_widget = QWidget(drawer_frame)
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
            parent=drawer_frame,
        )
        self.source_picker.textChanged.connect(lambda _: self._on_runtime_param_changed())
        form.addRow("Source:", self.source_picker)

        self.session_drawer.setContentLayout(form)

    def _on_drawer_expanded_changed(self, expanded: bool) -> None:
        self.drawer_toggle_btn.setText("☰ Model Settings ▴" if expanded else "☰ Model Settings ▾")
        self.drawer_toggle_btn.setToolTip(
            "Collapse model settings drawer" if expanded else "Expand model settings drawer"
        )

    def _toggle_drawer(self) -> None:
        self.session_drawer.toggle()

    def refresh_theme(self) -> None:
        t = self.tokens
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

    @staticmethod
    def _model_cfg_key(model_cfg: Any) -> ModelKey:
        raw_b = str(model_cfg.backend).strip().lower() if model_cfg.backend else ""
        norm_b = None if raw_b in ("", "auto") else raw_b
        return (
            str(model_cfg.model_id).strip(),
            str(model_cfg.variant_id) if model_cfg.variant_id else None,
            norm_b,
            str(model_cfg.device or "auto").strip() or "auto",
            str(model_cfg.precision or "auto").strip() or "auto",
            str(model_cfg.source).strip() or None,
        )

    def _update_preset_hint_visibility(self) -> None:
        if not hasattr(self, "config_preset_hint"):
            return
        show = self._config_provider is not None and self._selected_model_index is not None
        self.config_preset_hint.setVisible(show)
        if hasattr(self, "session_drawer"):
            QTimer.singleShot(0, self.session_drawer.reposition)

    def _mark_custom_preset_if_needed(self) -> None:
        if self._is_syncing_ui or self._config_provider is None:
            return
        if self._selected_model_index is not None:
            self._selected_model_index = None
            self.config_preset_combo.blockSignals(True)
            self.config_preset_combo.setCurrentIndex(self.config_preset_combo.count() - 1)
            self.config_preset_combo.blockSignals(False)
            self._update_preset_hint_visibility()

    def sync_from_config(self, *, select_model_index: int | None = None) -> None:
        """Refresh configured models list and sync active preset one-way from MainWindow."""
        if self._config_provider is None:
            return

        cfg = self._config_provider()
        models = list(cfg.inference.models)
        applied_model_sync = False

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
                target_cfg = models[target_idx]
                if select_model_index is not None:
                    self._apply_model_config(target_cfg)
                    if hasattr(self, "batch_spin"):
                        self.batch_spin.setValue(max(1, int(target_cfg.batch_size)))
                    applied_model_sync = True
                elif self._model_cfg_key(target_cfg) != self._current_model_key():
                    self._apply_model_config(target_cfg)
                    applied_model_sync = True
            else:
                self.config_preset_combo.setCurrentIndex(self.config_preset_combo.count() - 1)
                self._selected_model_index = None
            self.config_preset_combo.blockSignals(False)
        finally:
            self._is_syncing_ui = False

        self._update_preset_hint_visibility()
        if applied_model_sync:
            self._update_preset_hint_visibility()
            self._refresh_file_list_statuses()
            self._update_session_status_label()
            self._sync_action_buttons()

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
            self._update_preset_hint_visibility()
            return
        cfg = self._config_provider()
        if 0 <= int(data) < len(cfg.inference.models):
            self._selected_model_index = int(data)
            target_cfg = cfg.inference.models[int(data)]
            self._is_syncing_ui = True
            try:
                self._apply_model_config(target_cfg)
                if hasattr(self, "batch_spin"):
                    self.batch_spin.setValue(max(1, int(target_cfg.batch_size)))
            finally:
                self._is_syncing_ui = False
            self._refresh_file_list_statuses()
            self._update_session_status_label()
            self._sync_action_buttons()
            self._reapply_filters()

    def _on_model_id_changed(self, text: str) -> None:
        if self._is_syncing_ui:
            return
        self._mark_custom_preset_if_needed()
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
        self._mark_custom_preset_if_needed()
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
        self._mark_custom_preset_if_needed()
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
        self.model_loaded.emit()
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

    def _selected_file_rows(self) -> list[int]:
        rows = [self.files_tree.indexOfTopLevelItem(it) for it in self.files_tree.selectedItems()]
        rows = sorted({r for r in rows if 0 <= r < len(self._items)})
        if not rows and 0 <= (cur := self._current_file_row()) < len(self._items):
            return [cur]
        return rows

    def _on_add_files_clicked(self) -> None:
        paths_str, _ = QFileDialog.getOpenFileNames(
            self, "Select Image(s) or Video(s) for Model Tryout", "", _MEDIA_FILE_FILTER
        )
        if paths_str:
            self.add_files([Path(p) for p in paths_str])

    def add_files(self, paths: Sequence[Path]) -> None:
        if self.session_drawer.isExpanded():
            self.session_drawer.setExpanded(False)

        existing = {str(item.path) for item in self._items}
        added_any = False

        for raw_p in paths:
            p = raw_p.resolve()
            if not p.is_file() or str(p) in existing:
                continue
            existing.add(str(p))
            self._items.append(_TryoutItem(path=p))
            added_any = True

        if added_any:
            self._refresh_file_list_statuses(select_row=len(self._items) - 1)
            self._sync_action_buttons()

    def _on_remove_selected_file(self) -> None:
        rows = self._selected_file_rows()
        if not rows:
            return
        first_row = rows[0]
        for row in reversed(rows):
            removed = self._items.pop(row)
            key_str = str(removed.path)
            self._pixmap_cache.pop(key_str, None)
            self._probe_cache.pop(key_str, None)
            self._anim_cache.pop(key_str, None)
            self._video_frame0_cache.pop(key_str, None)
            for cache_key in [k for k in self._raw_cache if k[0] == key_str]:
                self._raw_cache.pop(cache_key, None)

        next_row = min(first_row, len(self._items) - 1)
        self._refresh_file_list_statuses(select_row=next_row if next_row >= 0 else None)
        self._sync_action_buttons()

    def _on_clear_files(self) -> None:
        self._items.clear()
        self._raw_cache.clear()
        self._pixmap_cache.clear()
        self._probe_cache.clear()
        self._anim_cache.clear()
        self._video_frame0_cache.clear()
        self._preview_gen += 1
        self._loading_preview_path = None
        self._refresh_file_list_statuses(select_row=None)
        self.preview_box.clear()
        self.frame_scope_widget.setVisible(False)
        self._table_model.clear()
        self._update_bottom_status_label()
        self._sync_action_buttons()

    def _show_transient_bottom_status(self, message: str) -> None:
        self._transient_status_msg = message
        self._transient_status_timer.start()
        self._update_bottom_status_label()

    def _clear_transient_bottom_status(self) -> None:
        self._transient_status_msg = None
        self._update_bottom_status_label()

    def _update_bottom_status_label(self) -> None:
        if not hasattr(self, "bottom_status_lbl"):
            return
        if self._transient_status_msg:
            self.bottom_status_lbl.setText(self._transient_status_msg)
            self.bottom_status_lbl.setToolTip(self._transient_status_msg)
            return

        total = len(self._items)
        if total == 0:
            self.bottom_status_lbl.setText("No media queued")
            self.bottom_status_lbl.setToolTip("No media queued")
            return

        active_key = self._loaded_key or self._current_model_key()
        done_n = sum(1 for it in self._items if (str(it.path), active_key) in self._raw_cache)
        err_n = sum(1 for it in self._items if it.status == "error")
        pend_n = max(0, total - done_n - err_n)
        noun = "file" if total == 1 else "files"
        queue_parts = [f"{total} {noun}"]
        if done_n:
            queue_parts.append(f"{done_n} inferred")
        if pend_n:
            queue_parts.append(f"{pend_n} pending")
        if err_n:
            queue_parts.append(f"{err_n} failed")

        sections = [" · ".join(queue_parts)]
        row = self._current_file_row()
        if 0 <= row < len(self._items):
            item = self._items[row]
            ps = str(item.path)
            inf = self._raw_cache.get((ps, active_key))
            probe = self._probe_cache.get(ps)
            if item.status == "error" and item.error_msg:
                sections.append(f"Error: {item.error_msg}")
            elif self._loading_preview_path == ps:
                sections.append("Loading media preview...")
            elif probe is not None and probe.kind in ("video", "animated_image"):
                size_str = _format_bytes(item.path.stat().st_size) if item.path.exists() else "?"
                meta_parts = [f"{probe.width}x{probe.height} {probe.format_name.upper()}", size_str]
                if probe.duration_s is not None:
                    meta_parts.append(f"{probe.duration_s:.1f}s")
                meta_parts.append(f"{self.preview_box.zoom_percent()}%")
                if inf is not None:
                    dup_note = f" ({inf.duplicates_skipped} dup)" if inf.duplicates_skipped else ""
                    meta_parts.append(f"{len(inf.frame_results)}/{inf.planned_frames} fr{dup_note}")
                    meta_parts.append(f"{inf.elapsed_ms:.0f} ms")
                sections.append(" · ".join(meta_parts))
            elif (cached_pix := self._pixmap_cache.get(ps)) is not None:
                _mips, w, h, fmt, _is_anim = cached_pix
                size_str = _format_bytes(item.path.stat().st_size) if item.path.exists() else "?"
                meta_parts = [f"{w}x{h} {fmt}", size_str, f"{self.preview_box.zoom_percent()}%"]
                if inf is not None:
                    meta_parts.append(f"{inf.elapsed_ms:.0f} ms")
                sections.append(" · ".join(meta_parts))

        full_text = "  |  ".join(sections)
        self.bottom_status_lbl.setText(full_text)
        self.bottom_status_lbl.setToolTip(full_text)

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
                if item.progress_total > 1:
                    status_txt = f"◌ {item.progress_done}/{item.progress_total} fr"
                else:
                    status_txt = "◌ Running..."
                color = QColor(t.status_warning)
            elif item.status == "error":
                status_txt = "▲ Error"
                color = QColor(t.status_danger)
            elif cached is not None:
                ms_str = f"{cached.elapsed_ms:.1f} ms" if cached.elapsed_ms < 10.0 else f"{cached.elapsed_ms:.0f} ms"
                if cached.frame_results:
                    status_txt = f"● {len(cached.frame_results)} fr · {ms_str}"
                else:
                    status_txt = f"● {ms_str}"
                color = QColor(t.status_success)
            else:
                status_txt = "○ Pending"
                color = QColor(t.text_muted)

            tw_item = QTreeWidgetItem([item.path.name, status_txt])
            tw_item.setToolTip(0, item.error_msg or ps)
            if item.error_msg:
                col1_tip = item.error_msg
            elif cached is not None and cached.frame_results:
                dup_tip = f", {cached.duplicates_skipped} duplicate(s) skipped" if cached.duplicates_skipped else ""
                col1_tip = f"{len(cached.frame_results)}/{cached.planned_frames} frame(s) inferred{dup_tip} in {cached.elapsed_ms:.1f} ms"
            else:
                col1_tip = status_txt
            tw_item.setToolTip(1, col1_tip)
            tw_item.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            tw_item.setForeground(1, color)
            self.files_tree.addTopLevelItem(tw_item)

        if self._items and cur_row is not None and 0 <= cur_row < len(self._items):
            target_item = self.files_tree.topLevelItem(cur_row)
            if target_item is not None:
                self.files_tree.setCurrentItem(target_item)
        self.files_tree.blockSignals(False)

        if select_row is not None or not self._items:
            self._on_item_selected(self._current_file_row())
        else:
            self._sync_frame_scope_for_current_item()
            self._update_bottom_status_label()
            self._reapply_filters()

    def _on_tree_current_changed(
        self,
        current: QTreeWidgetItem | None,
        previous: QTreeWidgetItem | None,
    ) -> None:
        del previous
        row = self.files_tree.indexOfTopLevelItem(current) if current is not None else -1
        self._on_item_selected(row)

    def _on_item_selected(self, row: int) -> None:
        self._preview_gen += 1
        self._loading_preview_path = None

        if not (0 <= row < len(self._items)):
            self.preview_box.clear()
            self.frame_scope_widget.setVisible(False)
            self._table_model.clear()
            self._update_bottom_status_label()
            self._sync_action_buttons()
            return

        item = self._items[row]
        ps = str(item.path)
        probe = self._probe_cache.get(ps)

        if probe is not None:
            if probe.kind == "image" and (cached_pix := self._pixmap_cache.get(ps)) is not None:
                self.preview_box.load_static_mips(cached_pix[0])
                self._sync_frame_scope_for_current_item()
                self._update_bottom_status_label()
                self._reapply_filters()
                self._sync_action_buttons()
                return
            if probe.kind == "animated_image" and (cached_anim := self._anim_cache.get(ps)) is not None:
                self.preview_box.set_prepared_animated(item.path, *cached_anim)
                self._sync_frame_scope_for_current_item()
                self._update_bottom_status_label()
                self._reapply_filters()
                self._sync_action_buttons()
                return
            if probe.kind == "video" and (cached_f0 := self._video_frame0_cache.get(ps)) is not None:
                self.preview_box.set_prepared_video(
                    item.path,
                    probe=probe,
                    frame0=cached_f0,
                )
                self._sync_frame_scope_for_current_item()
                self._update_bottom_status_label()
                self._reapply_filters()
                self._sync_action_buttons()
                return

        self._loading_preview_path = ps
        self.preview_box.show_loading(f"Loading {item.path.name}...")
        self.frame_scope_widget.setVisible(False)
        self._update_bottom_status_label()
        self._reapply_filters()
        self._sync_action_buttons()

        worker = _MediaPrepareWorker(self._preview_gen, item.path)
        self._active_prepare_workers.add(worker)
        worker.signals.ready.connect(self._on_media_prepared)
        worker.signals.error.connect(self._on_media_prepare_error)
        worker.signals.finished.connect(self._active_prepare_workers.discard)
        QThreadPool.globalInstance().start(worker)

    def _on_media_prepared(self, gen: int, path_str: str, probe: MediaProbe, payload: Any) -> None:
        self._probe_cache[path_str] = probe
        if probe.kind == "image":
            qimgs, w, h, fmt, is_anim = payload
            mips = tuple(QPixmap.fromImage(qi) for qi in qimgs)
            entry = (mips, w, h, fmt, is_anim)
            self._pixmap_cache.put(path_str, entry, _qpixmaps_bytes(mips))
        elif probe.kind == "animated_image":
            qimgs, times_s, durations_ms = payload
            pixmaps = [QPixmap.fromImage(qi) for qi in qimgs]
            entry_a = (pixmaps, times_s, durations_ms)
            self._anim_cache.put(path_str, entry_a, _qpixmaps_bytes(pixmaps))
        else:
            frame0 = QPixmap.fromImage(payload) if payload is not None else None
            if frame0 is not None:
                self._video_frame0_cache.put(path_str, frame0, _qpixmaps_bytes((frame0,)))

        if gen != self._preview_gen or self._is_closing:
            return
        self._loading_preview_path = None
        row = self._current_file_row()
        if not (0 <= row < len(self._items)) or str(self._items[row].path) != path_str:
            return

        if probe.kind == "image":
            if (entry := self._pixmap_cache.get(path_str)) is not None:
                self.preview_box.load_static_mips(entry[0])
        elif probe.kind == "animated_image":
            if (entry_a := self._anim_cache.get(path_str)) is not None:
                self.preview_box.set_prepared_animated(self._items[row].path, *entry_a)
        else:
            f0 = self._video_frame0_cache.get(path_str)
            self.preview_box.set_prepared_video(
                self._items[row].path,
                probe=probe,
                frame0=f0,
            )

        self._sync_frame_scope_for_current_item()
        self._update_bottom_status_label()
        self._reapply_filters()
        self._sync_action_buttons()

    def _on_media_prepare_error(self, gen: int, path_str: str, err_msg: str) -> None:
        if gen != self._preview_gen or self._is_closing:
            return
        self._loading_preview_path = None
        row = self._current_file_row()
        if 0 <= row < len(self._items) and str(self._items[row].path) == path_str:
            self.preview_box.clear(placeholder="Preview unavailable:" + chr(10) + err_msg)
            self._update_bottom_status_label()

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
        return max(1, int(self.batch_spin.value())) if hasattr(self, "batch_spin") else 1

    def _ffmpeg_fallback_enabled(self) -> bool:
        if self._config_provider is not None:
            return bool(self._config_provider().hyvis.ffmpeg_decode_fallback)
        return True

    def _on_run_selected_clicked(self) -> None:
        rows = self._selected_file_rows()
        if rows:
            self._start_inference([self._items[r] for r in rows])

    def _on_run_all_clicked(self) -> None:
        if not self._items:
            return
        key = self._loaded_key or self._current_model_key()
        pending = [it for it in self._items if (str(it.path), key) not in self._raw_cache]
        self._start_inference(pending or list(self._items))

    def _active_video_config(self) -> VideoConfig:
        mode = self.filter_mode_combo.currentData() or "sandbox"
        if mode == "hyvis_config" and self._config_provider is not None:
            return self._config_provider().video
        return VideoConfig(enabled=True)

    def _start_inference(self, targets: list[_TryoutItem]) -> None:
        if not targets or self._session is None or self._active_infer_worker is not None:
            return
        if self._loaded_key != self._current_model_key():
            AppMessageDialog.information(
                self,
                "Model Settings Changed",
                "Model settings changed since loading. Click 'Load Model' before running inference.",
            )
            return

        for item in targets:
            item.status = "running"
            item.error_msg = ""
            item.progress_done = 0
            item.progress_total = 0
        self._refresh_file_list_statuses()

        self._active_infer_worker = _TryoutInferWorker(
            self._session,
            [it.path for it in targets],
            video_cfg=self._active_video_config(),
            batch_size=self._selected_batch_size(),
            ffmpeg_fallback=self._ffmpeg_fallback_enabled(),
        )
        self._active_infer_worker.signals.item_progress.connect(self._on_infer_item_progress)
        self._active_infer_worker.signals.item_done.connect(self._on_infer_item_done)
        self._active_infer_worker.signals.item_error.connect(self._on_infer_item_error)
        self._active_infer_worker.signals.finished.connect(self._on_infer_finished)
        self._sync_action_buttons()
        QThreadPool.globalInstance().start(self._active_infer_worker)

    def _on_infer_item_progress(self, path_str: str, done_frames: int, planned_frames: int) -> None:
        for idx, item in enumerate(self._items):
            if str(item.path) == path_str:
                item.progress_done = done_frames
                item.progress_total = planned_frames
                tw = self.files_tree.topLevelItem(idx)
                if tw is not None and planned_frames > 1:
                    tw.setText(1, f"◌ {done_frames}/{planned_frames} fr")
                break

    def _on_infer_item_done(self, path_str: str, payload: _CachedInference) -> None:
        if self._loaded_key is None:
            return
        self._raw_cache[(path_str, self._loaded_key)] = payload
        for item in self._items:
            if str(item.path) == path_str:
                item.status = "done"
                item.error_msg = ""
                item.progress_done = len(payload.frame_results)
                item.progress_total = payload.planned_frames
                break
        self._refresh_file_list_statuses()

    def _on_infer_item_error(self, path_str: str, err_msg: str) -> None:
        for item in self._items:
            if str(item.path) == path_str:
                item.status = "error"
                item.error_msg = err_msg
                break
        self._refresh_file_list_statuses()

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
        sel_rows = self._selected_file_rows()
        has_sel = bool(sel_rows)

        self.model_id_combo.setEnabled(not loading and not inferring)
        self.config_preset_combo.setEnabled(not loading and not inferring)
        self.device_combo.setEnabled(not loading and not inferring)
        self.source_picker.setEnabled(not loading and not inferring)
        self.batch_spin.setEnabled(not inferring)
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
            if len(sel_rows) > 1:
                sel_tip = f"Run inference on {len(sel_rows)} selected files."
            elif has_sel:
                sel_tip = "Run inference on the selected file."
            else:
                sel_tip = "Select an image or video in Files first."
            all_tip = "Run inference on all pending images (or re-run all if already inferred)."

        self.run_selected_btn.setToolTip(sel_tip)
        self.run_all_btn.setToolTip(all_tip)

    # endregion

    # region Filtering & Results Table

    def _sync_frame_scope_for_current_item(self) -> None:
        row = self._current_file_row()
        if not (0 <= row < len(self._items)) or self._loaded_key is None:
            self.frame_scope_widget.setVisible(False)
            self.preview_box.set_sampled_ticks((), None)
            return

        ps = str(self._items[row].path)
        cached = self._raw_cache.get((ps, self._loaded_key))
        if cached is None or not cached.frame_results:
            self.frame_scope_widget.setVisible(False)
            self.preview_box.set_sampled_ticks((), None)
            return

        ticks = tuple((fr.timestamp_s if fr.timestamp_s is not None else float(fr.index)) for fr in cached.frame_results)
        self.preview_box.set_sampled_ticks(ticks, None)

        self.frame_scope_combo.blockSignals(True)
        self.frame_scope_combo.clear()
        dup_note = f", {cached.duplicates_skipped} dup skipped" if cached.duplicates_skipped else ""
        self.frame_scope_combo.addItem(
            f"All Sampled Frames (Max · {len(cached.frame_results)} unique{dup_note})",
            userData=None,
        )
        for idx, fr in enumerate(cached.frame_results):
            if fr.timestamp_s is not None:
                mins, secs = divmod(fr.timestamp_s, 60.0)
                t_str = f"{int(mins)}:{secs:05.2f}"
            else:
                t_str = f"src #{fr.source_index}" if fr.source_index is not None else f"#{idx + 1}"
            self.frame_scope_combo.addItem(f"Frame #{idx + 1} ({t_str})", userData=idx)
        self.frame_scope_combo.setCurrentIndex(0)
        self.frame_scope_combo.blockSignals(False)
        self.frame_scope_widget.setVisible(True)

    def _on_frame_scope_changed(self) -> None:
        data = self.frame_scope_combo.currentData()
        if data is None:
            self.preview_box.set_active_tick_index(None)
        else:
            self.preview_box.seek_to_tick(int(data))
        self._reapply_filters()

    def _on_viewer_tick_selected(self, tick_idx: int) -> None:
        target_combo_idx = self.frame_scope_combo.findData(tick_idx)
        if target_combo_idx >= 0 and self.frame_scope_combo.currentIndex() != target_combo_idx:
            self.frame_scope_combo.blockSignals(True)
            self.frame_scope_combo.setCurrentIndex(target_combo_idx)
            self.frame_scope_combo.blockSignals(False)
            self._reapply_filters()

    def _resolve_active_output_filter(self) -> tuple[OutputFilterConfig, VideoConfig, str]:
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
                return cfg.resolved_output_filter(m_cfg), cfg.video, note
            return cfg.output_filter, cfg.video, "Using Global Output Filter from HyVis."

        return (
            OutputFilterConfig(
                default_threshold=float(self.sb_thresh_spin.value()),
                prefer_tag_level_thresholds=self.sb_tlt_chk.isChecked(),
                tag_level_threshold_relative_offset=float(self.sb_offset_spin.value()),
                replace_underscores_with_spaces=self.sb_spaces_chk.isChecked(),
            ),
            VideoConfig(enabled=True),
            "",
        )

    def _on_filter_mode_changed(self) -> None:
        mode = self.filter_mode_combo.currentData()
        self.sandbox_widget.setVisible(mode == "sandbox")
        self._reapply_filters()

    def _reapply_filters(self) -> None:
        eff_filter, eff_video_cfg, note = self._resolve_active_output_filter()

        row = self._current_file_row()
        probe = self._probe_cache.get(str(self._items[row].path)) if 0 <= row < len(self._items) else None
        is_multiframe = probe is not None and probe.kind in ("video", "animated_image")

        if is_multiframe and self.filter_mode_combo.currentData() == "hyvis_config" and not eff_video_cfg.enabled:
            warn = "Video & Animation processing is disabled in Active HyVis Config; previewing with its sampling settings."
            note = f"{note}{chr(10)}{warn}" if note else warn

        self.filter_note_lbl.setText(note)
        self.filter_note_lbl.setVisible(bool(note))

        if not (0 <= row < len(self._items)):
            self._table_model.clear()
            return

        item = self._items[row]
        if self._session is None or self._loaded_key is None:
            self._table_model.clear()
            return

        cached = self._raw_cache.get((str(item.path), self._loaded_key))
        if cached is None:
            self._table_model.clear()
            return

        raw_res = cached.raw_result
        frame_sel = self.frame_scope_combo.currentData() if self.frame_scope_widget.isVisible() else None
        if frame_sel is not None and 0 <= int(frame_sel) < len(cached.frame_results):
            raw_res = cached.frame_results[int(frame_sel)].raw_result

        apply_video_cfg = eff_video_cfg if (cached.media_kind in ("video", "animated_image") and eff_video_cfg.threshold_adjust_value != 0.0) else None
        rows, _emitted_count = _evaluate_tryout_rows(
            self._session,
            raw_res,
            eff_filter,
            video_cfg=apply_video_cfg,
            include_dropped=self.show_dropped_chk.isChecked(),
        )
        self._table_model.set_rows(rows)

    def _on_table_filter_changed(self) -> None:
        self._proxy_model.set_filters(self.search_edit.text(), self.category_combo.currentData())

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
                self._show_transient_bottom_status(f"Copied: {row.display_tag}")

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
        nl = chr(10)
        if chosen == act_disp:
            QApplication.clipboard().setText(nl.join(r.display_tag for r in rows))
            self._show_transient_bottom_status(f"Copied {len(rows)} tag(s) to clipboard")
        elif chosen == act_raw:
            QApplication.clipboard().setText(nl.join(r.raw_tag for r in rows))
            self._show_transient_bottom_status(f"Copied {len(rows)} raw tag(s) to clipboard")

    # endregion

    def shutdown(self) -> None:
        """Cancel any active inference and release loaded model weights."""
        self._is_closing = True
        self.session_drawer.shutdown()
        self.preview_box.shutdown()
        self._config_refresh_timer.stop()
        self._transient_status_timer.stop()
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
        self.resize(1400, 900)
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
