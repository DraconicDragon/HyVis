"""
message_dialog.py - Flexible themed message/confirmation dialog built with AppButton.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStyle,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from hyvis.gui.base_widgets import AppButton, CopyButton
from hyvis.gui.theme import AppIcon, ButtonSize, ButtonVariant


class MessageIcon(StrEnum):
    NONE = "none"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    QUESTION = "question"


_STANDARD_ICON_MAP: dict[MessageIcon, QStyle.StandardPixmap] = {
    MessageIcon.INFO: QStyle.StandardPixmap.SP_MessageBoxInformation,
    MessageIcon.WARNING: QStyle.StandardPixmap.SP_MessageBoxWarning,
    MessageIcon.ERROR: QStyle.StandardPixmap.SP_MessageBoxCritical,
    MessageIcon.QUESTION: QStyle.StandardPixmap.SP_MessageBoxQuestion,
}

_WRAP_WIDTH = 460


@dataclass(frozen=True, slots=True)
class MessageButton:
    """Button specification for AppMessageDialog."""

    id: str
    label: str
    icon: AppIcon | str | None = None
    variant: ButtonVariant = ButtonVariant.DEFAULT
    default: bool = False
    align_left: bool = False


class AppMessageDialog(QDialog):
    """
    Reusable modal message/confirmation dialog built with AppButton and native QStyle severity icons.
    """

    def __init__(
        self,
        title: str,
        text: str,
        *,
        informative_text: str | None = None,
        detailed_text: str | None = None,
        icon: MessageIcon = MessageIcon.INFO,
        buttons: Sequence[MessageButton] = (),
        cancel_id: str | None = None,
        checkbox_text: str | None = None,
        selectable_text: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cancel_id = cancel_id
        self.clicked_id: str | None = cancel_id

        self._buttons = tuple(buttons) or (
            MessageButton("ok", "OK", icon=AppIcon.CHECK, variant=ButtonVariant.DEFAULT, default=True),
        )
        if self._cancel_id is None and len(self._buttons) == 1:
            self._cancel_id = self._buttons[0].id
            self.clicked_id = self._cancel_id

        self._checkbox: QCheckBox | None = None
        self._details_edit: QTextEdit | None = None
        self._details_btn: AppButton | None = None

        self.setWindowTitle(title)
        self.setModal(True)

        self._setup_ui(
            text=text,
            informative_text=informative_text,
            detailed_text=detailed_text,
            icon=icon,
            checkbox_text=checkbox_text,
            selectable_text=selectable_text,
        )

    @staticmethod
    def _configure_label(label: QLabel, raw_text: str, *, selectable: bool) -> None:
        if selectable:
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        fm = label.fontMetrics()
        lines = raw_text.splitlines() or [raw_text]
        natural_w = max(fm.horizontalAdvance(line) for line in lines)
        if natural_w > _WRAP_WIDTH:
            label.setWordWrap(True)
            label.setFixedWidth(_WRAP_WIDTH)

    def _setup_ui(
        self,
        *,
        text: str,
        informative_text: str | None,
        detailed_text: str | None,
        icon: MessageIcon,
        checkbox_text: str | None,
        selectable_text: bool,
    ) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

        # 1. Content row: Standard Icon + Top-Aligned Text (+ optional checkbox / details)
        content_row = QHBoxLayout()
        content_row.setContentsMargins(12, 12, 12, 10)
        content_row.setSpacing(14)

        std_pixmap = _STANDARD_ICON_MAP.get(icon)
        if std_pixmap is not None:
            icon_lbl = QLabel(self)
            icon_pix = self.style().standardIcon(std_pixmap).pixmap(48, 48)
            icon_lbl.setPixmap(icon_pix)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignTop)
            icon_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            content_row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        text_container = QWidget(self)
        text_layout = QVBoxLayout(text_container)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(6)

        title_lbl = QLabel(text, text_container)
        self._configure_label(title_lbl, text, selectable=selectable_text)
        text_layout.addWidget(title_lbl)

        if informative_text:
            info_lbl = QLabel(informative_text, text_container)
            self._configure_label(info_lbl, informative_text, selectable=selectable_text)
            text_layout.addWidget(info_lbl)

        if checkbox_text:
            self._checkbox = QCheckBox(checkbox_text, text_container)
            text_layout.addWidget(self._checkbox)

        if detailed_text:
            details_toggle_row = QHBoxLayout()
            details_toggle_row.setContentsMargins(0, 4, 0, 0)
            details_toggle_row.setSpacing(6)

            self._details_btn = AppButton(
                "Show Details",
                variant=ButtonVariant.DEFAULT,
                size=ButtonSize.SM,
                parent=text_container,
            )
            self._details_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._details_btn.clicked.connect(self._toggle_details)
            details_toggle_row.addWidget(self._details_btn)

            copy_details_btn = CopyButton(
                "Copy Details",
                lambda: detailed_text,
                variant=ButtonVariant.DEFAULT,
                size=ButtonSize.SM,
                tooltip="Copy detailed error text to clipboard",
                parent=text_container,
            )
            details_toggle_row.addWidget(copy_details_btn)
            details_toggle_row.addStretch(1)
            text_layout.addLayout(details_toggle_row)

            self._details_edit = QTextEdit(text_container)
            self._details_edit.setReadOnly(True)
            self._details_edit.setPlainText(detailed_text)
            self._details_edit.setFixedHeight(140)
            self._details_edit.setMinimumWidth(_WRAP_WIDTH)
            self._details_edit.setVisible(False)
            text_layout.addWidget(self._details_edit)

        text_layout.addStretch(1)
        content_row.addWidget(text_container, stretch=1)
        root.addLayout(content_row)

        # 2. Buttons row
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(10, 0, 10, 10)
        btn_row.setSpacing(10)

        left_buttons = [b for b in self._buttons if b.align_left]
        right_buttons = [b for b in self._buttons if not b.align_left]

        for spec in left_buttons:
            btn_row.addWidget(self._create_button(spec))

        if left_buttons and right_buttons:
            btn_row.addSpacing(24)
        btn_row.addStretch(1)

        for spec in right_buttons:
            btn_row.addWidget(self._create_button(spec))

        root.addLayout(btn_row)

    def _create_button(self, spec: MessageButton) -> AppButton:
        btn = AppButton(
            spec.label,
            icon=spec.icon,
            variant=spec.variant,
            size=ButtonSize.MD,
            parent=self,
        )
        if spec.default:
            btn.setDefault(True)
        btn.clicked.connect(lambda _=False, bid=spec.id: self._on_button_clicked(bid))
        return btn

    def _on_button_clicked(self, button_id: str) -> None:
        self.clicked_id = button_id
        if button_id == self._cancel_id:
            self.reject()
        else:
            self.accept()

    def _toggle_details(self) -> None:
        if self._details_edit is None or self._details_btn is None:
            return
        expanded = not self._details_edit.isVisible()
        self._details_edit.setVisible(expanded)
        self._details_btn.setText("Hide Details" if expanded else "Show Details")

    def is_checked(self) -> bool:
        return bool(self._checkbox.isChecked()) if self._checkbox is not None else False

    def reject(self) -> None:
        if self._cancel_id is not None:
            self.clicked_id = self._cancel_id
        super().reject()

    # region Convenience Helpers

    @classmethod
    def information(
        cls,
        parent: QWidget | None,
        title: str,
        text: str,
        *,
        informative_text: str | None = None,
        detailed_text: str | None = None,
    ) -> str | None:
        dlg = cls(
            title,
            text,
            informative_text=informative_text,
            detailed_text=detailed_text,
            icon=MessageIcon.INFO,
            parent=parent,
        )
        dlg.exec()
        return dlg.clicked_id

    @classmethod
    def warning(
        cls,
        parent: QWidget | None,
        title: str,
        text: str,
        *,
        informative_text: str | None = None,
        detailed_text: str | None = None,
    ) -> str | None:
        dlg = cls(
            title,
            text,
            informative_text=informative_text,
            detailed_text=detailed_text,
            icon=MessageIcon.WARNING,
            selectable_text=True,
            parent=parent,
        )
        dlg.exec()
        return dlg.clicked_id

    @classmethod
    def critical(
        cls,
        parent: QWidget | None,
        title: str,
        text: str,
        *,
        informative_text: str | None = None,
        detailed_text: str | None = None,
    ) -> str | None:
        dlg = cls(
            title,
            text,
            informative_text=informative_text,
            detailed_text=detailed_text,
            icon=MessageIcon.ERROR,
            selectable_text=True,
            parent=parent,
        )
        dlg.exec()
        return dlg.clicked_id

    @classmethod
    def confirm(
        cls,
        parent: QWidget | None,
        title: str,
        text: str,
        *,
        informative_text: str | None = None,
        icon: MessageIcon = MessageIcon.QUESTION,
        confirm_text: str = "Yes",
        confirm_icon: AppIcon | str | None = AppIcon.CHECK,
        confirm_variant: ButtonVariant = ButtonVariant.PRIMARY,
        cancel_text: str = "Cancel",
        cancel_icon: AppIcon | str | None = AppIcon.CANCEL,
        default_confirm: bool = False,
    ) -> bool:
        dlg = cls(
            title,
            text,
            informative_text=informative_text,
            icon=icon,
            buttons=[
                MessageButton(
                    "confirm",
                    confirm_text,
                    icon=confirm_icon,
                    variant=confirm_variant,
                    default=default_confirm,
                ),
                MessageButton(
                    "cancel",
                    cancel_text,
                    icon=cancel_icon,
                    variant=ButtonVariant.DEFAULT,
                    default=not default_confirm,
                ),
            ],
            cancel_id="cancel",
            parent=parent,
        )
        dlg.exec()
        return dlg.clicked_id == "confirm"

    # endregion
