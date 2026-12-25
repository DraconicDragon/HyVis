"""
media_viewer.py — Reusable async zoom/pan media viewer for images, animated images, and videos.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from PIL import Image, ImageOps
from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMenu, QSizePolicy, QVBoxLayout, QWidget

from hyvis.gui.base_widgets import AppButton, Divider, SemanticLabel
from hyvis.gui.settings import MediaScalingMode, get_gui_settings, settings_signals
from hyvis.gui.theme import AppIcon, ButtonSize, ButtonVariant, TextRole, ThemeSubscriberMixin

if TYPE_CHECKING:
    from hyvis.video.extractor import MediaProbe

logger = logging.getLogger(__name__)

ViewerMediaKind = Literal["none", "image", "animated_image", "video"]


# region Image & Frame Conversion Helpers


def pil_to_qimage(img: Image.Image) -> QImage:
    """Convert a PIL Image to a thread-safe independent RGBA QImage."""
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    return QImage(
        rgba.tobytes("raw", "RGBA"),
        rgba.width,
        rgba.height,
        rgba.width * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    """Convert a PIL Image to an independent RGBA QPixmap (GUI thread only)."""
    return QPixmap.fromImage(pil_to_qimage(img))


def _scale_pil_max_side(img: Image.Image, max_side: int) -> Image.Image:
    if max(img.size) > max_side:
        copy = img.copy()
        copy.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        return copy
    return img


def load_preview_qimages(path: Path, *, max_side: int = 4096) -> tuple[tuple[QImage, ...], int, int, str, bool]:
    """Thread-safe image decode via Pillow (+ JXL/HEIF plugins) producing a Lanczos mipmap QImage pyramid."""
    from hyvis.video.extractor import _ensure_pillow_plugins

    _ensure_pillow_plugins()
    with Image.open(path) as img:
        orig_w, orig_h = img.size
        fmt = str(img.format or path.suffix.lstrip(".") or "image").upper()
        is_anim = bool(getattr(img, "is_animated", False)) or int(getattr(img, "n_frames", 1)) > 1
        upright = _scale_pil_max_side(ImageOps.exif_transpose(img), max_side)
        if upright.mode != "RGBA":
            upright = upright.convert("RGBA")

        mips: list[QImage] = [pil_to_qimage(upright)]
        cur = upright
        while max(cur.size) > 384:
            nw = max(1, cur.width // 2)
            nh = max(1, cur.height // 2)
            cur = cur.resize((nw, nh), Image.Resampling.LANCZOS)
            mips.append(pil_to_qimage(cur))

        return tuple(mips), orig_w, orig_h, fmt, is_anim


def load_preview_pixmap(path: Path, *, max_side: int = 4096) -> tuple[tuple[QPixmap, ...], int, int, str, bool]:
    """Decode image and build a Lanczos mipmap QPixmap pyramid (GUI thread only)."""
    qimgs, orig_w, orig_h, fmt, is_anim = load_preview_qimages(path, max_side=max_side)
    return tuple(QPixmap.fromImage(qi) for qi in qimgs), orig_w, orig_h, fmt, is_anim


def load_animated_qimages(
    path: Path,
    *,
    max_frames: int = 240,
    max_side: int = 1440,
) -> tuple[list[QImage], list[float], list[int]]:
    """
    Thread-safe loader for animated images returning `(qimages, cumulative_times_s, durations_ms)`.
    """
    from hyvis.video.extractor import _ensure_pillow_plugins

    _ensure_pillow_plugins()
    qimages: list[QImage] = []
    times_s: list[float] = []
    durations_ms: list[int] = []
    elapsed_ms = 0

    with Image.open(path) as img:
        n_frames = max(1, int(getattr(img, "n_frames", 1)))
        step = max(1, (n_frames + max_frames - 1) // max_frames)
        for frame_idx in range(0, n_frames, step):
            try:
                img.seek(frame_idx)
            except EOFError:
                break
            raw_dur = img.info.get("duration")
            dur_ms = int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else 100
            eff_dur = max(20, dur_ms * step)
            times_s.append(elapsed_ms / 1000.0)
            durations_ms.append(eff_dur)
            elapsed_ms += eff_dur
            scaled = _scale_pil_max_side(img.convert("RGBA"), max_side)
            qimages.append(pil_to_qimage(scaled))

    return qimages, times_s, durations_ms


def _av_frame_to_qimage(frame: Any, *, max_side: int = 1600, rotation: int = 0) -> QImage:
    """Fast SIMD PyAV frame conversion to thread-safe RGB888 QImage with optional rotation."""
    w = int(getattr(frame, "width", 0) or 0)
    h = int(getattr(frame, "height", 0) or 0)
    if w > 0 and h > 0 and max(w, h) > max_side:
        scale = max_side / max(w, h)
        tw = max(2, int(round(w * scale)) & ~1)  # noqa: RUF046
        th = max(2, int(round(h * scale)) & ~1)  # noqa: RUF046
        rgb_frame = frame.reformat(width=tw, height=th, format="rgb24")
    else:
        rgb_frame = frame.reformat(format="rgb24")

    arr = rgb_frame.to_ndarray()
    rot = round(float(rotation or getattr(frame, "rotation", 0) or 0)) % 360
    if rot == 90:
        arr = np.ascontiguousarray(np.rot90(arr, k=1))
    elif rot == 180:
        arr = np.ascontiguousarray(np.rot90(arr, k=2))
    elif rot == 270:
        arr = np.ascontiguousarray(np.rot90(arr, k=3))
    elif rot != 0:
        pil_img = Image.fromarray(arr, mode="RGB").rotate(rot, expand=True)
        return pil_to_qimage(pil_img)

    arr = np.ascontiguousarray(arr)
    ah, aw, _ = arr.shape
    return QImage(arr.data, aw, ah, aw * 3, QImage.Format.Format_RGB888).copy()


def decode_pyav_qimage_at(
    path: Path,
    target_s: float = 0.0,
    *,
    max_side: int = 1600,
    rotation: int = 0,
) -> QImage | None:
    """Thread-safe single video frame decode near `target_s` via PyAV."""
    from hyvis.video.extractor import _import_av

    av = _import_av()
    with av.open(str(path)) as container:
        if not container.streams.video:
            return None
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        start_s = float(stream.start_time * stream.time_base) if (stream.start_time and stream.time_base) else 0.0

        if target_s > 0.05 and stream.time_base is not None:
            pts = round((target_s + start_s) / stream.time_base)
            try:
                container.seek(pts, backward=True, stream=stream)
            except av.FFmpegError:
                pass

        chosen = None
        for frame in container.decode(stream):
            chosen = frame
            if target_s <= 0.05 or frame.time is None:
                break
            if (frame.time - start_s) + 1e-3 >= target_s:
                break

        if chosen is None:
            return None
        return _av_frame_to_qimage(chosen, max_side=max_side, rotation=rotation)


def _format_time(seconds: float) -> str:
    sec = max(0, int(seconds))
    mins, rem = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{rem:02d}"
    return f"{mins}:{rem:02d}"


# endregion


# region Async Video Seek & Playback Workers


class _SeekSignals(QObject):
    done = Signal(int, object)  # (seek_gen, QImage | None)
    finished = Signal(object)  # worker self


class _VideoSeekWorker(QRunnable):
    def __init__(self, seek_gen: int, path: Path, target_s: float, rotation: int) -> None:
        super().__init__()
        self.seek_gen = seek_gen
        self.path = path
        self.target_s = target_s
        self.rotation = rotation
        self.signals = _SeekSignals()

    def run(self) -> None:
        qimg: QImage | None = None
        try:
            qimg = decode_pyav_qimage_at(self.path, self.target_s, rotation=self.rotation)
        except Exception as exc:
            logger.debug("Async video seek failed: %s", exc)
        finally:
            self.signals.done.emit(self.seek_gen, qimg)
            self.signals.finished.emit(self)


class _PyAvPlaybackSignals(QObject):
    frame_ready = Signal(int, object, float)  # (play_gen, QImage, pos_s)
    ended = Signal(int)  # play_gen


class _PyAvPlaybackWorker(threading.Thread):
    """Background PyAV video playback thread paced to stream FPS."""

    def __init__(
        self,
        play_gen: int,
        path: Path,
        start_s: float,
        fps: float,
        rotation: int,
        loop: bool,
        signals: _PyAvPlaybackSignals,
    ) -> None:
        super().__init__(daemon=True)
        self.play_gen = play_gen
        self.path = path
        self.start_pos_s = max(0.0, start_s)
        self.fps = max(1.0, min(120.0, fps))
        self.rotation = rotation
        self.loop = loop
        self.signals = signals
        self.stop_event = threading.Event()

    def run(self) -> None:
        try:
            from hyvis.video.extractor import _import_av

            av = _import_av()
        except Exception:
            self.signals.ended.emit(self.play_gen)
            return

        cur_start = self.start_pos_s
        frame_interval = 1.0 / self.fps

        while not self.stop_event.is_set():
            try:
                with av.open(str(self.path)) as container:
                    if not container.streams.video:
                        break
                    stream = container.streams.video[0]
                    stream.thread_type = "AUTO"
                    base_s = (
                        float(stream.start_time * stream.time_base)
                        if (stream.start_time is not None and stream.time_base is not None)
                        else 0.0
                    )
                    if cur_start > 0.05 and stream.time_base is not None:
                        pts = round((cur_start + base_s) / stream.time_base)
                        try:
                            container.seek(pts, backward=True, stream=stream)
                        except av.FFmpegError:
                            pass

                    last_emit_wall = time.perf_counter()
                    pos_s = cur_start
                    for frame in container.decode(stream):
                        if self.stop_event.is_set():
                            return

                        rel_t = (float(frame.time) - base_s) if frame.time is not None else None
                        if rel_t is not None and rel_t + 0.02 < cur_start:
                            continue

                        qimg = _av_frame_to_qimage(frame, rotation=self.rotation)
                        pos_s = max(0.0, rel_t) if rel_t is not None else (pos_s + frame_interval)

                        now = time.perf_counter()
                        wait_s = frame_interval - (now - last_emit_wall)
                        if wait_s > 0.002 and self.stop_event.wait(wait_s):
                            return
                        last_emit_wall = time.perf_counter()

                        if self.stop_event.is_set():
                            return
                        self.signals.frame_ready.emit(self.play_gen, qimg, pos_s)
            except Exception as exc:
                logger.debug("Video playback error: %s", exc)
                break

            if not self.loop or self.stop_event.is_set():
                break
            cur_start = 0.0

        if not self.stop_event.is_set():
            self.signals.ended.emit(self.play_gen)


# endregion


# region Timeline Slider with Sampled Tick Marks


class _TimelineSlider(ThemeSubscriberMixin, QWidget):
    """Interactive seek timeline using theme accent color with sampled-frame tick markers."""

    seek_requested = Signal(float)
    scrub_started = Signal()
    scrub_ended = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(24)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._duration_s: float = 0.0
        self._position_s: float = 0.0
        self._ticks_s: tuple[float, ...] = ()
        self._active_tick_idx: int | None = None
        self._scrubbing: bool = False

    def set_range(self, duration_s: float) -> None:
        self._duration_s = max(0.0, float(duration_s))
        self._position_s = min(self._position_s, self._duration_s)
        self.update()

    def set_position(self, position_s: float) -> None:
        if self._scrubbing:
            return
        self._position_s = max(0.0, min(float(position_s), self._duration_s)) if self._duration_s > 0 else 0.0
        self.update()

    def set_ticks(self, ticks_s: tuple[float, ...], active_index: int | None = None) -> None:
        self._ticks_s = ticks_s
        self._active_tick_idx = active_index
        self.update()

    def set_active_tick(self, active_index: int | None) -> None:
        self._active_tick_idx = active_index
        self.update()

    def _x_to_seconds(self, x: float) -> float:
        pad = 7.0
        span = max(1.0, float(self.width()) - 2.0 * pad)
        frac = max(0.0, min(1.0, (x - pad) / span))
        return frac * self._duration_s

    def paintEvent(self, event: Any) -> None:
        del event
        t = self.tokens
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad = 7.0
        track_w = max(1.0, float(self.width()) - 2.0 * pad)
        cy = self.height() / 2.0
        track_h = 4.0
        track_rect = QRectF(pad, cy - track_h / 2.0, track_w, track_h)

        # Base track
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t.bg_control))
        painter.drawRoundedRect(track_rect, 2.0, 2.0)

        frac = (self._position_s / self._duration_s) if self._duration_s > 0.0 else 0.0
        frac = max(0.0, min(1.0, frac))

        # Accent progress fill
        if frac > 0.0:
            fill_rect = QRectF(pad, cy - track_h / 2.0, track_w * frac, track_h)
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(fill_rect, 2.0, 2.0)

        # Sampled frame ticks
        if self._duration_s > 0.0 and self._ticks_s:
            normal_pen = QPen(QColor(t.text_muted), 1.5)
            active_pen = QPen(QColor(t.accent), 2.5)
            for idx, tick_t in enumerate(self._ticks_s):
                tf = max(0.0, min(1.0, tick_t / self._duration_s))
                tx = pad + tf * track_w
                is_active = idx == self._active_tick_idx
                painter.setPen(active_pen if is_active else normal_pen)
                half_h = 7.0 if is_active else 4.5
                painter.drawLine(QPointF(tx, cy - half_h), QPointF(tx, cy + half_h))

        # Accent thumb knob
        kx = pad + frac * track_w
        painter.setPen(QPen(QColor(t.bg_surface), 1.5))
        painter.setBrush(QColor(t.accent))
        painter.drawEllipse(QPointF(kx, cy), 5.8, 5.8)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._duration_s > 0.0 and event.button() == Qt.MouseButton.LeftButton:
            self._scrubbing = True
            self.scrub_started.emit()
            sec = self._x_to_seconds(event.position().x())
            self._position_s = sec
            self.update()
            self.seek_requested.emit(sec)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._scrubbing:
            sec = self._x_to_seconds(event.position().x())
            self._position_s = sec
            self.update()
            self.seek_requested.emit(sec)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._scrubbing and event.button() == Qt.MouseButton.LeftButton:
            self._scrubbing = False
            self.scrub_ended.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


# endregion


# region MediaViewer


class MediaViewer(ThemeSubscriberMixin, QFrame):
    """
    Smooth async zoom/pan media viewer supporting static images, animated images (Pillow),
    and videos (non-blocking PyAV playback & seeking), plus sampled-frame ticks.
    """

    files_dropped = Signal(list)
    zoom_changed = Signal(int)
    tick_selected = Signal(int)

    def __init__(self, *, placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._default_placeholder = placeholder or "Drop media here or click Add..."
        self._media_kind: ViewerMediaKind = "none"
        self._media_path: Path | None = None
        self._video_rotation: int = 0
        self._video_fps: float = 24.0

        # Canvas zoom/pan state
        self._mips: tuple[QPixmap, ...] = ()
        self._img_w: int = 0
        self._img_h: int = 0
        self._scale: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._dragging: bool = False
        self._drag_start = QPointF()
        self._nearest_scaling: bool = get_gui_settings().media_viewer_scaling == MediaScalingMode.NEAREST
        self._scaling_overridden: bool = False
        settings_signals.media_viewer_scaling_changed.connect(self._on_default_scaling_pref_changed)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

        # Playback state
        self._duration_s: float = 0.0
        self._position_s: float = 0.0
        self._is_playing: bool = False
        self._loop_enabled: bool = True
        self._was_playing_before_scrub: bool = False

        # Sampled ticks state
        self._sampled_ticks_s: tuple[float, ...] = ()
        self._active_tick_idx: int | None = None

        # Animated image state
        self._anim_pixmaps: list[QPixmap] = []
        self._anim_times_s: list[float] = []
        self._anim_durations_ms: list[int] = []
        self._anim_idx: int = 0
        self._anim_timer = QTimer(self)
        self._anim_timer.setSingleShot(True)
        self._anim_timer.timeout.connect(self._on_anim_tick)

        # Async seek & background PyAV playback state
        self._seek_gen: int = 0
        self._seek_inflight: bool = False
        self._pending_seek_s: float | None = None
        self._active_seek_workers: set[_VideoSeekWorker] = set()

        self._play_gen: int = 0
        self._play_thread: _PyAvPlaybackWorker | None = None
        self._play_signals = _PyAvPlaybackSignals(self)
        self._play_signals.frame_ready.connect(self._on_bg_frame_ready)
        self._play_signals.ended.connect(self._on_bg_playback_ended)

        self._setup_ui()
        self.refresh_theme()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        stage_area = QWidget(self)
        stage_area.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        stage_layout = QVBoxLayout(stage_area)
        stage_layout.setContentsMargins(12, 12, 12, 12)

        self._placeholder_label = SemanticLabel(
            self._default_placeholder,
            role=TextRole.MUTED,
            parent=stage_area,
        )
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        stage_layout.addWidget(self._placeholder_label, stretch=1)
        root.addWidget(stage_area, stretch=1)

        # Bottom Playback Bar (hidden for static images)
        self._controls_divider = Divider(self)
        self._controls_divider.setVisible(False)
        root.addWidget(self._controls_divider)

        self._controls_bar = QFrame(self)
        self._controls_bar.setObjectName("media_controls_bar")
        self._controls_bar.setVisible(False)
        bar = QHBoxLayout(self._controls_bar)
        bar.setContentsMargins(8, 5, 8, 5)
        bar.setSpacing(4)

        self._play_btn = AppButton(
            icon=AppIcon.PLAY,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.XS,
            parent=self._controls_bar,
        )
        self._play_btn.setToolTip("Play / Pause")
        self._play_btn.clicked.connect(self.toggle_play)
        bar.addWidget(self._play_btn)

        self._prev_tick_btn = AppButton(
            icon=AppIcon.SKIP_PREV,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.XS,
            parent=self._controls_bar,
        )
        self._prev_tick_btn.setToolTip("Jump to previous sampled frame")
        self._prev_tick_btn.setEnabled(False)
        self._prev_tick_btn.clicked.connect(self.jump_prev_tick)
        bar.addWidget(self._prev_tick_btn)

        self._next_tick_btn = AppButton(
            icon=AppIcon.SKIP_NEXT,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.XS,
            parent=self._controls_bar,
        )
        self._next_tick_btn.setToolTip("Jump to next sampled frame")
        self._next_tick_btn.setEnabled(False)
        self._next_tick_btn.clicked.connect(self.jump_next_tick)
        bar.addWidget(self._next_tick_btn)

        self._timeline = _TimelineSlider(self._controls_bar)
        self._timeline.seek_requested.connect(self._on_timeline_seek)
        self._timeline.scrub_started.connect(self._on_scrub_started)
        self._timeline.scrub_ended.connect(self._on_scrub_ended)
        bar.addWidget(self._timeline, stretch=1)

        self._time_lbl = SemanticLabel(
            "0:00 / 0:00", role=TextRole.SECONDARY, parent=self._controls_bar, word_wrap=False
        )
        bar.addWidget(self._time_lbl)

        self._loop_btn = AppButton(
            icon=AppIcon.REPEAT,
            variant=ButtonVariant.PRIMARY,
            size=ButtonSize.XS,
            parent=self._controls_bar,
        )
        self._loop_btn.setToolTip("Loop playback: On")
        self._loop_btn.clicked.connect(self._toggle_loop)
        bar.addWidget(self._loop_btn)

        root.addWidget(self._controls_bar)

    def refresh_theme(self) -> None:
        t = self.tokens
        self._controls_bar.setStyleSheet(f"QFrame#media_controls_bar {{ background-color: {t.bg_surface}; }}")

    # region Public Loading & Playback API

    def show_loading(self, message: str = "Loading media...") -> None:
        self._stop_all_playback()
        self._seek_gen += 1
        self._pending_seek_s = None
        self._media_kind = "none"
        self._media_path = None
        self._sampled_ticks_s = ()
        self._active_tick_idx = None
        self._timeline.set_ticks((), None)
        self._prev_tick_btn.setEnabled(False)
        self._next_tick_btn.setEnabled(False)
        self._controls_divider.setVisible(False)
        self._controls_bar.setVisible(False)
        self.set_mips((), placeholder=message)

    def clear(self, placeholder: str = "") -> None:
        self._stop_all_playback()
        self._seek_gen += 1
        self._pending_seek_s = None
        self._media_kind = "none"
        self._media_path = None
        self._sampled_ticks_s = ()
        self._active_tick_idx = None
        self._timeline.set_ticks((), None)
        self._prev_tick_btn.setEnabled(False)
        self._next_tick_btn.setEnabled(False)
        self._controls_divider.setVisible(False)
        self._controls_bar.setVisible(False)
        self.set_mips((), placeholder=placeholder)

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

    def _swap_frame_pixmap(self, pix: QPixmap) -> None:
        """Update displayed frame without resetting zoom or pan."""
        if pix.isNull():
            return
        first_frame = not self._mips
        self._mips = (pix,)
        self._img_w = pix.width()
        self._img_h = pix.height()
        self._placeholder_label.setVisible(False)
        if first_frame:
            self._scale = 1.0
            self._pan_x = 0.0
            self._pan_y = 0.0
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._emit_zoom()
        self.update()

    def load_static_mips(self, mips: tuple[QPixmap, ...]) -> None:
        self._stop_all_playback()
        self._seek_gen += 1
        self._pending_seek_s = None
        self._media_kind = "image"
        self._media_path = None
        self._sampled_ticks_s = ()
        self._active_tick_idx = None
        self._controls_divider.setVisible(False)
        self._controls_bar.setVisible(False)
        self.set_mips(mips)

    def set_prepared_animated(
        self,
        path: Path,
        pixmaps: list[QPixmap],
        times_s: list[float],
        durations_ms: list[int],
    ) -> None:
        """Populate Viewer on GUI thread with pre-decoded animated frames."""
        self._stop_all_playback()
        self._seek_gen += 1
        self._pending_seek_s = None
        if not pixmaps:
            self.clear(placeholder="Could not decode animated image.")
            return
        self._media_kind = "animated_image"
        self._media_path = path
        self._sampled_ticks_s = ()
        self._active_tick_idx = None
        self._anim_pixmaps = pixmaps
        self._anim_times_s = times_s
        self._anim_durations_ms = durations_ms
        self._anim_idx = 0
        self._position_s = 0.0
        self._duration_s = (times_s[-1] + durations_ms[-1] / 1000.0) if times_s else 0.0
        self._timeline.set_range(self._duration_s)
        self._timeline.set_position(0.0)
        self._timeline.set_ticks((), None)
        self._prev_tick_btn.setEnabled(False)
        self._next_tick_btn.setEnabled(False)
        self._update_time_label()
        self.set_mips((pixmaps[0],))
        self._controls_divider.setVisible(True)
        self._controls_bar.setVisible(True)

    def set_prepared_video(
        self,
        path: Path,
        *,
        probe: MediaProbe,
        frame0: QPixmap | None,
    ) -> None:
        """Populate Viewer on GUI thread with probed video metadata and Frame 0."""
        self._stop_all_playback()
        self._seek_gen += 1
        self._pending_seek_s = None
        self._media_kind = "video"
        self._media_path = path
        self._video_rotation = int(getattr(probe, "rotation", 0) or 0)
        self._video_fps = float(probe.fps or 24.0)
        self._sampled_ticks_s = ()
        self._active_tick_idx = None
        self._position_s = 0.0
        self._duration_s = float(probe.duration_s or 0.0)
        self._timeline.set_range(self._duration_s)
        self._timeline.set_position(0.0)
        self._timeline.set_ticks((), None)
        self._prev_tick_btn.setEnabled(False)
        self._next_tick_btn.setEnabled(False)
        self._update_time_label()
        if frame0 is not None:
            self.set_mips((frame0,))
        else:
            self.set_mips((), placeholder="Video frame 0 unavailable.")
        self._controls_divider.setVisible(True)
        self._controls_bar.setVisible(True)

    def set_sampled_ticks(self, ticks_s: tuple[float, ...], active_index: int | None = None) -> None:
        self._sampled_ticks_s = tuple(sorted(max(0.0, t) for t in ticks_s))
        self._active_tick_idx = active_index
        self._timeline.set_ticks(self._sampled_ticks_s, active_index)
        has_ticks = bool(self._sampled_ticks_s)
        self._prev_tick_btn.setEnabled(has_ticks)
        self._next_tick_btn.setEnabled(has_ticks)

    def set_active_tick_index(self, active_index: int | None) -> None:
        self._active_tick_idx = active_index
        self._timeline.set_active_tick(active_index)

    def seek_to_tick(self, tick_index: int) -> None:
        if not (0 <= tick_index < len(self._sampled_ticks_s)):
            return
        self.pause()
        target_t = self._sampled_ticks_s[tick_index]
        self._active_tick_idx = tick_index
        self._timeline.set_active_tick(tick_index)
        self._seek_async_or_anim(target_t)

    def jump_prev_tick(self) -> None:
        if not self._sampled_ticks_s:
            return
        if self._active_tick_idx is not None and self._active_tick_idx > 0:
            target_idx = self._active_tick_idx - 1
        else:
            candidates = [i for i, t in enumerate(self._sampled_ticks_s) if t < self._position_s - 0.08]
            target_idx = candidates[-1] if candidates else 0
        self.seek_to_tick(target_idx)
        self.tick_selected.emit(target_idx)

    def jump_next_tick(self) -> None:
        if not self._sampled_ticks_s:
            return
        if self._active_tick_idx is not None and self._active_tick_idx + 1 < len(self._sampled_ticks_s):
            target_idx = self._active_tick_idx + 1
        elif self._active_tick_idx is None and self._position_s <= self._sampled_ticks_s[0] + 0.02:
            target_idx = 0
        else:
            candidates = [i for i, t in enumerate(self._sampled_ticks_s) if t > self._position_s + 0.08]
            target_idx = candidates[0] if candidates else len(self._sampled_ticks_s) - 1
        self.seek_to_tick(target_idx)
        self.tick_selected.emit(target_idx)

    # endregion

    # region Non-Blocking Playback & Coalesced Seeking

    def _on_anim_tick(self) -> None:
        if not self._is_playing or not self._anim_pixmaps:
            return
        next_idx = self._anim_idx + 1
        if next_idx >= len(self._anim_pixmaps):
            if not self._loop_enabled:
                self.pause()
                return
            next_idx = 0
        self._anim_idx = next_idx
        self._swap_frame_pixmap(self._anim_pixmaps[next_idx])
        self._position_s = self._anim_times_s[next_idx] if next_idx < len(self._anim_times_s) else 0.0
        self._timeline.set_position(self._position_s)
        self._update_time_label()
        delay = self._anim_durations_ms[next_idx] if next_idx < len(self._anim_durations_ms) else 100
        self._anim_timer.start(delay)

    def toggle_play(self) -> None:
        if self._is_playing:
            self.pause()
        else:
            self.play()

    def play(self) -> None:
        if self._media_kind == "animated_image":
            if not self._anim_pixmaps:
                return
            self._is_playing = True
            self._play_btn.set_icon(AppIcon.PAUSE)
            delay = self._anim_durations_ms[self._anim_idx] if self._anim_idx < len(self._anim_durations_ms) else 100
            self._anim_timer.start(delay)
        elif self._media_kind == "video" and self._media_path is not None:
            self._stop_bg_video_thread()
            self._play_gen += 1
            start_pos = (
                0.0 if (self._duration_s > 0 and self._position_s >= self._duration_s - 0.05) else self._position_s
            )
            self._is_playing = True
            self._play_btn.set_icon(AppIcon.PAUSE)
            worker = _PyAvPlaybackWorker(
                self._play_gen,
                self._media_path,
                start_pos,
                self._video_fps,
                self._video_rotation,
                self._loop_enabled,
                self._play_signals,
            )
            self._play_thread = worker
            worker.start()

    def pause(self) -> None:
        self._anim_timer.stop()
        self._stop_bg_video_thread()
        self._is_playing = False
        self._play_btn.set_icon(AppIcon.PLAY)

    def _stop_bg_video_thread(self) -> None:
        self._play_gen += 1
        if self._play_thread is not None:
            self._play_thread.stop_event.set()
            self._play_thread = None

    def _on_bg_frame_ready(self, play_gen: int, qimg: QImage, pos_s: float) -> None:
        if play_gen != self._play_gen or not self._is_playing:
            return
        self._swap_frame_pixmap(QPixmap.fromImage(qimg))
        self._position_s = pos_s
        self._timeline.set_position(pos_s)
        self._update_time_label()

    def _on_bg_playback_ended(self, play_gen: int) -> None:
        if play_gen != self._play_gen:
            return
        self._is_playing = False
        self._play_btn.set_icon(AppIcon.PLAY)
        self._play_thread = None

    def _seek_async_or_anim(self, target_s: float) -> None:
        self._position_s = max(0.0, min(target_s, self._duration_s)) if self._duration_s > 0 else max(0.0, target_s)
        self._timeline.set_position(self._position_s)
        self._update_time_label()

        if self._media_kind == "animated_image" and self._anim_times_s:
            best_idx = 0
            for i, t in enumerate(self._anim_times_s):
                if t <= self._position_s + 1e-4:
                    best_idx = i
                else:
                    break
            self._anim_idx = best_idx
            self._swap_frame_pixmap(self._anim_pixmaps[best_idx])
        elif self._media_kind == "video" and self._media_path is not None:
            self._queue_video_seek(self._position_s)

    def _queue_video_seek(self, target_s: float) -> None:
        self._pending_seek_s = target_s
        if not self._seek_inflight:
            self._dispatch_next_video_seek()

    def _dispatch_next_video_seek(self) -> None:
        if self._pending_seek_s is None or self._media_path is None or self._media_kind != "video":
            self._seek_inflight = False
            return
        target_s = self._pending_seek_s
        self._pending_seek_s = None
        self._seek_inflight = True
        self._seek_gen += 1
        worker = _VideoSeekWorker(self._seek_gen, self._media_path, target_s, self._video_rotation)
        self._active_seek_workers.add(worker)
        worker.signals.done.connect(self._on_video_seek_done)
        worker.signals.finished.connect(self._active_seek_workers.discard)
        QThreadPool.globalInstance().start(worker)

    def _on_video_seek_done(self, seek_gen: int, qimg: QImage | None) -> None:
        self._seek_inflight = False
        if seek_gen == self._seek_gen and qimg is not None and not qimg.isNull():
            self._swap_frame_pixmap(QPixmap.fromImage(qimg))
        if self._pending_seek_s is not None:
            self._dispatch_next_video_seek()

    def _on_timeline_seek(self, target_s: float) -> None:
        self._active_tick_idx = None
        self._timeline.set_active_tick(None)
        self._seek_async_or_anim(target_s)

    def _on_scrub_started(self) -> None:
        self._was_playing_before_scrub = self._is_playing
        if self._is_playing:
            self.pause()

    def _on_scrub_ended(self) -> None:
        if self._was_playing_before_scrub:
            self.play()

    def _toggle_loop(self) -> None:
        self._loop_enabled = not self._loop_enabled
        self._loop_btn.set_variant(ButtonVariant.PRIMARY if self._loop_enabled else ButtonVariant.GHOST)
        self._loop_btn.setToolTip("Loop playback: On" if self._loop_enabled else "Loop playback: Off")
        if self._play_thread is not None:
            self._play_thread.loop = self._loop_enabled

    def _update_time_label(self) -> None:
        self._time_lbl.setText(f"{_format_time(self._position_s)} / {_format_time(self._duration_s)}")

    def _stop_all_playback(self) -> None:
        self._anim_timer.stop()
        self._anim_pixmaps.clear()
        self._anim_times_s.clear()
        self._anim_durations_ms.clear()
        self._anim_idx = 0
        self._stop_bg_video_thread()
        self._is_playing = False
        self._play_btn.set_icon(AppIcon.PLAY)

    def shutdown(self) -> None:
        self._seek_gen += 1
        self._pending_seek_s = None
        self._stop_all_playback()

    # endregion

    # region Zoom, Pan & Drag-Drop

    def _emit_zoom(self) -> None:
        self.zoom_changed.emit(self.zoom_percent())

    def _base_box(self) -> tuple[float, float, float]:
        if not self._mips or self._img_w <= 0 or self._img_h <= 0:
            return 0.0, 0.0, 1.0
        ctrl_h = (self._controls_bar.height() + 2) if self._controls_bar.isVisible() else 0
        sw = max(1.0, float(self.width() - 8))
        sh = max(1.0, float(self.height() - ctrl_h - 8))
        fit = min(sw / self._img_w, sh / self._img_h, 1.0)
        return self._img_w * fit, self._img_h * fit, fit

    def _on_default_scaling_pref_changed(self, mode: str) -> None:
        if not self._scaling_overridden:
            self._nearest_scaling = mode == MediaScalingMode.NEAREST.value
            self.update()

    def _on_context_menu(self, pos: Any) -> None:
        menu = QMenu(self)
        nearest_act = menu.addAction("Nearest-Neighbor Scaling (Exact Pixels)")
        nearest_act.setCheckable(True)
        nearest_act.setChecked(self._nearest_scaling)
        menu.addSeparator()
        fit_act = menu.addAction("Fit to Window")
        actual_act = menu.addAction("Actual Size (100%)")
        fit_act.setEnabled(bool(self._mips))
        actual_act.setEnabled(bool(self._mips))
        chosen = menu.exec_(self.mapToGlobal(pos))
        if chosen == nearest_act:
            self._nearest_scaling = nearest_act.isChecked()
            self._scaling_overridden = True
            self.update()
        elif chosen == fit_act:
            self.reset_fit()
        elif chosen == actual_act:
            self.set_actual_size()

    def _max_scale_limit(self, fit: float) -> float:
        return max(32.0, 32.0 / max(fit, 1e-4))

    def _select_mip(self, draw_w: float, draw_h: float) -> QPixmap:
        if self._nearest_scaling:
            return self._mips[0]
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
        self._scale = min(self._max_scale_limit(fit), max(1.0, 1.0 / fit)) if fit < 0.99 else 2.0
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

        ctrl_h = (self._controls_bar.height() + 2) if self._controls_bar.isVisible() else 0
        stage_h = max(1.0, float(self.height() - ctrl_h))
        draw_w = base_w * self._scale
        draw_h = base_h * self._scale
        cx = (self.width() / 2.0) + self._pan_x
        cy = (stage_h / 2.0) + self._pan_y
        target = QRectF(cx - (draw_w / 2.0), cy - (draw_h / 2.0), draw_w, draw_h)
        pix = self._select_mip(draw_w, draw_h)

        painter = QPainter(self)
        painter.setClipRect(QRectF(2.0, 2.0, max(1.0, self.width() - 4.0), max(1.0, stage_h - 4.0)))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not self._nearest_scaling)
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

        ctrl_h = (self._controls_bar.height() + 2) if self._controls_bar.isVisible() else 0
        stage_h = max(1.0, float(self.height() - ctrl_h))
        cursor_x = event.position().x() - (self.width() / 2.0)
        cursor_y = event.position().y() - (stage_h / 2.0)

        _, _, fit = self._base_box()
        old_scale = self._scale
        factor = 1.16 ** (delta / 120.0)
        next_scale = min(self._max_scale_limit(fit), max(0.1, old_scale * factor))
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

    # endregion
