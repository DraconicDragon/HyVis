"""
compiler.py — Surgical stylesheet compiler.
"""

from __future__ import annotations

from hyvis.gui.theme.tokens import ThemeTokens

# todo: add AppButton to base_widgets and look over qpushbutton QSS again


# region Core, Dividers


def _build_dividers_and_splitters(t: ThemeTokens) -> str:
    del t
    return """
/* Dividers & Splitters */
Divider {
    color: palette(mid);
    background-color: palette(mid);
    border: none;
}
QSplitter::handle:vertical {
    height: 6px;
    background-color: transparent;
    border-top: 1px solid palette(mid);
}
"""


# endregion


# region Custom Scrollbars


def _scrollbar_rules(
    t: ThemeTokens,
    *,
    selector: str,
    vertical_margin: str,
    horizontal_margin: str,
    radius: int,
) -> str:
    return f"""
{selector}:vertical {{
    background: {t.scrollbar_rail};
    width: 8px;
    margin: {vertical_margin};
    border-radius: {radius}px;
}}
{selector}::handle:vertical {{
    background: {t.scrollbar_thumb};
    min-height: 28px;
    border-radius: {radius}px;
}}
{selector}::handle:vertical:hover {{
    background: {t.scrollbar_thumb_hover};
}}
{selector}::add-line:vertical, {selector}::sub-line:vertical {{
    height: 0px;
    width: 0px;
}}

{selector}:horizontal {{
    background: {t.scrollbar_rail};
    height: 8px;
    margin: {horizontal_margin};
    border-radius: {radius}px;
}}
{selector}::handle:horizontal {{
    background: {t.scrollbar_thumb};
    min-width: 28px;
    border-radius: {radius}px;
}}
{selector}::handle:horizontal:hover {{
    background: {t.scrollbar_thumb_hover};
}}
{selector}::add-line:horizontal, {selector}::sub-line:horizontal {{
    height: 0px;
    width: 0px;
}}
"""


def _build_scrollbars(t: ThemeTokens) -> str:
    return "\n".join(
        [
            "/* More square-y, flush-end scrollbars */",
            _scrollbar_rules(
                t,
                selector="QScrollBar",
                vertical_margin="0px",
                horizontal_margin="0px 6px 0px 6px",
                radius=2,
            ),
            "/* Rounded, spaced scrollbars for SmoothScrollArea */",
            _scrollbar_rules(
                t,
                selector='QScrollBar[smoothScrollStyle="rounded"]',
                vertical_margin="6px 0px 6px 0px",
                horizontal_margin="0px 6px 0px 6px",
                radius=t.radius_sm,
            ),
        ]
    )


# endregion


# region Cards


def _build_cards(t: ThemeTokens) -> str:
    return f"""
/* Custom Cards Base */
SectionCard, TagSubsetCard, TagRuleCard {{
    background-color: {t.bg_surface};
    border: 1px solid {t.border_subtle};
    border-radius: {t.radius_md}px;
}}

/* Card Semantic Themes */
SectionCard[cardTheme="default"], TagRuleCard[cardTheme="default"] {{
    background-color: {t.bg_surface};
    border-color: {t.border_subtle};
}}
SectionCard[cardTheme="info"], TagRuleCard[cardTheme="info"] {{
    background-color: {t.status_info_tint};
    border-color: {t.status_info_border};
}}
SectionCard[cardTheme="cyan"], TagRuleCard[cardTheme="cyan"] {{
    background-color: {t.accent_tint};
    border-color: {t.accent_border};
}}
SectionCard[cardTheme="purple"], TagSubsetCard[cardTheme="purple"] {{
    background-color: {t.purple_tint};
    border-color: {t.purple_border};
}}
SectionCard[cardTheme="success"], TagRuleCard[cardTheme="success"] {{
    background-color: {t.status_success_tint};
    border-color: {t.status_success_border};
}}
SectionCard[cardTheme="danger"], TagRuleCard[cardTheme="danger"] {{
    background-color: {t.status_danger_tint};
    border-color: {t.status_danger_border};
}}
SectionCard[cardTheme="warning"], TagRuleCard[cardTheme="warning"] {{
    background-color: {t.status_warning_tint};
    border-color: {t.status_warning_border};
}}

/* Vivid Card Variants */
SectionCard[cardTheme="info_vivid"] {{
    background-color: {t.status_info_tint};
    border: 1.5px solid {t.status_info};
}}
SectionCard[cardTheme="warning_vivid"] {{
    background-color: {t.status_warning_tint};
    border: 1.5px solid {t.status_warning};
}}
SectionCard[cardTheme="danger_vivid"] {{
    background-color: {t.status_danger_tint};
    border: 1.5px solid {t.status_danger};
}}

/* Card State Overrides */
SectionCard[state="error"], TagSubsetCard[state="error"], TagRuleCard[state="error"] {{
    border: 1.5px solid {t.status_danger};
    background-color: {t.status_danger_tint};
}}
SectionCard[state="overridden"], TagSubsetCard[state="overridden"], TagRuleCard[state="overridden"] {{
    border: 1.5px solid {t.status_info};
    background-color: {t.status_info_tint};
}}
SectionCard[state="highlight"], TagSubsetCard[state="highlight"], TagRuleCard[state="highlight"] {{
    border: 1.5px solid {t.accent};
    background-color: {t.accent_tint};
}}
"""


# endregion


# region Button Variants


def _build_buttons(t: ThemeTokens) -> str:
    return f"""
AppButton {{
    border: 1px solid transparent;
    border-radius: {t.radius_sm}px;
}}
AppButton:focus {{
    outline: none;
}}

/* Sizes */
AppButton[btnSize="xs"] {{
    padding: 1.5px 2px;
    border-radius: {t.radius_xs}px;
}}
AppButton[btnSize="sm"] {{
    padding: 3px 6px;
    border-radius: {t.radius_xs}px;
}}
AppButton[btnSize="md"] {{
    padding: 6px 8px;
    border-radius: {t.radius_sm}px;
}}
AppButton[btnSize="lg"] {{
    padding: 10px 12px;
    border-radius: {t.radius_md}px;
}}

/* Compact Square Padding for Icon-Only Buttons */
AppButton[iconOnly="true"][btnSize="xs"] {{ padding: 2px; }}
AppButton[iconOnly="true"][btnSize="sm"] {{ padding: 4px; }}
AppButton[iconOnly="true"][btnSize="md"] {{ padding: 6px; }}
AppButton[iconOnly="true"][btnSize="lg"] {{ padding: 8px; }}

/* Style Variants */
AppButton[btnVariant="default"] {{
    background-color: {t.bg_control};
    border: 1px solid {t.border_default};
    color: {t.text_primary};
}}
AppButton[btnVariant="default"]:focus {{
    border-color: {t.accent_border};
}}
AppButton[btnVariant="default"]:hover {{
    border-color: {t.accent};
}}
AppButton[btnVariant="default"]:pressed {{
    background-color: {t.accent_tint_strong};
    border-color: {t.accent};
}}

AppButton[btnVariant="primary"] {{
    background-color: {t.accent};
    border: 1px solid {t.accent};
    color: {t.text_on_accent};
}}
AppButton[btnVariant="primary"]:focus {{
    border-color: {t.text_muted};
}}
AppButton[btnVariant="primary"]:hover {{
    background-color: {t.accent_hover};
    border-color: {t.accent_hover};
}}
AppButton[btnVariant="primary"]:pressed {{
    background-color: {t.accent_pressed};
    border-color: {t.accent_pressed};
}}

AppButton[btnVariant="ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {t.text_secondary};
}}
AppButton[btnVariant="ghost"]:focus {{
    border-color: {t.accent_border};
}}
AppButton[btnVariant="ghost"]:hover {{
    border-color: {t.accent};
    color: {t.text_primary};
}}
AppButton[btnVariant="ghost"]:pressed {{
    background-color: {t.accent_tint_strong};
    border-color: {t.accent};
}}

AppButton[btnVariant="danger"] {{
    background-color: {t.status_danger_tint};
    border: 1px solid {t.status_danger_border};
    color: {t.status_danger};
}}
AppButton[btnVariant="danger"]:focus {{
    border-color: {t.status_danger};
}}
AppButton[btnVariant="danger"]:hover {{
    background-color: {t.status_danger_tint_hover};
    border-color: {t.status_danger};
}}
AppButton[btnVariant="danger"]:pressed {{
    background-color: {t.status_danger};
    border-color: {t.status_danger};
    color: {t.text_on_accent};
}}

AppButton[btnVariant="danger_ghost"] {{
    background-color: transparent;
    border: 1px solid {t.status_danger_border};
    color: {t.text_secondary};
}}
AppButton[btnVariant="danger_ghost"]:focus {{
    background-color: {t.status_danger_tint};
    border-color: {t.status_danger_border};
}}
AppButton[btnVariant="danger_ghost"]:hover {{
    background-color: {t.status_danger_tint_hover};
    border-color: {t.status_danger};
}}
AppButton[btnVariant="danger_ghost"]:pressed {{
    background-color: {t.status_danger};
    border-color: {t.status_danger};
    color: {t.text_on_accent};
}}

/* Disabled AppButton Overrides */
AppButton[btnVariant]:disabled {{
    background-color: {t.bg_control};
    border-color: {t.border_subtle};
    color: {t.text_disabled};
}}
AppButton[btnVariant="ghost"]:disabled,
AppButton[btnVariant="danger_ghost"]:disabled {{
    background-color: transparent;
    border-color: transparent;
    color: {t.text_disabled};
}}
"""


# endregion


# region Form Valid. Text Roles


def _build_validation_and_text_roles(t: ThemeTokens) -> str:
    return f"""
/* Universal Disabled State Contrast */
QWidget:disabled,
QLabel:disabled,
QLineEdit:disabled,
QComboBox:disabled,
QAbstractSpinBox:disabled,
QPushButton:disabled {{
    color: {t.text_disabled};
}}

/* NOTE: [state="error"] is intentionally omitted for QLineEdit/SpinBox/ComboBox/List/Table inputs
   to avoid excessive red visual noise */

/* Targeted Form State Highlights */
QLineEdit[state="overridden"],
QAbstractSpinBox[state="overridden"],
QComboBox[state="overridden"],
QListWidget[state="overridden"],
QTableWidget[state="overridden"],
AutoResizingTableWidget[state="overridden"] {{
    border: 1.5px solid {t.status_info};
    background-color: {t.status_info_tint};
}}
QAbstractSpinBox[state="overridden"] QLineEdit {{
    background-color: {t.status_info_tint};
}}
QLineEdit[state="highlight"],
QAbstractSpinBox[state="highlight"],
QComboBox[state="highlight"],
QListWidget[state="highlight"],
QTableWidget[state="highlight"],
AutoResizingTableWidget[state="highlight"] {{
    border: 1.5px solid {t.accent};
    background-color: {t.accent_tint};
}}
QAbstractSpinBox[state="highlight"] QLineEdit {{
    background-color: {t.accent_tint};
}}

/* Checkbox Overridden & Error States */
QCheckBox[state="error"] {{
    color: {t.status_danger};
    font-weight: 600;
}}
QCheckBox[state="error"]::indicator {{
    border: 1.5px solid {t.status_danger};
    background-color: {t.status_danger_tint};
}}

QCheckBox[state="overridden"] {{
    color: {t.status_info};
    font-weight: 600;
}}
QCheckBox[state="overridden"]::indicator {{
    border: 1.5px solid {t.status_info};
    background-color: {t.status_info_tint};
}}

/* Semantic Text Roles */
QLabel[textRole="secondary"] {{ color: {t.text_secondary}; }}
QLabel[textRole="muted"]     {{ color: {t.text_muted}; }}
QLabel[textRole="accent"]    {{ color: {t.accent}; }}
QLabel[textRole="success"]   {{ color: {t.status_success}; }}
QLabel[textRole="warning"]   {{ color: {t.status_warning}; }}
QLabel[textRole="danger"]    {{ color: {t.status_danger}; }}
QLabel[textRole="info"]      {{ color: {t.status_info}; }}

QCheckBox[textRole="secondary"] {{ color: {t.text_secondary}; }}
QCheckBox[textRole="muted"]     {{ color: {t.text_muted}; }}
QCheckBox[textRole="accent"]    {{ color: {t.accent}; }}
QCheckBox[textRole="success"]   {{ color: {t.status_success}; }}
QCheckBox[textRole="warning"]   {{ color: {t.status_warning}; }}
QCheckBox[textRole="danger"]    {{ color: {t.status_danger}; }}
QCheckBox[textRole="info"]      {{ color: {t.status_info}; }}
"""


# endregion


# region ObjectName specifics


def _build_app_specific_widgets(t: ThemeTokens) -> str:
    return f"""
/* Sidebar Navigation */
QListWidget#sidebar {{
    background: transparent;
    border: none;
    outline: none;
    padding-top: 8px;
}}
QListWidget#sidebar::item {{
    padding: 10px 14px;
    margin: 4px 12px 8px 0px;
    border-radius: {t.radius_md}px;
    border: 1px solid transparent;
    color: {t.text_primary};
}}
QListWidget#sidebar::item:hover {{
    background-color: {t.bg_subtle_hover};
    color: {t.text_primary};
}}
QListWidget#sidebar::item:selected {{
    background-color: {t.accent_tint_strong};
    border: 1px solid {t.accent};
    color: {t.text_primary};
    font-weight: 600;
}}

/* Main Window Issues Panel & Drawer */
QFrame#issues_panel {{
    background-color: {t.bg_surface};
    border-top: 1px solid {t.border_default};
}}
QListWidget#issues_list {{
    background: transparent;
    border: 1px solid {t.border_subtle};
    border-radius: {t.radius_sm}px;
    outline: none;
}}
QListWidget#issues_list::item {{
    padding: 6px 10px;
    color: {t.status_danger};
    border-bottom: 1px solid {t.border_subtle};
    border-radius: {t.radius_sm}px;
}}
QListWidget#issues_list::item:hover {{
    background-color: {t.status_danger_tint};
    color: {t.text_primary};
}}
QListWidget#issues_list::item:selected {{
    background-color: {t.status_danger_tint};
    color: {t.text_primary};
}}

/* This needs to be ghost type button, and danger ghost needs to be danger_outlined instead, we should also then make error into a property so that it can be switched around easier? idk this doesnt inhereit from other appbutton qss*/
/* Bottom Status Button */
AppButton#status_btn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: {t.radius_sm}px;
    padding: 6px 8px; /* same size as MD */
    text-align: left;
    color: {t.status_success};
}}
AppButton#status_btn:hover {{
    background-color: {t.status_success_tint};
    border-color: {t.status_success_tint};
}}
AppButton#status_btn:pressed {{
    background-color: {t.status_success_border};
    border-color: {t.status_success_border};
}}
AppButton#status_btn[state="error"] {{
    color: {t.status_danger};
    font-weight: 600;
}}
AppButton#status_btn[state="error"]:hover {{
    background-color: {t.status_danger_tint};
    border-color: {t.status_danger_tint};
}}
AppButton#status_btn[state="error"]:pressed {{
    background-color: {t.status_danger_tint_hover};
}}

/* Launch Dialog Command Text Box & Dialog Tips */
QTextEdit#cmd_edit, AutoResizingTextEdit#cmd_edit {{
    background-color: {t.bg_surface};
    border: 1px solid {t.border_default};
    border-radius: {t.radius_sm}px;
    padding: 4px 6px;
    color: {t.text_primary};
}}
QTextEdit#cmd_edit:focus, AutoResizingTextEdit#cmd_edit:focus {{
    border-color: {t.accent};
}}
QLabel#dialog_tip {{
    color: {t.text_secondary};
}}
"""


# endregion

# region Master Compiler


def render_surgical_stylesheet(t: ThemeTokens) -> str:
    """Combine all modular styling blocks into the final application QSS."""
    return "\n".join(
        [
            _build_dividers_and_splitters(t),
            _build_scrollbars(t),
            _build_cards(t),
            _build_buttons(t),
            _build_validation_and_text_roles(t),
            _build_app_specific_widgets(t),
        ]
    )


# endregion
