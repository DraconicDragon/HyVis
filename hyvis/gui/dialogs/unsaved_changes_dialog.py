"""
unsaved_changes_dialog.py — Confirmation dialog prompting the user when uncommitted changes exist.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from PySide6.QtWidgets import QWidget

from hyvis.gui.dialogs.message_dialog import AppMessageDialog, MessageButton, MessageIcon
from hyvis.gui.theme import AppIcon, ButtonVariant


class UnsavedChangesAction(StrEnum):
    SAVE = "save"
    SAVE_AS = "save_as"
    DISCARD = "discard"
    CANCEL = "cancel"


class UnsavedChangesDialog(AppMessageDialog):
    """
    Modal dialog prompting the user when unsaved changes exist.
    """

    def __init__(
        self,
        current_path: Path | None = None,
        *,
        allow_discard: bool = True,
        message: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        path_str = f"'{current_path.name}'" if current_path else "Untitled Configuration"
        buttons: list[MessageButton] = []

        if allow_discard:
            buttons.append(
                MessageButton(
                    UnsavedChangesAction.DISCARD,
                    "Discard",
                    icon=AppIcon.DELETE,
                    variant=ButtonVariant.DANGER_GHOST,
                    align_left=True,
                )
            )

        buttons.extend(
            [
                MessageButton(
                    UnsavedChangesAction.SAVE_AS,
                    "Save As...",
                    icon=AppIcon.FILE_SAVE_AS,
                    variant=ButtonVariant.DEFAULT,
                ),
                MessageButton(
                    UnsavedChangesAction.SAVE,
                    "Save",
                    icon=AppIcon.FILE_SAVE,
                    variant=ButtonVariant.DEFAULT,
                ),
                MessageButton(
                    UnsavedChangesAction.CANCEL,
                    "Cancel",
                    icon=AppIcon.CANCEL,
                    variant=ButtonVariant.DEFAULT,
                    default=True,
                ),
            ]
        )

        super().__init__(
            "Unsaved Changes",
            f"The configuration {path_str} has unsaved changes.",
            informative_text=message or "What would you like to do before proceeding?",
            icon=MessageIcon.QUESTION,
            buttons=buttons,
            cancel_id=UnsavedChangesAction.CANCEL,
            parent=parent,
        )

    @property
    def action(self) -> UnsavedChangesAction:
        if self.clicked_id in (
            UnsavedChangesAction.SAVE,
            UnsavedChangesAction.SAVE_AS,
            UnsavedChangesAction.DISCARD,
        ):
            return UnsavedChangesAction(self.clicked_id)
        return UnsavedChangesAction.CANCEL


def prompt_unsaved_changes(
    parent: QWidget,
    current_path: Path | None = None,
    *,
    allow_discard: bool = True,
    message: str | None = None,
) -> UnsavedChangesAction:
    """Convenience helper to construct and run the UnsavedChangesDialog."""
    dialog = UnsavedChangesDialog(
        current_path=current_path,
        allow_discard=allow_discard,
        message=message,
        parent=parent,
    )
    dialog.exec()
    return dialog.action
