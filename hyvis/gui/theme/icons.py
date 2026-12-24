"""
icons.py — Theme-synchronized qtawesome icon registry and helpers.
"""

from __future__ import annotations

from enum import StrEnum

from PySide6.QtGui import QIcon

from hyvis.gui.theme.tokens import ButtonVariant, ThemeTokens


class AppIcon(StrEnum):
    """Canonical qtawesome icon names used across HyVis."""

    CLOSE = "mdi6.close"
    FILE_NEW = "mdi6.file-plus"
    FILE_OPEN = "mdi6.folder-open"
    FILE_RECENT = "mdi6.history"
    FILE_SAVE = "mdi6.content-save"
    FILE_SAVE_AS = "mdi6.content-save-edit"
    GITHUB = "mdi6.github"
    COPY = "mdi6.content-copy"
    CHECK = "mdi6.check"
    CONNECT = "mdi6.link-variant"
    REFRESH = "mdi6.refresh"
    EXIT = "mdi6.exit-to-app"
    PREFERENCES = "mdi6.cog"
    ABOUT = "mdi6.information-outline"
    DELETE = "mdi6.delete"
    CANCEL = "mdi6.cancel"
    PLAY = "mdi6.play"
    PAUSE = "mdi6.pause"
    REPEAT = "mdi6.repeat"
    SKIP_PREV = "mdi6.skip-previous"
    SKIP_NEXT = "mdi6.skip-next"


def button_icon_colors(variant: ButtonVariant, tokens: ThemeTokens) -> tuple[str, str, str, str]:
    """Return `(normal, hover, pressed, disabled)` colors matching compiler.py AppButton QSS."""
    if variant == ButtonVariant.PRIMARY:
        return tokens.text_on_accent, tokens.text_on_accent, tokens.text_on_accent, tokens.text_disabled
    if variant == ButtonVariant.GHOST:
        return tokens.text_secondary, tokens.text_primary, tokens.text_primary, tokens.text_disabled
    if variant == ButtonVariant.DANGER:
        return tokens.status_danger, tokens.status_danger, tokens.text_on_accent, tokens.text_disabled
    if variant == ButtonVariant.DANGER_GHOST:
        return tokens.text_muted, tokens.status_danger, tokens.text_on_accent, tokens.text_disabled
    return tokens.text_primary, tokens.text_primary, tokens.text_primary, tokens.text_disabled


def make_icon(
    name: AppIcon | str,
    *,
    color: str | None = None,
    color_active: str | None = None,
    color_disabled: str | None = None,
    scale_factor: float = 1.12,
) -> QIcon:
    """Create a theme-colored QIcon via qtawesome."""
    import qtawesome as qta

    from hyvis.gui.theme.manager import theme_manager

    t = theme_manager.current_tokens
    c_norm = color or t.text_primary
    c_act = color_active or c_norm
    c_dis = color_disabled or t.text_disabled
    return qta.icon(
        str(name),
        color=c_norm,
        color_active=c_act,
        color_disabled=c_dis,
        scale_factor=scale_factor,
    )
