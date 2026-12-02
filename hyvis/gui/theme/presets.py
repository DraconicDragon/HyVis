"""
presets.py — Built-in theme definitions bridging QPalette and ThemeTokens.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette

from hyvis.gui.theme.tokens import ThemeTokens


@dataclass(frozen=True)
class ThemePreset:
    id: str
    display_name: str
    is_dark: bool
    create_palette: Callable[[QPalette], QPalette | None]
    create_tokens: Callable[[QPalette, str | None], ThemeTokens]


def _set_disabled_text_colors(palette: QPalette, muted_color: str) -> None:
    color = QColor(muted_color)
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, color)


# region Dark Themes


def _build_mocha_palette(_: QPalette) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#1e1e2e"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#cdd6f4"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#181825"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#313244"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#cdd6f4"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#313244"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#cdd6f4"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#45475a"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#89b4fa"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#11111b"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#6c7086"))
    _set_disabled_text_colors(pal, "#6c7086")
    return pal


def _build_nord_palette(_: QPalette) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#2e3440"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#eceff4"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#eff1f5"))

    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#3b4252"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#eceff4"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#ccd0da"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#eceff4"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#4c566a"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#88c0d0"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#eff1f5"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#7b88a1"))
    _set_disabled_text_colors(pal, "#7b88a1")
    return pal


def _build_dracula_palette(_: QPalette) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#282a36"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#f8f8f2"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#21222c"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#343746"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#f8f8f2"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#343746"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#f8f8f2"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#44475a"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#bd93f9"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#282a36"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#6272a4"))
    _set_disabled_text_colors(pal, "#6272a4")
    return pal


def _build_tokyo_night_palette(_: QPalette) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#1a1b26"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#c0caf5"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#16161e"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#24283b"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#c0caf5"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#24283b"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#c0caf5"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#414868"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#7aa2f7"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#1a1b26"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#565f89"))
    _set_disabled_text_colors(pal, "#565f89")
    return pal


# endregion


# region Light Themes


def _build_latte_palette(_: QPalette) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#eff1f5"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#4c4f69"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#e6e9ef"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#4c4f69"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#e6e9ef"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#4c4f69"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#bcc0cc"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#1e66f5"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#8c8fa1"))
    _set_disabled_text_colors(pal, "#8c8fa1")
    return pal


def _build_github_light_palette(_: QPalette) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#f6f8fa"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#1f2328"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#f6f8fa"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#1f2328"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#f6f8fa"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#1f2328"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#d1d9e0"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#0969da"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#818b98"))
    _set_disabled_text_colors(pal, "#818b98")
    return pal


# endregion


BUILTIN_THEMES: dict[str, ThemePreset] = {
    "system": ThemePreset(
        id="system",
        display_name="System (Default)",
        is_dark=True,
        create_palette=lambda _: None,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
    "catppuccin_mocha": ThemePreset(
        id="catppuccin_mocha",
        display_name="Catppuccin Mocha (Dark)",
        is_dark=True,
        create_palette=_build_mocha_palette,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
    "nord": ThemePreset(
        id="nord",
        display_name="Nord (Dark)",
        is_dark=True,
        create_palette=_build_nord_palette,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
    "dracula": ThemePreset(
        id="dracula",
        display_name="Dracula (Dark)",
        is_dark=True,
        create_palette=_build_dracula_palette,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
    "tokyo_night": ThemePreset(
        id="tokyo_night",
        display_name="Tokyo Night (Dark)",
        is_dark=True,
        create_palette=_build_tokyo_night_palette,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
    "catppuccin_latte": ThemePreset(
        id="catppuccin_latte",
        display_name="Catppuccin Latte (Light)",
        is_dark=False,
        create_palette=_build_latte_palette,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
    "github_light": ThemePreset(
        id="github_light",
        display_name="GitHub Light",
        is_dark=False,
        create_palette=_build_github_light_palette,
        create_tokens=lambda pal, accent: ThemeTokens.from_palette(pal, accent_override=accent),
    ),
}


ACCENT_PRESETS: dict[str, str] = {
    "Rosewater": "#dc8a78",
    "Flamingo": "#dd7878",
    "Pink": "#ea76cb",
    "Mauve": "#8839ef",
    "Red": "#d20f39",
    "Maroon": "#e64553",
    "Peach": "#fe640b",
    "Yellow": "#df8e1d",
    "Green": "#40a02b",
    "Teal": "#179299",
    "Sky": "#04a5e5",
    "Sapphire": "#209fb5",
    "Blue": "#1e66f5",
    "Lavender": "#7287fd",
}
