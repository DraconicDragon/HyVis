"""
tokens.py — ThemeTokens schema, semantic enums, and palette-driven token construction.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtGui import QColor, QPalette

from hyvis.gui.theme.colors import (
    adjust_color_lightness,
    blend_colors,
    get_system_accent_color,
    is_palette_dark,
)

# region Semantic Enums


class ThemeProperty(StrEnum):
    CARD_THEME = "cardTheme"
    STATE = "state"
    BTN_VARIANT = "btnVariant"
    BTN_SIZE = "btnSize"
    TEXT_ROLE = "textRole"


class CardTheme(StrEnum):
    DEFAULT = "default"
    INFO = "info"
    CYAN = "cyan"
    PURPLE = "purple"
    SUCCESS = "success"
    DANGER = "danger"
    WARNING = "warning"
    INFO_VIVID = "info_vivid"
    WARNING_VIVID = "warning_vivid"
    DANGER_VIVID = "danger_vivid"


class WidgetState(StrEnum):
    DEFAULT = "default"
    OVERRIDDEN = "overridden"
    ERROR = "error"
    HIGHLIGHT = "highlight"


class ButtonVariant(StrEnum):
    DEFAULT = "default"
    PRIMARY = "primary"
    GHOST = "ghost"
    DANGER = "danger"
    DANGER_GHOST = "danger_ghost"


class TextRole(StrEnum):
    SECONDARY = "secondary"
    MUTED = "muted"
    ACCENT = "accent"
    SUCCESS = "success"
    WARNING = "warning"
    DANGER = "danger"
    INFO = "info"


class ButtonSize(StrEnum):
    XS = "xs"
    SM = "sm"
    MD = "md"
    LG = "lg"


# endregion


# region Design Tokens


@dataclass(frozen=True, kw_only=True)
class ThemeTokens:
    is_dark: bool

    # Surfaces & Controls (opaque hex to avoid double-alpha artifacts on rounded corners)
    bg_window: str
    bg_surface: str
    bg_subtle_hover: str
    bg_control: str
    bg_control_hover: str
    bg_control_pressed: str

    # Borders
    border_subtle: str
    border_default: str

    # Text
    text_primary: str
    text_secondary: str
    text_muted: str
    text_disabled: str
    text_on_accent: str

    # Accent
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_tint: str
    accent_tint_strong: str
    accent_border: str

    # Semantic Statuses
    status_success: str
    status_success_tint: str
    status_success_border: str

    status_warning: str
    status_warning_tint: str
    status_warning_border: str

    status_danger: str
    status_danger_tint: str
    status_danger_tint_hover: str
    status_danger_border: str

    status_info: str
    status_info_tint: str
    status_info_border: str

    # Purple Card Accent
    purple_tint: str
    purple_border: str

    # Scrollbars
    scrollbar_rail: str
    scrollbar_thumb: str
    scrollbar_thumb_hover: str

    # Geometry
    radius_xs: int = 2
    radius_sm: int = 4
    radius_md: int = 6
    radius_lg: int = 8

    @classmethod
    def from_palette(cls, palette: QPalette, accent_override: str | None = None) -> ThemeTokens:
        """Derive theme tokens directly from the active system or custom QPalette."""
        dark = is_palette_dark(palette)
        accent_hex = accent_override or get_system_accent_color(palette)

        text_color = palette.color(QPalette.ColorRole.WindowText).name()
        base_color = palette.color(QPalette.ColorRole.Base).name()
        window_color = palette.color(QPalette.ColorRole.Window).name()

        card_surface = adjust_color_lightness(window_color, 1.10) if dark else base_color

        # Semantic status colors
        success_hex = "#34d399" if dark else "#059669"
        warning_hex = "#fbbf24" if dark else "#d97706"
        danger_hex = "#f43f5e" if dark else "#e11d48"
        info_hex = "#38bdf8" if dark else "#0284c7"
        purple_hex = "#a855f7"

        accent_color_obj = QColor(accent_hex)
        contrast_text = "#ffffff" if accent_color_obj.lightnessF() < 0.65 else "#000000"

        # todo: accent color doesnt update light/dark mode on system theme switch
        # there is related issue with this but just noting

        return cls(
            is_dark=dark,
            bg_window=window_color,
            bg_surface=card_surface,
            bg_subtle_hover=blend_colors(text_color, window_color, 0.06),
            bg_control=blend_colors(text_color, card_surface, 0.04 if dark else 0.0),
            bg_control_hover=blend_colors(text_color, card_surface, 0.12 if dark else 0.08),
            bg_control_pressed=blend_colors(text_color, card_surface, 0.18 if dark else 0.13),
            border_subtle=blend_colors(text_color, card_surface, 0.11 if dark else 0.19),
            border_default=blend_colors(text_color, card_surface, 0.22 if dark else 0.42),
            text_primary=text_color,
            text_secondary=blend_colors(text_color, window_color, 0.75 if dark else 0.70),
            text_muted=blend_colors(text_color, window_color, 0.50),
            text_disabled=blend_colors(text_color, window_color, 0.40 if dark else 0.50),
            text_on_accent=contrast_text,
            accent=accent_hex,
            accent_hover=adjust_color_lightness(accent_hex, 1.15 if dark else 0.90),
            accent_pressed=adjust_color_lightness(accent_hex, 0.85 if dark else 0.75),
            accent_tint=blend_colors(accent_hex, card_surface, 0.15 if dark else 0.11),
            accent_tint_strong=blend_colors(accent_hex, window_color, 0.28 if dark else 0.20),
            accent_border=blend_colors(accent_hex, card_surface, 0.70 if dark else 0.60),
            status_success=success_hex,
            status_success_tint=blend_colors(success_hex, card_surface, 0.14 if dark else 0.10),
            status_success_border=blend_colors(success_hex, card_surface, 0.50 if dark else 0.40),
            status_warning=warning_hex,
            status_warning_tint=blend_colors(warning_hex, card_surface, 0.14 if dark else 0.10),
            status_warning_border=blend_colors(warning_hex, card_surface, 0.50 if dark else 0.40),
            status_danger=danger_hex,
            status_danger_tint=blend_colors(danger_hex, card_surface, 0.14 if dark else 0.10),
            status_danger_tint_hover=blend_colors(danger_hex, card_surface, 0.24 if dark else 0.18),
            status_danger_border=blend_colors(danger_hex, card_surface, 0.50 if dark else 0.40),
            status_info=info_hex,
            status_info_tint=blend_colors(info_hex, card_surface, 0.14 if dark else 0.10),
            status_info_border=blend_colors(info_hex, card_surface, 0.50 if dark else 0.40),
            purple_tint=blend_colors(purple_hex, card_surface, 0.13 if dark else 0.09),
            purple_border=blend_colors(purple_hex, card_surface, 0.50 if dark else 0.40),
            scrollbar_rail=blend_colors("#000000", window_color, 0.25 if dark else 0.06),
            scrollbar_thumb=blend_colors("#ffffff" if dark else "#000000", window_color, 0.20),
            scrollbar_thumb_hover=blend_colors("#ffffff" if dark else "#000000", window_color, 0.35),
        )


# endregion
