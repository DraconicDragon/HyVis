"""
preferences_dialog.py — Desktop preferences dialog for persistent GUI settings.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from hyvis.gui.base_widgets import AppButton, Divider, SmoothScrollArea
from hyvis.gui.settings import (
    GuiSettings,
    MediaScalingMode,
    StartupBehavior,
    get_gui_settings,
    save_gui_settings,
)
from hyvis.gui.theme import ACCENT_PRESETS, BUILTIN_THEMES, AppIcon, ButtonSize, theme_manager
from hyvis.gui.widgets import PathPickerWidget, SectionCard


def _make_swatch_icon(hex_color: str) -> QIcon:
    """Create a color swatch icon with a subtle border."""
    pix = QPixmap(14, 14)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setPen(QColor(0, 0, 0, 90))
    painter.setBrush(QColor(hex_color))
    painter.drawRoundedRect(0, 0, 14, 14, 2, 2)
    painter.end()
    return QIcon(pix)


class PreferencesDialog(QDialog):
    """Modal preferences configuration dialog."""

    def __init__(self, settings: GuiSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings: GuiSettings = settings or get_gui_settings()

        # Snapshot active appearance for live-preview rollback on Cancel/Esc
        self._initial_theme: str = theme_manager.active_preset_id
        self._initial_accent: str | None = theme_manager.active_accent_hex
        self._selected_accent: str | None = self._initial_accent
        self._last_custom_hex: str | None = (
            self._initial_accent
            if (
                self._initial_accent
                and self._initial_accent.lower() not in {v.lower() for v in ACCENT_PRESETS.values()}
            )
            else None
        )

        self.setWindowTitle("Preferences")
        self.resize(0, 580)
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        self._setup_ui()
        self._load_from_settings()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = SmoothScrollArea(self, scroll_margin=(8, 4))
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        scroll_container = QWidget(self)
        scroll_layout = QVBoxLayout(scroll_container)
        scroll_layout.setContentsMargins(12, 0, 8, 0)
        scroll_layout.setSpacing(0)
        scroll_layout.addWidget(scroll)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(12)

        # region Startup & Presets
        self.startup_card = SectionCard("Startup & Loading", parent=container)
        startup_layout = QFormLayout()
        startup_layout.setSpacing(8)

        self.startup_combo = QComboBox(container)
        self.startup_combo.addItem("Built-in Default Template", StartupBehavior.TEMPLATE)
        self.startup_combo.addItem("Restore Where I Left Off (Last Session)", StartupBehavior.LAST_SESSION)
        self.startup_combo.addItem("Custom Configuration Preset", StartupBehavior.CUSTOM_PRESET)
        self.startup_combo.currentIndexChanged.connect(self._on_startup_behavior_changed)
        startup_layout.addRow("Startup Behavior:", self.startup_combo)

        self.preset_path_picker = PathPickerWidget(
            mode="open_file",
            dialog_title="Select Default Preset Configuration",
            file_filter="TOML Files (*.toml);;All Files (*)",
            empty_display="No default preset selected",
            parent=container,
        )
        self.preset_path_picker.setPlaceholderText("Path to default .toml configuration...")
        startup_layout.addRow("Default Preset:", self.preset_path_picker)

        self.auto_connect_chk = QCheckBox("Automatically connect to Hydrus when credentials exist", container)
        startup_layout.addRow("", self.auto_connect_chk)

        self.startup_card.setContentLayout(startup_layout)
        layout.addWidget(self.startup_card)

        # region Launch / Preflight
        self.launch_card = SectionCard("Launch / Preflight", parent=container)
        launch_layout = QFormLayout()
        launch_layout.setSpacing(8)

        self.auto_fetch_metadata_chk = QCheckBox("Auto-fetch file metadata before launch (preflight)", container)
        self.auto_fetch_metadata_chk.setToolTip(
            "When enabled, opening the Launch dialog automatically queries Hydrus for matching file counts, "
            "rejected MIME counts, and preview page status.\n\n"
            "When disabled, the automatic query process will not run. "
            "A button will show with which you can manually start the process."
        )
        launch_layout.addRow("", self.auto_fetch_metadata_chk)

        self.backup_reminder_chk = QCheckBox("Remind to backup Hydrus database before launching", container)
        launch_layout.addRow("", self.backup_reminder_chk)

        self.launch_card.setContentLayout(launch_layout)
        layout.addWidget(self.launch_card)

        # region Thresh, Precision
        self.spinbox_card = SectionCard("Threshold Precision & Increments", parent=container)
        spin_layout = QFormLayout()
        spin_layout.setSpacing(8)

        self.decimals_spin = QSpinBox(container)
        self.decimals_spin.setRange(2, 6)
        self.decimals_spin.setValue(2)
        self.decimals_spin.setToolTip("Decimal places displayed on threshold inputs (e.g. 2 = 0.00).")
        self.decimals_spin.valueChanged.connect(self._on_decimals_changed)
        spin_layout.addRow("Decimal Precision:", self.decimals_spin)

        self.step_spin = QDoubleSpinBox(container)
        self.step_spin.setRange(0.0001, 0.5)
        self.step_spin.setDecimals(2)
        self.step_spin.setSingleStep(0.01)
        self.step_spin.setValue(0.01)
        self.step_spin.setToolTip("Step increment when adjusting threshold values with arrow buttons.")
        spin_layout.addRow("Step Increment:", self.step_spin)

        self.spinbox_card.setContentLayout(spin_layout)
        layout.addWidget(self.spinbox_card)

        # region Appearance / Theme
        self.appearance_card = SectionCard("Appearance", parent=container)
        appearance_layout = QFormLayout()
        appearance_layout.setSpacing(8)

        self.theme_combo = QComboBox(container)
        for theme_id, preset in BUILTIN_THEMES.items():
            self.theme_combo.addItem(preset.display_name, userData=theme_id)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        appearance_layout.addRow("Theme:", self.theme_combo)

        self.accent_combo = QComboBox(container)
        self.accent_combo.addItem("System Default", userData=None)
        self.accent_combo.addItem("Custom...", userData="custom")
        self.accent_combo.insertSeparator(2)
        for name, hex_val in ACCENT_PRESETS.items():
            self.accent_combo.addItem(_make_swatch_icon(hex_val), name, userData=hex_val)
        self.accent_combo.activated.connect(self._on_accent_activated)
        appearance_layout.addRow("Accent Color:", self.accent_combo)

        self.appearance_card.setContentLayout(appearance_layout)
        layout.addWidget(self.appearance_card)

        # region Media Viewer
        self.media_card = SectionCard("Media Viewer & Tryout", parent=container)
        media_layout = QFormLayout()
        media_layout.setSpacing(8)

        self.scaling_combo = QComboBox(container)
        self.scaling_combo.addItem("Smooth (Bilinear / Lanczos)", userData=MediaScalingMode.SMOOTH)
        self.scaling_combo.addItem("Nearest Neighbor (Exact Pixels)", userData=MediaScalingMode.NEAREST)
        self.scaling_combo.setToolTip("Default resampling method used when zooming or scaling images and videos in Media Viewer.")
        media_layout.addRow("Default Scaling:", self.scaling_combo)

        self.tryout_mem_notice_chk = QCheckBox("Remind about lingering runtime memory when opening Model Tryout", container)
        self.tryout_mem_notice_chk.setToolTip(
            "Shows a once-per-session reminder when opening Model Tryout that loaded PyTorch / ONNX "
            "libraries remain in GUI memory until HyVis Configurator is closed."
        )
        media_layout.addRow("", self.tryout_mem_notice_chk)

        self.media_card.setContentLayout(media_layout)
        layout.addWidget(self.media_card)

        # region Dev Options
        self.dev_card = SectionCard("Developer", parent=container)
        dev_layout = QFormLayout()
        dev_layout.setSpacing(8)

        self.dev_discard_chk = QCheckBox("Automatically discard unsaved changes (never prompt)", container)
        self.dev_discard_chk.setToolTip(
            "When enabled, closing the application, opening another file, or creating a new config "
            "will immediately discard uncommitted edits without showing the confirmation dialog."
        )
        dev_layout.addRow("", self.dev_discard_chk)

        self.dev_card.setContentLayout(dev_layout)
        layout.addWidget(self.dev_card)

        layout.addStretch(1)
        scroll.setWidget(container)
        root.addWidget(scroll_container, stretch=1)

        # Keep the viewport wide enough for its content so disabling horizontal
        # scrolling does not simply clip the cards at a narrower window size.
        scroll_margins = scroll_layout.contentsMargins()
        scroll_chrome_width = scroll.frameWidth() * 2 + scroll.verticalScrollBar().sizeHint().width()
        minimum_content_width = container.minimumSizeHint().width()
        self.setMinimumWidth(
            max(
                self.minimumWidth(),
                minimum_content_width + scroll_margins.left() + scroll_margins.right() + scroll_chrome_width,
            )
        )

        # Divider separating the preference sections from the action buttons
        divider = Divider(self, QFrame.Shape.HLine)
        root.addWidget(divider)

        # Bottom Action Buttons
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(8, 8, 8, 8)
        btn_row.setSpacing(8)

        self.cancel_btn = AppButton("Cancel", icon=AppIcon.CANCEL, size=ButtonSize.MD, parent=self)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        btn_row.addStretch(1)

        self.save_btn = AppButton("Save Preferences", icon=AppIcon.FILE_SAVE, size=ButtonSize.MD, parent=self)
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save_clicked)
        btn_row.addWidget(self.save_btn)

        root.addLayout(btn_row)

    def _load_from_settings(self) -> None:
        # Startup behavior
        idx = self.startup_combo.findData(self.settings.startup_behavior)
        self.startup_combo.setCurrentIndex(max(idx, 0))

        self.preset_path_picker.setText(self.settings.custom_preset_path or "")
        self.auto_connect_chk.setChecked(self.settings.auto_connect_hydrus)
        self._on_startup_behavior_changed()

        # Launch / Preflight
        self.auto_fetch_metadata_chk.setChecked(self.settings.auto_fetch_launch_metadata)
        self.backup_reminder_chk.setChecked(self.settings.prompt_backup_before_launch)

        # Spinboxes
        self.decimals_spin.setValue(self.settings.spinbox_decimals)
        self.step_spin.setValue(self.settings.spinbox_step)

        # Appearance
        self._sync_appearance_combos(self._initial_theme, self._initial_accent)

        # Media Viewer
        sc_idx = self.scaling_combo.findData(self.settings.media_viewer_scaling)
        self.scaling_combo.setCurrentIndex(max(sc_idx, 0))
        self.tryout_mem_notice_chk.setChecked(self.settings.show_tryout_memory_notice)

        # Developer
        self.dev_discard_chk.setChecked(self.settings.dev_auto_discard_unsaved)

    def _sync_appearance_combos(self, theme_id: str, accent_hex: str | None) -> None:
        self.theme_combo.blockSignals(True)
        t_idx = self.theme_combo.findData(theme_id)
        self.theme_combo.setCurrentIndex(max(t_idx, 0))
        self.theme_combo.blockSignals(False)

        self.accent_combo.blockSignals(True)
        if not accent_hex:
            self.accent_combo.setItemText(1, "Custom...")
            self.accent_combo.setItemIcon(1, QIcon())
            self.accent_combo.setCurrentIndex(0)
        else:
            match_idx = -1
            for i in range(3, self.accent_combo.count()):
                item_hex = self.accent_combo.itemData(i)
                if isinstance(item_hex, str) and item_hex.lower() == accent_hex.lower():
                    match_idx = i
                    break

            if match_idx >= 0:
                self.accent_combo.setItemText(1, "Custom...")
                self.accent_combo.setItemIcon(1, QIcon())
                self.accent_combo.setCurrentIndex(match_idx)
            else:
                self._last_custom_hex = accent_hex
                self.accent_combo.setItemText(1, f"Custom ({accent_hex})...")
                self.accent_combo.setItemIcon(1, _make_swatch_icon(accent_hex))
                self.accent_combo.setCurrentIndex(1)
        self.accent_combo.blockSignals(False)

    def _on_theme_changed(self) -> None:
        theme_id = str(self.theme_combo.currentData() or "system")
        theme_manager.set_theme(theme_id)

    def _on_accent_activated(self, index: int) -> None:
        val = self.accent_combo.itemData(index)

        if val == "custom":
            initial = (
                QColor(self._last_custom_hex or self._selected_accent)
                if (self._last_custom_hex or self._selected_accent)
                else QColor()
            )
            color = QColorDialog.getColor(initial=initial, parent=self, title="Select Custom Accent Color")

            if color.isValid():
                hex_val = color.name()
                self._last_custom_hex = hex_val
                self._selected_accent = hex_val
                self.accent_combo.setItemText(1, f"Custom ({hex_val})...")
                self.accent_combo.setItemIcon(1, _make_swatch_icon(hex_val))
                theme_manager.set_accent(hex_val)
            else:
                # Cancelled picker: revert dropdown to currently active accent
                self._sync_appearance_combos(
                    str(self.theme_combo.currentData() or "system"),
                    self._selected_accent,
                )
        else:
            self._selected_accent = str(val) if val else None
            if self._last_custom_hex:
                self.accent_combo.setItemText(1, "Custom...")
                self.accent_combo.setItemIcon(1, QIcon())
            theme_manager.set_accent(self._selected_accent)

    def reject(self) -> None:
        """Revert any live-previewed appearance changes when cancelling Preferences."""
        theme_manager.set_theme_and_accent(self._initial_theme, self._initial_accent)
        super().reject()

    def _on_startup_behavior_changed(self) -> None:
        behavior = self.startup_combo.currentData()
        is_custom = behavior == StartupBehavior.CUSTOM_PRESET
        self.preset_path_picker.setEnabled(is_custom)

    def _on_decimals_changed(self, decimals: int) -> None:
        """Keep step increment decimal resolution and minimum value synchronized without jagged residuals."""
        min_step = 10 ** (-decimals)
        self.step_spin.setDecimals(decimals)
        self.step_spin.setMinimum(min_step)
        self.step_spin.setSingleStep(min_step)
        if self.step_spin.value() < min_step:
            self.step_spin.setValue(min_step)

    def _on_save_clicked(self) -> None:
        behavior = self.startup_combo.currentData() or StartupBehavior.TEMPLATE
        self.settings.startup_behavior = behavior
        self.settings.custom_preset_path = self.preset_path_picker.text().strip() or None
        self.settings.auto_connect_hydrus = self.auto_connect_chk.isChecked()

        self.settings.auto_fetch_launch_metadata = self.auto_fetch_metadata_chk.isChecked()
        self.settings.prompt_backup_before_launch = self.backup_reminder_chk.isChecked()

        self.settings.theme = str(self.theme_combo.currentData() or "system")
        self.settings.accent_color = self._selected_accent

        self.settings.spinbox_decimals = self.decimals_spin.value()
        self.settings.spinbox_step = float(self.step_spin.value())
        self.settings.media_viewer_scaling = self.scaling_combo.currentData() or MediaScalingMode.SMOOTH
        self.settings.show_tryout_memory_notice = self.tryout_mem_notice_chk.isChecked()

        self.settings.dev_auto_discard_unsaved = self.dev_discard_chk.isChecked()

        save_gui_settings(self.settings)
        self.accept()
