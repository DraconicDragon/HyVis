from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QCheckBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from hyvis.config import FieldUIMeta
from hyvis.gui.base_widgets import SemanticLabel
from hyvis.gui.schema_binding import validate_field_ui_metadata
from hyvis.gui.theme import AutoRepolishMixin, CardTheme, TextRole, ThemeProperty, WidgetState


class _TitleLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, ev: QMouseEvent) -> None:
        if ev.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(ev)


class SectionCard(AutoRepolishMixin, QFrame):
    """
    Structured card with an inline header and QSS property integration.
    Uses AutoRepolishMixin for automatic repolishing on property updates.
    """

    _CONTENT_MARGINS = (6, 0, 6, 4)

    toggled = Signal(bool)
    collapsedChanged = Signal(bool)

    def __init__(
        self,
        title: str = "",
        tooltip: str = "",
        field_name: str | None = None,
        theme: CardTheme = CardTheme.DEFAULT,
        parent: QWidget | None = None,
        *,
        field_info: Any = None,
        hint: str = "",
        note: str = "",
        note_tone: TextRole = TextRole.SECONDARY,
        collapsible: bool = False,
        collapsed: bool = False,
    ) -> None:
        super().__init__(parent)
        if field_info is not None:
            validate_field_ui_metadata(field_info, field_label=field_name or "SectionCard")
            meta = FieldUIMeta.from_field_info(field_info, field_label=field_name or "SectionCard")
            title = title or str(field_info.title)
            tooltip = tooltip or str(field_info.description)
            hint = hint or (meta.hint or "")
            if not note and meta.note:
                note = meta.note
                note_tone = TextRole(meta.note_tone)

        self._title = title
        self._hint_text = hint
        self._note_text = note
        self._is_checkable = False
        self._is_collapsible = False
        self._is_collapsed = False
        self._theme = theme

        if field_name:
            self.setObjectName(field_name)

        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setProperty(ThemeProperty.CARD_THEME, theme)
        self.setProperty(ThemeProperty.STATE, WidgetState.DEFAULT)

        card_layout = QVBoxLayout(self)
        card_layout.setContentsMargins(8, 6, 8, 8)
        card_layout.setSpacing(8)

        # Header container
        self._header_widget = QWidget(self)
        header_layout = QHBoxLayout(self._header_widget)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)
        self._header_layout = header_layout

        self._collapse_indicator = _TitleLabel("▼", self._header_widget)
        self._collapse_indicator.setProperty(ThemeProperty.TEXT_ROLE, TextRole.SECONDARY)
        self._collapse_indicator.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_indicator.setVisible(False)
        self._collapse_indicator.clicked.connect(self._on_collapse_clicked)
        header_layout.addWidget(self._collapse_indicator)

        self._checkbox = QCheckBox(self._header_widget)
        self._checkbox.setVisible(False)
        self._checkbox.toggled.connect(self._on_check_toggled)
        header_layout.addWidget(self._checkbox)

        self._title_label = _TitleLabel(title, self._header_widget)
        self._title_label.setStyleSheet("font-weight: 650;")
        if tooltip:
            self._title_label.setToolTip(tooltip)
        self._title_label.clicked.connect(self._on_title_clicked)
        header_layout.addWidget(self._title_label)

        header_layout.addStretch(1)

        self._badge_label = SemanticLabel(parent=self._header_widget, role=TextRole.ACCENT)
        self._badge_label.setStyleSheet("font-size: 12px; font-weight: 500;")
        self._badge_label.setVisible(False)
        header_layout.addWidget(self._badge_label)

        card_layout.addWidget(self._header_widget)

        self._hint_label = SemanticLabel(hint, role=TextRole.SECONDARY, parent=self, markdown=True)
        self._hint_label.setContentsMargins(6, 0, 6, 0)
        self._hint_label.setStyleSheet("border: none; background: transparent;")
        self._hint_label.setVisible(bool(hint))
        card_layout.addWidget(self._hint_label)

        # Content container
        self._content_widget = QWidget(self)
        self._content_layout = QVBoxLayout(self._content_widget)
        self._content_layout.setContentsMargins(*self._CONTENT_MARGINS)
        self._content_layout.setSpacing(6)
        card_layout.addWidget(self._content_widget)

        self._note_label = SemanticLabel(note, role=note_tone, parent=self, markdown=True)
        self._note_label.setContentsMargins(6, 0, 6, 2)
        self._note_label.setStyleSheet("border: none; background: transparent;")
        self._note_label.setVisible(bool(note))
        card_layout.addWidget(self._note_label)

        if collapsible:
            self.setCollapsible(True)
            self.setCollapsed(collapsed)
        else:
            self._update_header_visibility()

    @property
    def content_layout(self) -> QVBoxLayout:
        if isinstance(self._content_layout, QVBoxLayout):
            return self._content_layout
        raise TypeError(f"content_layout is {type(self._content_layout).__name__}, expected QVBoxLayout")

    def set_highlight_state(self, is_overridden: bool = False, is_error: bool = False) -> None:
        """Set state property; AutoRepolishMixin auto-repolishes QSS rules."""
        if is_error:
            self.setProperty(ThemeProperty.STATE, WidgetState.ERROR)
        elif is_overridden:
            self.setProperty(ThemeProperty.STATE, WidgetState.OVERRIDDEN)
        else:
            self.setProperty(ThemeProperty.STATE, WidgetState.DEFAULT)

    def _update_header_visibility(self) -> None:
        # Hide header container if no title is present and card isn't checkable/collapsible
        has_content = bool(self._title or self._is_checkable or self._is_collapsible or self._badge_label.isVisible())
        self._header_widget.setVisible(has_content)

    def _sync_body_visibility(self) -> None:
        visible = not (self._is_collapsible and self._is_collapsed)
        self._hint_label.setVisible(visible and bool(self._hint_text))
        self._content_widget.setVisible(visible)
        self._note_label.setVisible(visible and bool(self._note_text))

    def _sync_title_cursor(self) -> None:
        interactive = self._is_checkable or self._is_collapsible
        self._title_label.setCursor(Qt.CursorShape.PointingHandCursor if interactive else Qt.CursorShape.ArrowCursor)

    def addHeaderWidget(self, widget: QWidget) -> None:
        """Add an action widget to the right side of the header row."""
        self._header_layout.addWidget(widget)
        self._header_widget.setVisible(True)

    def setContentLayout(self, layout: QFormLayout | QVBoxLayout | QHBoxLayout) -> None:
        """Replace internal content layout with a specialized layout."""
        if self._title or self._is_checkable or self._is_collapsible:
            layout.setContentsMargins(*self._CONTENT_MARGINS)
        QWidget().setLayout(self._content_layout)
        self._content_layout = layout
        self._content_widget.setLayout(layout)

    def setCheckable(self, checkable: bool) -> None:
        if checkable and self._is_collapsible:
            raise ValueError("SectionCard cannot be both checkable and collapsible.")
        self._is_checkable = checkable
        self._checkbox.setVisible(checkable)
        self._sync_title_cursor()
        self._update_header_visibility()
        if not checkable:
            self._content_widget.setEnabled(True)
            self._note_label.setEnabled(True)

    def setChecked(self, checked: bool) -> None:
        self._checkbox.blockSignals(True)
        self._checkbox.setChecked(checked)
        self._checkbox.blockSignals(False)
        enabled = checked if self._is_checkable else True
        self._content_widget.setEnabled(enabled)
        self._note_label.setEnabled(enabled)

    def isChecked(self) -> bool:
        return self._checkbox.isChecked() if self._is_checkable else True

    def setCollapsible(self, collapsible: bool) -> None:
        if collapsible and self._is_checkable:
            raise ValueError("SectionCard cannot be both collapsible and checkable.")
        self._is_collapsible = collapsible
        self._collapse_indicator.setVisible(collapsible)
        self._sync_title_cursor()
        self._update_header_visibility()
        if not collapsible:
            self._is_collapsed = False
        self._sync_body_visibility()

    def isCollapsible(self) -> bool:
        return self._is_collapsible

    def setCollapsed(self, collapsed: bool) -> None:
        new_state = bool(collapsed) if self._is_collapsible else False
        changed = new_state != self._is_collapsed
        self._is_collapsed = new_state
        self._collapse_indicator.setText("▶" if self._is_collapsed else "▼")
        self._sync_body_visibility()
        self.updateGeometry()
        if changed:
            self.collapsedChanged.emit(self._is_collapsed)

    def isCollapsed(self) -> bool:
        return self._is_collapsed

    def toggleCollapsed(self) -> None:
        if self._is_collapsible:
            self.setCollapsed(not self._is_collapsed)

    def setTitle(self, title: str) -> None:
        self._title = title
        self._title_label.setText(title)
        self._update_header_visibility()

    def setBadge(self, text: str, tone: TextRole = TextRole.ACCENT) -> None:
        self._badge_label.setProperty(ThemeProperty.TEXT_ROLE, tone)
        if text:
            self._badge_label.setText(text)
            self._badge_label.setVisible(True)
        else:
            self._badge_label.clear()
            self._badge_label.setVisible(False)
        self._update_header_visibility()

    def setHint(self, text: str) -> None:
        self._hint_text = text
        self._hint_label.setText(text)
        self._sync_body_visibility()

    def setNote(self, text: str, tone: TextRole = TextRole.SECONDARY) -> None:
        self._note_text = text
        self._note_label.setProperty(ThemeProperty.TEXT_ROLE, tone)
        self._note_label.setText(text)
        self._sync_body_visibility()

    def set_info_tooltip(self, tooltip: str) -> None:
        """Set the tooltip directly on the title label."""
        self._title_label.setToolTip(tooltip)

    def _on_check_toggled(self, checked: bool) -> None:
        self._content_widget.setEnabled(checked)
        self._note_label.setEnabled(checked)
        self.toggled.emit(checked)

    def _on_collapse_clicked(self) -> None:
        self.toggleCollapsed()

    def _on_title_clicked(self) -> None:
        if self._is_checkable:
            self._checkbox.toggle()
        elif self._is_collapsible:
            self.toggleCollapsed()
