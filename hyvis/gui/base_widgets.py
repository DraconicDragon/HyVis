"""
base_widgets.py — Primitive, reusable Qt widget extensions for HyVis.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Literal

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDesktopServices, QEnterEvent, QIcon, QMouseEvent, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QStyle,
    QTableWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from hyvis.gui.settings import get_gui_settings, settings_signals
from hyvis.gui.theme import (
    AppIcon,
    AutoRepolishMixin,
    ButtonSize,
    ButtonVariant,
    TextRole,
    ThemeProperty,
    ThemeSubscriberMixin,
    button_icon_colors,
    make_icon,
)

# region Divider


class Divider(QFrame):
    """A reusable QFrame divider with configurable shape, shadow, and optional fixed thickness."""

    def __init__(
        self,
        parent: QWidget | None = None,
        shape: QFrame.Shape = QFrame.Shape.HLine,
        *,
        shadow: QFrame.Shadow | None = None,
        thickness: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFrameShape(shape)

        if shadow is not None:
            self.setFrameShadow(shadow)
        if thickness is not None:
            if shape == QFrame.Shape.VLine:
                self.setFixedWidth(thickness)
            elif shape == QFrame.Shape.HLine:
                self.setFixedHeight(thickness)


# endregion


# region SemanticLabel

_INLINE_CODE_SPLIT_RE = re.compile(r"(`[^`\n]+`)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:https?://[^\s)]+)|(?:setting:[a-zA-Z0-9_.]+))\)")
_MD_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")


def _inline_markdown_to_html(
    text: str,
    *,
    code_bg: str,
    code_fg: str,
    link_fg: str,
    setting_link_fg: str | None = None,
) -> str:
    """Convert lightweight inline Markdown (`code`, **bold**, *italic*, [links](url|setting:...)) to Qt RichText HTML."""
    internal_fg = setting_link_fg or link_fg

    def _render_link(match: re.Match[str]) -> str:
        label, href = match.group(1), match.group(2)
        if href.startswith("setting:"):
            return (
                f'<a href="{href}" style="color: {internal_fg}; font-weight: 500; '
                f'text-decoration: underline;">{label}</a>'
            )
        return f'<a href="{href}" style="color: {link_fg};">{label}</a>'

    parts: list[str] = []
    for segment in _INLINE_CODE_SPLIT_RE.split(text):
        if not segment:
            continue
        if segment.startswith("`") and segment.endswith("`") and len(segment) >= 2:
            escaped_code = html.escape(segment[1:-1])
            parts.append(
                f'<span style="background-color: {code_bg};">'
                f'<span style="font-size: 3px;">&nbsp;</span>'
                f'<code style="color: {code_fg}; font-family: monospace;">{escaped_code}</code>'
                f'<span style="font-size: 3px;">&nbsp;</span>'
                f"</span>"
            )
            continue

        escaped = html.escape(segment)
        escaped = _MD_LINK_RE.sub(_render_link, escaped)
        escaped = _MD_BOLD_RE.sub(r"<b>\1</b>", escaped)
        escaped = _MD_ITALIC_RE.sub(r"<i>\1</i>", escaped)
        escaped = escaped.replace("\n", "<br>")
        parts.append(escaped)

    return "".join(parts)


class SemanticLabel(AutoRepolishMixin, ThemeSubscriberMixin, QLabel):
    """A label with an optional semantic text role, default word wrapping, and optional inline Markdown."""

    def __init__(
        self,
        text: str = "",
        role: TextRole | None = TextRole.MUTED,
        parent: QWidget | None = None,
        *,
        word_wrap: bool = True,
        markdown: bool = False,
    ) -> None:
        super().__init__("", parent)
        self._markdown = markdown
        self._raw_text = text
        self._role = role

        self.setWordWrap(word_wrap)
        if role is not None:
            self.setProperty(ThemeProperty.TEXT_ROLE, role)

        if markdown:
            self.setTextFormat(Qt.TextFormat.RichText)
            self.setOpenExternalLinks(False)
            self.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
            self.linkActivated.connect(self._on_link_activated)

        if text:
            self.setText(text)

    def setText(self, text: str) -> None:
        self._raw_text = text
        if self._markdown:
            self._render_markdown()
        else:
            super().setText(text)

    def refresh_theme(self) -> None:
        """Re-render inline code pill colors when the active theme or accent changes."""
        if self._markdown:
            self._render_markdown()

    def _render_markdown(self) -> None:
        t = self.tokens
        role_colors = {
            TextRole.SECONDARY: t.text_secondary,
            TextRole.MUTED: t.text_muted,
            TextRole.ACCENT: t.accent,
            TextRole.SUCCESS: t.status_success,
            TextRole.WARNING: t.status_warning,
            TextRole.DANGER: t.status_danger,
            TextRole.INFO: t.status_info,
        }
        rendered = _inline_markdown_to_html(
            self._raw_text,
            code_bg=t.bg_control_hover,
            code_fg=t.text_primary,
            link_fg=t.status_info,
            setting_link_fg=role_colors.get(self._role, t.text_primary),
        )
        super().setText(rendered)

    def _on_link_activated(self, href: str) -> None:
        if href.startswith("setting:"):
            target = href.removeprefix("setting:").strip()
            navigator = getattr(self.window(), "navigate_to_setting", None)
            if callable(navigator):
                navigator(target)
            return
        QDesktopServices.openUrl(QUrl(href))


# endregion


# region AppButton


class AppButton(AutoRepolishMixin, ThemeSubscriberMixin, QPushButton):
    """
    Themed push button wired to ButtonVariant and ButtonSize QSS properties.
    Accepts optional text and/or an icon (AppIcon/qtawesome name, QIcon, or QStyle.StandardPixmap).
    """

    def __init__(
        self,
        text: str = "",
        *,
        icon: QIcon | QStyle.StandardPixmap | AppIcon | str | None = None,
        icon_scale: float = 1.12,
        variant: ButtonVariant = ButtonVariant.DEFAULT,
        size: ButtonSize = ButtonSize.SM,  # SM default since that matches the rather compact default Fusion style one
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._variant = variant
        self._size = size
        self._icon_source: QIcon | QStyle.StandardPixmap | AppIcon | str | None = None
        self._icon_scale = icon_scale
        self._custom_icon_size = False
        self._raw_text = text

        self._icon_normal: QIcon | None = None
        self._icon_hover: QIcon | None = None
        self._icon_pressed: QIcon | None = None

        self.setProperty(ThemeProperty.BTN_VARIANT, variant)
        self.setProperty(ThemeProperty.BTN_SIZE, size)

        self.pressed.connect(self._apply_state_icon)
        self.released.connect(self._apply_state_icon)

        if icon is not None:
            self.set_icon(icon, scale_factor=icon_scale)
        else:
            self._sync_icon_only()

        self._sync_display_text()

    def refresh_theme(self) -> None:
        """Re-tint string/AppIcon icons whenever the active theme or accent changes."""
        self._refresh_themed_icon()

    def set_variant(self, variant: ButtonVariant) -> None:
        if self._variant != variant:
            self._variant = variant
            self.setProperty(ThemeProperty.BTN_VARIANT, variant)
            self._refresh_themed_icon()

    def set_size(self, size: ButtonSize) -> None:
        if self._size != size:
            self._size = size
            self.setProperty(ThemeProperty.BTN_SIZE, size)

    def set_icon(
        self,
        icon: QIcon | QStyle.StandardPixmap | AppIcon | str | None,
        *,
        scale_factor: float | None = None,
    ) -> None:
        self._icon_source = icon
        if scale_factor is not None:
            self._icon_scale = scale_factor
        self._refresh_themed_icon()

    def _refresh_themed_icon(self) -> None:
        src = self._icon_source
        self._icon_normal = None
        self._icon_hover = None
        self._icon_pressed = None

        if src is None:
            super().setIcon(QIcon())
        elif isinstance(src, str):
            c_norm, c_hover, c_press, c_dis = button_icon_colors(self._variant, self.tokens)
            # Keep color_active == normal so Qt focus never leaks hover colors onto resting icons
            self._icon_normal = make_icon(
                src, color=c_norm, color_active=c_norm, color_disabled=c_dis, scale_factor=self._icon_scale
            )
            self._icon_hover = (
                self._icon_normal
                if c_hover == c_norm
                else make_icon(
                    src, color=c_hover, color_active=c_hover, color_disabled=c_dis, scale_factor=self._icon_scale
                )
            )
            self._icon_pressed = (
                self._icon_normal
                if c_press == c_norm
                else (
                    self._icon_hover
                    if c_press == c_hover
                    else make_icon(
                        src, color=c_press, color_active=c_press, color_disabled=c_dis, scale_factor=self._icon_scale
                    )
                )
            )
            self._apply_state_icon()
        elif isinstance(src, QIcon):
            super().setIcon(src)
        elif isinstance(src, QStyle.StandardPixmap):
            style = self.style()
            super().setIcon(style.standardIcon(src) if style else QIcon())
        self._sync_icon_only()

    def _apply_state_icon(self) -> None:
        if self._icon_normal is None:
            return
        if self.isDown() and self._icon_pressed is not None:
            super().setIcon(self._icon_pressed)
        elif self.underMouse() and self._icon_hover is not None:
            super().setIcon(self._icon_hover)
        else:
            super().setIcon(self._icon_normal)

    def enterEvent(self, event: QEnterEvent) -> None:
        super().enterEvent(event)
        self._apply_state_icon()

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
        self._apply_state_icon()

    def setIcon(self, icon: QIcon | QPixmap) -> None:
        self._icon_source = None
        self._icon_normal = None
        self._icon_hover = None
        self._icon_pressed = None
        super().setIcon(icon)
        self._sync_icon_only()

    def setText(self, text: str) -> None:
        self._raw_text = text

        # prepend space because Qt hardcoded spacing is too small
        self._sync_display_text()
        self._sync_icon_only()

    def _sync_display_text(self) -> None:
        has_icon = self._icon_source is not None or not self.icon().isNull()
        display = f" {self._raw_text}" if (self._raw_text and has_icon) else self._raw_text
        if super().text() != display:
            super().setText(display)

    def _sync_icon_only(self) -> None:
        target = "true" if (not self.text() and not self.icon().isNull()) else "false"
        if self.property("iconOnly") != target:
            self.setProperty("iconOnly", target)
            style = self.style()
            if style:
                style.unpolish(self)
                style.polish(self)
                self.update()


class CopyButton(AppButton):
    """AppButton that copies provider text and briefly shows a success icon."""

    def __init__(
        self,
        text: str,
        text_provider: Callable[[], str | None],
        *,
        icon: QIcon | QStyle.StandardPixmap | AppIcon | str = AppIcon.COPY,
        icon_scale: float = 1.12,
        variant: ButtonVariant = ButtonVariant.DEFAULT,
        size: ButtonSize = ButtonSize.MD,
        tooltip: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            text,
            icon=icon,
            icon_scale=icon_scale,
            variant=variant,
            size=size,
            parent=parent,
        )
        self._text_provider = text_provider
        self._copy_icon = icon
        self._copy_icon_scale = icon_scale
        self._default_tooltip = tooltip or ""
        self.setToolTip(self._default_tooltip)

        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._reset_copy_feedback)
        self.clicked.connect(self._copy_to_clipboard)

    def _copy_to_clipboard(self) -> None:
        text = self._text_provider()
        if text is None:
            return

        QApplication.clipboard().setText(text)
        self.set_icon(AppIcon.CHECK)
        self.setToolTip("Copied to clipboard")
        self._feedback_timer.start(2000)

    def _reset_copy_feedback(self) -> None:
        self.set_icon(self._copy_icon, scale_factor=self._copy_icon_scale)
        self.setToolTip(self._default_tooltip)


# endregion

# region FloatSpinBox


class FloatSpinBox(QDoubleSpinBox):
    """
    A specialized QDoubleSpinBox wired to global GUI preferences for precision and stepping.
    Automatically subscribes to settings_signals for instant live updates.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        extra_decimals: int = 0,
        step_scale: float = 1.0,
    ) -> None:
        super().__init__(parent)
        self._extra_decimals = extra_decimals
        self._step_scale = step_scale
        self._bound_ge: float | None = None
        self._bound_gt: float | None = None
        self._bound_le: float | None = None
        self._bound_lt: float | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # Initialize from current persistent preferences
        settings = get_gui_settings()
        self._apply_format(settings.spinbox_decimals, settings.spinbox_step)

        # Subscribe to live preference broadcasts
        settings_signals.spinbox_format_changed.connect(self._apply_format)

    def set_schema_bounds(
        self,
        *,
        ge: float | None = None,
        gt: float | None = None,
        le: float | None = None,
        lt: float | None = None,
    ) -> None:
        """Bind numeric Pydantic bounds (including strict gt/lt) to this spinbox."""
        self._bound_ge = ge
        self._bound_gt = gt
        self._bound_le = le
        self._bound_lt = lt
        self._apply_bounds(self.decimals())

    def _apply_bounds(self, eff_decimals: int) -> None:
        eps = 10.0 ** (-eff_decimals)
        min_candidates: list[float] = []
        if self._bound_ge is not None:
            min_candidates.append(float(self._bound_ge))
        if self._bound_gt is not None:
            min_candidates.append(float(self._bound_gt) + eps)
        if min_candidates:
            self.setMinimum(max(min_candidates))

        max_candidates: list[float] = []
        if self._bound_le is not None:
            max_candidates.append(float(self._bound_le))
        if self._bound_lt is not None:
            max_candidates.append(float(self._bound_lt) - eps)
        if max_candidates:
            self.setMaximum(min(max_candidates))

    def _apply_format(self, decimals: int, step: float) -> None:
        eff_decimals = decimals + self._extra_decimals
        self.setDecimals(eff_decimals)
        self._apply_bounds(eff_decimals)
        eff_step = round(step * self._step_scale, eff_decimals)
        self.setSingleStep(max(10 ** (-eff_decimals), eff_step))


# endregion


# region AutoResizingTableWidget


# todo behaviour of height size stuff is weird
class AutoResizingTableWidget(QTableWidget):
    """
    QTableWidget with clean header styling that automatically recalculates
    its height as rows are inserted, removed, or populated.
    """

    def __init__(
        self,
        rows: int = 0,
        columns: int = 0,
        min_height: int = 86,
        max_height: int = 210,
        row_height: int = 27,
        header_height: int = 30,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(rows, columns, parent)
        self._min_height = min_height
        self._max_height = max_height
        self._row_height = row_height
        self._header_height = header_height

        self.verticalHeader().setDefaultSectionSize(self._row_height)
        self.adjust_table_height()

    def adjust_table_height(self) -> None:
        rows = self.rowCount()
        needed = self._header_height + max(rows, 1) * self._row_height
        target = max(self._min_height, min(needed, self._max_height))
        self.setFixedHeight(target)

    def setRowCount(self, rows: int) -> None:
        super().setRowCount(rows)
        self.adjust_table_height()

    def insertRow(self, row: int) -> None:
        super().insertRow(row)
        self.adjust_table_height()

    def removeRow(self, row: int) -> None:
        super().removeRow(row)
        self.adjust_table_height()


# endregion


# region SuggestionComboBox


class SuggestionComboBox(QComboBox):
    """QComboBox that notifies listeners right before showing its dropdown popup and enforces StrongFocus."""

    about_to_show_popup = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Never allow mouse wheel to steal focus
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def showPopup(self) -> None:
        self.about_to_show_popup.emit()
        super().showPopup()


# endregion


# region AutoResizingTextEdit


class AutoResizingTextEdit(QTextEdit):
    """
    QTextEdit with automatic word-wrapping that dynamically resizes
    its height to fit all content without showing vertical scrollbars.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptRichText(False)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().documentLayout().documentSizeChanged.connect(self._adjust_height)
        self.textChanged.connect(self._adjust_height)

    def _adjust_height(self) -> None:
        vp = self.viewport()
        if vp and vp.width() > 0:
            self.document().setTextWidth(vp.width())
        doc_h = int(self.document().documentLayout().documentSize().height())
        m = self.contentsMargins()
        total_h = doc_h + m.top() + m.bottom()
        self.setFixedHeight(max(total_h, 36))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._adjust_height()


# endregion


# region SmoothScroll Driver


class SmoothScrollDriver(QObject):
    """
    Single source of truth for smooth scroll momentum physics and animations.
    Controls a target QScrollBar using cubic easing and accumulated wheel deltas.
    """

    DURATION_MS: int = 260
    STEP_MULTIPLIER: float = 5.25

    def __init__(self, scrollbar: QScrollBar, parent: QObject | None = None) -> None:
        super().__init__(parent or scrollbar)
        self._scrollbar = scrollbar
        self._target_value: float = 0.0

        self._anim = QPropertyAnimation(self._scrollbar, b"value", self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setDuration(self.DURATION_MS)

    def is_running(self) -> bool:
        """Return True if a scroll animation is actively in progress."""
        return self._anim.state() == QPropertyAnimation.State.Running

    def scroll_by_delta(self, delta: int) -> bool:
        """
        Process a vertical wheel delta and animate the scrollbar.
        Returns False immediately on horizontal scroll (delta == 0) or boundary limits.
        """
        # Strictly ignore horizontal-only wheel / touchpad events
        if delta == 0:
            return False

        vbar = self._scrollbar
        if vbar.maximum() <= vbar.minimum():
            return False

        current = vbar.value()
        # If already animating, accumulate distance from active target for continuous momentum
        if self.is_running():
            pass
        else:
            self._target_value = float(current)

        single = vbar.singleStep()
        base_step = single if 10 <= single <= 40 else 20
        step = base_step * self.STEP_MULTIPLIER * (delta / 120.0)

        self._target_value = max(
            float(vbar.minimum()),
            min(self._target_value - step, float(vbar.maximum())),
        )

        self._anim.stop()
        self._anim.setStartValue(current)
        self._anim.setEndValue(round(self._target_value))
        self._anim.start()
        return True

    def scroll_to_value(self, target: int) -> bool:
        """Smoothly animate the scrollbar to an absolute value."""
        vbar = self._scrollbar
        if vbar.maximum() <= vbar.minimum():
            return False
        clamped = max(vbar.minimum(), min(int(target), vbar.maximum()))
        current = vbar.value()
        if clamped == current:
            return False
        self._target_value = float(clamped)
        self._anim.stop()
        self._anim.setStartValue(current)
        self._anim.setEndValue(clamped)
        self._anim.start()
        return True


# endregion


# region SmoothScrollArea


class SmoothScrollArea(QScrollArea):
    """
    Momentum-based smooth scrolling area for widget layouts (pages & dialogs).
    Uses SmoothScrollDriver for animations while enforcing proactive Safe-Scroll
    and optional dynamic right margins.

    Margin configuration:
      - scroll_margin: Right margin applied when scrollbar is active (or (visible, hidden) tuple).
      - base_margin: Right margin applied when scrollbar is inactive/hidden (defaults to 0).
      - scrollbar_style: "rounded" keeps the spaced, rounded style; "flush" uses square ends.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        scroll_margin: int | tuple[int, int] | None = None,
        base_margin: int = 0,
        scrollbar_style: Literal["rounded", "flush"] = "rounded",
    ) -> None:
        super().__init__(parent)
        if scrollbar_style not in ("rounded", "flush"):
            raise ValueError("scrollbar_style must be 'rounded' or 'flush'")
        for scrollbar in (self.verticalScrollBar(), self.horizontalScrollBar()):
            scrollbar.setProperty("smoothScrollStyle", scrollbar_style)
            scrollbar.style().unpolish(scrollbar)
            scrollbar.style().polish(scrollbar)

        if isinstance(scroll_margin, tuple):
            self._scroll_margin: int | None = scroll_margin[0]
            self._base_margin: int = scroll_margin[1]
        else:
            self._scroll_margin = scroll_margin
            self._base_margin = base_margin

        self._driver = SmoothScrollDriver(self.verticalScrollBar(), parent=self)

        self.verticalScrollBar().installEventFilter(self)
        if self._scroll_margin is not None:
            self.verticalScrollBar().rangeChanged.connect(self._on_scrollbar_range_changed)

        app = QApplication.instance()
        if app:
            app.installEventFilter(self)

    def setWidget(self, widget: QWidget) -> None:
        super().setWidget(widget)
        self._neutralize_child_wheel_focus(widget)
        self._update_dynamic_margin()

    def smooth_scroll_to_widget(self, widget: QWidget, margin: int = 36) -> bool:
        """Smoothly scroll so `widget` is comfortably visible inside the viewport."""
        container = self.widget()
        vp = self.viewport()
        if container is None or vp is None or not container.isAncestorOf(widget):
            return False
        vbar = self.verticalScrollBar()
        top_y = widget.mapTo(container, QPoint(0, 0)).y()
        bottom_y = top_y + widget.height()
        cur_y = vbar.value()
        vp_h = vp.height()
        if top_y >= cur_y + margin and bottom_y <= cur_y + vp_h - margin:
            return False
        return self._driver.scroll_to_value(top_y - margin)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        w = self.widget()
        if w:
            self._neutralize_child_wheel_focus(w)
            self._update_dynamic_margin()

    def _on_scrollbar_range_changed(self, min_val: int, max_val: int) -> None:
        del min_val, max_val
        self._update_dynamic_margin()

    def _update_dynamic_margin(self) -> None:
        if self._scroll_margin is None:
            return
        w = self.widget()
        if not w:
            return
        layout = w.layout()
        if layout is None:
            return

        vbar = self.verticalScrollBar()
        has_scrollbar = vbar.maximum() > vbar.minimum()
        target_right = self._scroll_margin if has_scrollbar else self._base_margin

        m = layout.contentsMargins()
        if m.right() != target_right:
            layout.setContentsMargins(m.left(), m.top(), target_right, m.bottom())

    def _neutralize_child_wheel_focus(self, container: QWidget) -> None:
        for spin in container.findChildren(QAbstractSpinBox):
            if spin.focusPolicy() == Qt.FocusPolicy.WheelFocus:
                spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        for combo in container.findChildren(QComboBox):
            if combo.focusPolicy() == Qt.FocusPolicy.WheelFocus:
                combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        # Re-entrancy guard against nested event dispatching
        if getattr(self, "_in_filter", False):
            return False

        if event.type() == QEvent.Type.Wheel and isinstance(event, QWheelEvent):
            # Ignore horizontal-only wheel/touchpad events
            if event.angleDelta().y() == 0:
                return False

            self._in_filter = True
            try:
                if obj == self.verticalScrollBar():
                    self.wheelEvent(event)
                    return True

                if isinstance(obj, QWidget) and self.isAncestorOf(obj):
                    target_input: QWidget | None = None
                    curr: QObject | None = obj
                    while curr is not None and isinstance(curr, QWidget) and self.isAncestorOf(curr):
                        if isinstance(curr, (QAbstractSpinBox, QComboBox)):
                            target_input = curr
                            break
                        curr = curr.parent()

                    if target_input is not None:
                        if target_input.focusPolicy() == Qt.FocusPolicy.WheelFocus:
                            target_input.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

                        if isinstance(target_input, QComboBox) and not target_input.isEditable():
                            self.wheelEvent(event)
                            return True

                        active_focus = QApplication.focusWidget()
                        is_focused = active_focus is not None and (
                            active_focus == target_input or target_input.isAncestorOf(active_focus)
                        )

                        if not is_focused:
                            self.wheelEvent(event)
                            return True
                        else:
                            return False

                    # Only intercept in-flight animations; otherwise let Qt dispatch naturally
                    if self._driver.is_running():
                        self.wheelEvent(event)
                        return True
            finally:
                self._in_filter = False

        # Only pass to QScrollArea if the event belongs to its internal viewport
        if obj == self.viewport():
            return super().eventFilter(obj, event)

        # For all other widgets and non-wheel events, return False to let Qt dispatch normally
        return False

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if self._driver.scroll_by_delta(delta):
            event.accept()
        else:
            super().wheelEvent(event)


# endregion


# region SmoothItemScrollFilter & Helper


class SmoothItemScrollFilter(QObject):
    """
    Event filter that enables pixel-based momentum smooth scrolling
    on any QAbstractItemView (QListWidget, QTableWidget, QTreeWidget, etc.).
    Delegates all animation physics to SmoothScrollDriver.
    """

    def __init__(self, view: QAbstractItemView) -> None:
        super().__init__(view)
        self._view = view
        self._view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._driver = SmoothScrollDriver(self._view.verticalScrollBar(), parent=self)

        self._view.viewport().installEventFilter(self)
        self._view.verticalScrollBar().installEventFilter(self)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(event, QWheelEvent):
            delta = event.angleDelta().y()
            if self._driver.scroll_by_delta(delta):
                event.accept()
                return True
        return super().eventFilter(obj, event)


def install_smooth_scroll(view: QAbstractItemView) -> SmoothItemScrollFilter:
    """Attach smooth pixel-level momentum scrolling to any list, table, or tree view."""
    filt = SmoothItemScrollFilter(view)
    view._smooth_scroll_filter = filt  # ty:ignore[unresolved-attribute]
    return filt


# endregion



# region OverlayDrawer


class _OverlayDrawerFrame(QFrame):
    """Opaque overlay panel that consumes mouse clicks so they never leak underneath."""

    def mousePressEvent(self, event: QMouseEvent) -> None:
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        event.accept()


class OverlayDrawer(ThemeSubscriberMixin, QWidget):
    """
    Animated top-down flyout drawer with drop shadow, parent resize tracking,
    and click-outside dismissal.
    """

    expandedChanged = Signal(bool)

    def __init__(
        self,
        host: QWidget,
        *,
        title: str = "",
        expanded: bool = False,
        min_width: int = 540,
        max_width: int = 680,
        width_ratio: float = 0.60,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent or host)
        self._host = host
        self._min_width = min_width
        self._max_width = max_width
        self._width_ratio = width_ratio
        self._expanded = expanded
        self._protected_widgets: list[QWidget] = []

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 20, 24)
        outer.setSpacing(0)

        self._frame = _OverlayDrawerFrame(self)
        self._frame.setObjectName("overlay_drawer_frame")
        self._frame.setFrameShape(QFrame.Shape.StyledPanel)
        self._frame.setAutoFillBackground(True)

        self._shadow = QGraphicsDropShadowEffect(self._frame)
        self._shadow.setBlurRadius(24)
        self._shadow.setOffset(0, 4)
        self._frame.setGraphicsEffect(self._shadow)
        outer.addWidget(self._frame)

        frame_layout = QVBoxLayout(self._frame)
        frame_layout.setContentsMargins(14, 12, 14, 12)
        frame_layout.setSpacing(10)

        if title:
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(8)
            header.addWidget(QLabel(f"<b>{title}</b>", self._frame))
            header.addStretch(1)

            self.close_btn = AppButton(
                icon=AppIcon.CLOSE,
                variant=ButtonVariant.GHOST,
                size=ButtonSize.XS,
                parent=self._frame,
            )
            self.close_btn.setToolTip("Collapse drawer (or click outside)")
            self.close_btn.clicked.connect(lambda: self.setExpanded(False))
            header.addWidget(self.close_btn)
            frame_layout.addLayout(header)
            frame_layout.addWidget(Divider(self._frame))

        self._content_host = QWidget(self._frame)
        self._content_host_layout = QVBoxLayout(self._content_host)
        self._content_host_layout.setContentsMargins(0, 0, 0, 0)
        self._content_host_layout.setSpacing(0)
        frame_layout.addWidget(self._content_host)

        self._slide_anim = QPropertyAnimation(self, b"geometry", self)
        self._slide_anim.setDuration(120)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim = QPropertyAnimation(self)
        self._fade_anim.setDuration(120)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim_group = QParallelAnimationGroup(self)
        self._anim_group.addAnimation(self._slide_anim)
        self._anim_group.addAnimation(self._fade_anim)
        self._anim_group.finished.connect(self._on_anim_finished)
        self._opacity_effect: QGraphicsOpacityEffect | None = None

        self._host.installEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self.refresh_theme()
        self.raise_()
        QTimer.singleShot(0, self.reposition)

    def setContentLayout(self, layout: QLayout) -> None:
        """Set the inner content layout displayed inside the drawer."""
        while (item := self._content_host_layout.takeAt(0)) is not None:
            w = item.widget()
            if w is not None:
                w.setParent(None)
        self._content_host_layout.addLayout(layout)

    def frame(self) -> QFrame:
        """Return the inner styled drawer frame for parenting child widgets."""
        return self._frame

    def set_protected_widgets(self, widgets: list[QWidget]) -> None:
        """Widgets whose clicks should not auto-dismiss the open drawer."""
        self._protected_widgets = list(widgets)

    def isExpanded(self) -> bool:
        return self._expanded

    def toggle(self) -> None:
        self.setExpanded(not self._expanded)

    def _target_rect(self, expanded: bool) -> QRect:
        bw = max(1, self._host.width())
        bh = max(1, self._host.height())
        pad_l, pad_t, pad_r, pad_b = 12, 10, 20, 24
        card_w = min(self._max_width, max(self._min_width, int(bw * self._width_ratio)), max(320, bw - pad_l - pad_r))
        card_h = min(max(120, self._frame.sizeHint().height()), max(120, bh - pad_t - pad_b))
        total_w = card_w + pad_l + pad_r
        total_h = min(bh, card_h + pad_t + pad_b)
        y = 0 if expanded else -total_h
        return QRect(0, y, total_w, total_h)

    def reposition(self) -> None:
        if self._anim_group.state() == QParallelAnimationGroup.State.Running:
            return
        self.setGeometry(self._target_rect(self._expanded))
        self.setVisible(self._expanded)
        if self._expanded:
            self.raise_()

    def setExpanded(self, expanded: bool, *, animate: bool = True) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self.expandedChanged.emit(expanded)

        self._anim_group.stop()
        open_rect = self._target_rect(True)

        if not animate or not self._host.isVisible():
            if self._opacity_effect is not None:
                self._opacity_effect.setEnabled(False)
            self._shadow.setEnabled(True)
            self.setGeometry(open_rect if expanded else self._target_rect(False))
            self.setVisible(expanded)
            if expanded:
                self.raise_()
            return

        subtle_closed = QRect(open_rect.x(), open_rect.y() - 8, open_rect.width(), open_rect.height())
        self._shadow.setEnabled(False)
        eff = self._opacity_effect
        if eff is None:
            eff = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(eff)
            self._opacity_effect = eff

        eff.setEnabled(True)
        self._fade_anim.setTargetObject(eff)
        self._fade_anim.setPropertyName(b"opacity")

        if expanded:
            eff.setOpacity(0.0)
            self.setGeometry(subtle_closed)
            self.setVisible(True)
            self.raise_()
            self._slide_anim.setStartValue(subtle_closed)
            self._slide_anim.setEndValue(open_rect)
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
        else:
            eff.setOpacity(1.0)
            self._slide_anim.setStartValue(self.geometry())
            self._slide_anim.setEndValue(subtle_closed)
            self._fade_anim.setStartValue(1.0)
            self._fade_anim.setEndValue(0.0)

        self._anim_group.start()

    def _on_anim_finished(self) -> None:
        if self._opacity_effect is not None:
            self._opacity_effect.setEnabled(False)
        self._shadow.setEnabled(True)
        if not self._expanded:
            self.setVisible(False)

    def refresh_theme(self) -> None:
        t = self.tokens
        self._frame.setStyleSheet(
            f"QFrame#overlay_drawer_frame {{ background-color: {t.bg_surface}; "
            f"border: 1px solid {t.border_default}; border-radius: {t.radius_lg}px; }}"
        )
        self._shadow.setColor(QColor(0, 0, 0, 120 if t.is_dark else 55))

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._host and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.reposition()
            return False

        if (
            self._expanded
            and self._frame.isVisible()
            and event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and isinstance(obj, QWidget)
            and QApplication.activePopupWidget() is None
            and QApplication.activeModalWidget() is None
            and obj.window() is self.window()
        ):
            global_pt = event.globalPosition().toPoint()
            local_pt = self._frame.mapFromGlobal(global_pt)
            if self._frame.rect().contains(local_pt):
                return super().eventFilter(obj, event)
            if not any(obj is p or p.isAncestorOf(obj) for p in (self._frame, *self._protected_widgets)):
                self.setExpanded(False)
        return super().eventFilter(obj, event)

    def shutdown(self) -> None:
        self._anim_group.stop()
        self._host.removeEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)


# endregion
