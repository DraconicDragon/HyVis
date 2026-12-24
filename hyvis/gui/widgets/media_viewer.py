"""
media_viewer.py — Reusable zoom/pan Lanczos mipmap media viewer widget.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import QFrame, QSizePolicy, QVBoxLayout, QWidget

from hyvis.gui.base_widgets import SemanticLabel
from hyvis.gui.theme import TextRole, ThemeSubscriberMixin


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    """Convert a PIL Image to an independent RGBA QPixmap."""
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    qimg = QImage(
        rgba.tobytes("raw", "RGBA"),
        rgba.width,
        rgba.height,
        rgba.width * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()
    return QPixmap.fromImage(qimg)


def load_preview_pixmap(path: Path, *, max_side: int = 4096) -> tuple[tuple[QPixmap, ...], int, int, str, bool]:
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

        mips: list[QPixmap] = [pil_to_qpixmap(upright)]
        cur = upright
        while max(cur.size) > 384:
            nw = max(1, cur.width // 2)
            nh = max(1, cur.height // 2)
            cur = cur.resize((nw, nh), Image.Resampling.LANCZOS)
            mips.append(pil_to_qpixmap(cur))

        return tuple(mips), orig_w, orig_h, fmt, is_anim


class MediaViewer(ThemeSubscriberMixin, QFrame):
    """Smooth zoom/pan media viewer with Lanczos mipmaps, cursor wheel zoom, drag pan, and Fit/100% pill."""

    files_dropped = Signal(list)
    zoom_changed = Signal(int)

    def __init__(self, *, placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._default_placeholder = placeholder or "Drop media here or click Add..."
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
            self._default_placeholder,
            role=TextRole.MUTED,
            parent=self,
        )
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._placeholder_label, stretch=1)

    def refresh_theme(self) -> None:
        pass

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
            self._placeholder_label.setText(placeholder or self._default_placeholder)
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
        self._emit_zoom()

    def _emit_zoom(self) -> None:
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
        self._emit_zoom()

    def set_actual_size(self) -> None:
        _, _, fit = self._base_box()
        if fit <= 0.0:
            return
        self._scale = min(20.0, max(1.0, 1.0 / fit)) if fit < 0.99 else 2.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self.update()
        self._emit_zoom()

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
            self._emit_zoom()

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
        self._emit_zoom()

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
