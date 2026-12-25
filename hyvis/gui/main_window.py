"""
main_window.py — Modern sidebar-driven desktop interface for HyVis.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from hyvis.cli import get_version
from hyvis.config import (
    AppConfig,
    DatabaseConfig,
    HydrusConfig,
    HyvisConfig,
    ModelConfig,
    OutputFilterConfig,
    VideoConfig,
)
from hyvis.gui.base_widgets import AppButton, CopyButton, Divider, SmoothScrollArea, install_smooth_scroll
from hyvis.gui.devtools import DevToolsStrip
from hyvis.gui.dialogs import (
    AboutDialog,
    AppMessageDialog,
    LaunchDialog,
    MessageButton,
    MessageIcon,
    PreferencesDialog,
    UnsavedChangesAction,
    UnsavedChangesDialog,
    prompt_unsaved_changes,
)
from hyvis.gui.launcher import format_cli_command_str
from hyvis.gui.pages import AppDbPage, BaseConfigPage, FiltersPage, HydrusPage, ModelsPage, VideoPage
from hyvis.gui.settings import (
    GuiSettings,
    delete_session_tmp,
    get_gui_settings,
    get_session_tmp_path,
    has_session_tmp,
    save_gui_settings,
    save_session_tmp,
)
from hyvis.gui.state import _DEFAULT_CONFIG_DICT, ConfigState, ConnectionStatus
from hyvis.gui.theme import (
    AppIcon,
    ButtonSize,
    ButtonVariant,
    ThemeProperty,
    ThemeSubscriberMixin,
    WidgetState,
    make_icon,
)
from hyvis.gui.tools import ModelTryoutDialog


class PageIndex(IntEnum):
    """Sidebar / QStackedWidget page indices in pipeline execution order."""

    HYDRUS = 0
    VIDEO = 1
    MODELS = 2
    FILTERS = 3
    APP_DB = 4


@dataclass(frozen=True)
class ValidationIssue:
    message: str
    page_index: PageIndex
    section_title: str
    field_name: str | None = None
    model_index: int | None = None


_SIMPLE_ERROR_SECTIONS: dict[str, tuple[PageIndex, str, type[Any]]] = {
    "hydrus": (PageIndex.HYDRUS, "Hydrus", HydrusConfig),
    "video": (PageIndex.VIDEO, "Video & Animation", VideoConfig),
    "output_filter": (PageIndex.FILTERS, "Output Filter", OutputFilterConfig),
    "database": (PageIndex.APP_DB, "Database & App", DatabaseConfig),
    "hyvis": (PageIndex.APP_DB, "Database & App", HyvisConfig),
}


def _format_field_msg(model_cls: type[Any], field_name: str, msg: str) -> str:
    field_info = model_cls.model_fields.get(field_name)
    title = field_info.title if field_info and field_info.title else field_name
    return f"{title}: {msg}"


def _parse_pydantic_error(err: Mapping[str, Any]) -> ValidationIssue:
    loc = err.get("loc", ())
    msg = err.get("msg", "Invalid value")

    top_section = str(loc[0]) if loc else ""
    page_idx: PageIndex = PageIndex.HYDRUS
    section_title = "General"
    field_name: str | None = None
    model_idx: int | None = None

    if top_section in _SIMPLE_ERROR_SECTIONS:
        page_idx, section_title, model_cls = _SIMPLE_ERROR_SECTIONS[top_section]
        if len(loc) > 1:
            field_name = str(loc[1])
            msg = _format_field_msg(model_cls, field_name, msg)
        elif top_section == "video" and "min_frames" in msg:
            field_name = "min_frames"

    elif top_section == "inference":
        if len(loc) >= 3 and str(loc[1]) == "models":
            try:
                model_idx = int(loc[2])
            except (ValueError, TypeError):
                model_idx = None

            if len(loc) >= 5 and str(loc[3]) == "output_filter":
                page_idx = PageIndex.FILTERS
                section_title = f"Model #{model_idx + 1} Filter" if model_idx is not None else "Model Filter"
                field_name = str(loc[4])
                msg = _format_field_msg(OutputFilterConfig, field_name, msg)
            else:
                page_idx = PageIndex.MODELS
                section_title = f"Model #{model_idx + 1}" if model_idx is not None else "Inference Models"
                if len(loc) >= 4:
                    field_name = str(loc[3])
                    msg = _format_field_msg(ModelConfig, field_name, msg)
        else:
            page_idx = PageIndex.MODELS
            section_title = "Inference Models"

    return ValidationIssue(
        message=msg,
        page_index=page_idx,
        section_title=section_title,
        field_name=field_name,
        model_index=model_idx,
    )


def _parse_business_rule_issue(rule_err: str) -> ValidationIssue:
    msg = rule_err
    page_idx = PageIndex.HYDRUS
    section_title = "General"
    field_name = None
    model_idx = None

    if rule_err.startswith("[hydrus]"):
        page_idx = PageIndex.HYDRUS
        section_title = "Hydrus"
        msg = rule_err.replace("[hydrus] ", "").strip()
        if "tag_queries" in rule_err:
            field_name = "tag_queries"
        elif "output_tag_services" in rule_err:
            field_name = "output_tag_services"
    elif rule_err.startswith("[output_filter]"):
        page_idx = PageIndex.FILTERS
        section_title = "Output Filter"
        msg = rule_err.replace("[output_filter] ", "").strip()
        if "allowed_categories" in rule_err:
            field_name = "allowed_categories"
    elif rule_err.startswith("[inference.models.") and ".output_filter]" in rule_err:
        page_idx = PageIndex.FILTERS
        try:
            prefix = rule_err[len("[inference.models.") : rule_err.index(".output_filter]")]
            model_idx = int(prefix)
            section_title = f"Model #{model_idx + 1} Filter"
        except Exception:
            section_title = "Model Filter"
        tag_end = rule_err.index("]") + 1
        msg = rule_err[tag_end:].strip()
        if "allowed_categories" in rule_err:
            field_name = "allowed_categories"
    elif rule_err.startswith("[inference]"):
        page_idx = PageIndex.MODELS
        section_title = "Inference Models"
        msg = rule_err.replace("[inference] ", "").strip()

    return ValidationIssue(
        message=msg,
        page_index=page_idx,
        section_title=section_title,
        field_name=field_name,
        model_index=model_idx,
    )


class WindowDragFilter(QObject):
    """
    Event filter that enables native window dragging when clicking empty areas.
    Uses modern Qt startSystemMove() for seamless Wayland/X11/Windows integration.
    """

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
            and isinstance(obj, QWidget)
        ):
            pos = event.position().toPoint()

            if isinstance(obj, QMenuBar) and obj.actionAt(pos):
                return False

            if not isinstance(obj, QMenuBar):
                child = obj.childAt(pos)
                if child is not None and not isinstance(child, QLabel):
                    return False

            # If a menu dropdown is open, dismiss it and consume the click (matches native title bar behavior)
            had_popup = False
            while (popup := QApplication.activePopupWidget()) is not None:
                popup.close()
                had_popup = True

            if had_popup:
                return True

            win = obj.window()
            win_handle = win.windowHandle() if win else None
            if win_handle and win_handle.startSystemMove():
                return True

        return super().eventFilter(obj, event)


class MainWindow(ThemeSubscriberMixin, QMainWindow):
    def __init__(self, state: ConfigState | None = None, *, dev_mode: bool = False) -> None:
        super().__init__()
        self.state = state or ConfigState()
        self.dev_mode = dev_mode
        self.gui_settings: GuiSettings = get_gui_settings()
        self._highlighted_error_widgets: set[QWidget] = set()
        self._flash_states: dict[QWidget, tuple[Any, QTimer]] = {}
        self._manual_connect_requested: bool = False
        self._tryout_dialog: ModelTryoutDialog | None = None
        self._tryout_mem_notice_shown: bool = False
        self._tryout_ever_loaded_model: bool = False

        self.setWindowTitle("HyVis Configurator")
        self.setMinimumSize(540, 374)
        self.resize(1170, 800)

        self._setup_menu_bar()
        self._setup_ui()
        self._setup_signals()

        # Initial theme sync (ThemeSubscriberMixin auto-handles subsequent runtime theme switches)
        self.refresh_theme()

        # Enable native window dragging on menu and top bar
        self._drag_filter = WindowDragFilter(self)
        self.menuBar().installEventFilter(self._drag_filter)
        self.top_bar_widget.installEventFilter(self._drag_filter)

        # Initial synchronization
        self._load_config_to_pages(self.state.config)
        self._update_title()
        self._on_connection_changed(self.state.connection_status, self.state.connection_info)

        # Record startup file in recent history if launched with a file
        if self.state.current_path:
            self._record_recent_file(self.state.current_path)

        # Autosave debouncer (waits 2 seconds after valid typing before saving to .tmp)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(2000)
        self._autosave_timer.timeout.connect(self._perform_autosave)

        # If launched without an explicit file path, check for an uncommitted session to restore
        if not self.state.current_path:
            QTimer.singleShot(50, self._check_session_recovery)

        self.setFocus()

    def _setup_menu_bar(self) -> None:
        menu_bar = self.menuBar()
        self._menu_icon_actions: list[tuple[QAction, AppIcon]] = []

        # --- File Menu ---
        file_menu = menu_bar.addMenu("&File")

        new_action = QAction("&New Config", self)
        new_action.setIconVisibleInMenu(True)
        new_action.setShortcut(QKeySequence.StandardKey.New)
        new_action.triggered.connect(self._on_new_config)
        file_menu.addAction(new_action)
        self._menu_icon_actions.append((new_action, AppIcon.FILE_NEW))

        open_action = QAction("&Open Config...", self)
        open_action.setIconVisibleInMenu(True)
        open_action.setShortcut(QKeySequence.StandardKey.Open)
        open_action.triggered.connect(self._on_open_config)
        file_menu.addAction(open_action)
        self._menu_icon_actions.append((open_action, AppIcon.FILE_OPEN))

        # Dynamic Open Recent submenu
        self.recent_menu = file_menu.addMenu("Open &Recent")
        self.recent_menu.menuAction().setIconVisibleInMenu(True)
        self._menu_icon_actions.append((self.recent_menu.menuAction(), AppIcon.FILE_RECENT))
        self._rebuild_recent_menu()

        file_menu.addSeparator()

        save_action = QAction("&Save", self)
        save_action.setIconVisibleInMenu(True)
        save_action.setShortcut(QKeySequence.StandardKey.Save)
        save_action.triggered.connect(self._on_save_config)
        file_menu.addAction(save_action)
        self._menu_icon_actions.append((save_action, AppIcon.FILE_SAVE))

        save_as_action = QAction("Save &As...", self)
        save_as_action.setIconVisibleInMenu(True)
        save_as_action.setShortcut(QKeySequence.StandardKey.SaveAs)
        save_as_action.triggered.connect(self._on_save_as_config)
        file_menu.addAction(save_as_action)
        self._menu_icon_actions.append((save_as_action, AppIcon.FILE_SAVE_AS))

        file_menu.addSeparator()

        exit_action = QAction("E&xit", self)
        exit_action.setIconVisibleInMenu(True)
        exit_action.setShortcut(QKeySequence.StandardKey.Quit)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)
        self._menu_icon_actions.append((exit_action, AppIcon.EXIT))

        # --- Edit Menu ---
        edit_menu = menu_bar.addMenu("&Edit")

        pref_action = QAction("&Preferences...", self)
        pref_action.setIconVisibleInMenu(True)
        pref_action.setShortcut(QKeySequence.StandardKey.Preferences)
        pref_action.triggered.connect(self._on_preferences)
        edit_menu.addAction(pref_action)
        self._menu_icon_actions.append((pref_action, AppIcon.PREFERENCES))

        # --- Tools Menu ---
        tools_menu = menu_bar.addMenu("&Tools")

        tryout_action = QAction("Model &Tryout...", self)
        tryout_action.triggered.connect(lambda: self._open_tryout_dialog(None))
        tools_menu.addAction(tryout_action)

        # --- Help Menu ---
        help_menu = menu_bar.addMenu("&Help")

        about_action = QAction("About &HyVis", self)
        about_action.setIconVisibleInMenu(True)
        about_action.triggered.connect(self._on_about_hyvis)
        help_menu.addAction(about_action)
        self._menu_icon_actions.append((about_action, AppIcon.ABOUT))

        help_menu.addSeparator()

        about_qt_action = QAction("About &Qt", self)
        about_qt_action.triggered.connect(self._on_about_qt)
        help_menu.addAction(about_qt_action)

    def _setup_ui(self) -> None:
        app_fields = AppConfig.model_fields

        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Top Global Bar (Header & Hydrus Status)
        self.top_bar_widget = QWidget(self)
        top_bar = QHBoxLayout(self.top_bar_widget)
        top_bar.setContentsMargins(12, 8, 8, 8)
        top_bar.setSpacing(10)

        self.app_title_label = QLabel(self.top_bar_widget)
        top_bar.addWidget(self.app_title_label)
        top_bar.addSpacing(8)

        top_divider = Divider(self.top_bar_widget, QFrame.Shape.VLine, thickness=1)
        top_bar.addWidget(top_divider)

        quick_bar = QHBoxLayout()
        quick_bar.setContentsMargins(0, 0, 0, 0)
        quick_bar.setSpacing(1)

        self.save_btn = AppButton(
            "Save",
            icon=AppIcon.FILE_SAVE,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.MD,
            parent=self.top_bar_widget,
        )
        self.save_btn.clicked.connect(self._on_save_config)
        quick_bar.addWidget(self.save_btn)

        self.save_as_btn = AppButton(
            "Save As",
            icon=AppIcon.FILE_SAVE_AS,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.MD,
            parent=self.top_bar_widget,
        )
        self.save_as_btn.setToolTip("Save configuration to a new file (Ctrl+Shift+S)")
        self.save_as_btn.clicked.connect(self._on_save_as_config)
        quick_bar.addWidget(self.save_as_btn)

        top_bar.addLayout(quick_bar)

        top_bar.addStretch()

        self.conn_indicator = QLabel(self.top_bar_widget)
        self.conn_indicator.setToolTip(
            "Hydrus Client API is not connected.\nClick 'Connect' to fetch live tag services and open tabs."
        )
        top_bar.addWidget(self.conn_indicator)

        # Top bar Connect/Refresh button
        self.sync_services_btn = AppButton(
            "Connect",
            icon=AppIcon.CONNECT,
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.MD,
            parent=self.top_bar_widget,
        )
        self.sync_services_btn.setToolTip("Connect to Hydrus Client API and fetch tag services")
        self.sync_services_btn.clicked.connect(self._on_sync_services)
        top_bar.addWidget(self.sync_services_btn)

        root_layout.addWidget(self.top_bar_widget)

        # Divider line
        divider = Divider(self, QFrame.Shape.HLine)
        root_layout.addWidget(divider)

        if self.dev_mode:
            self.devtools = DevToolsStrip(
                open_preferences=self._on_preferences,
                open_about=self._on_about_hyvis,
                open_launch=self._on_launch_terminal,
                open_unsaved_changes=self._on_show_unsaved_changes,
                simulate_crash=self._simulate_crash,
                parent=central,
            )
            root_layout.addWidget(self.devtools)

        # 2. Main Vertical Splitter (Page Body + Issues Drawer)
        self.main_splitter = QSplitter(Qt.Orientation.Vertical, central)
        self.main_splitter.setChildrenCollapsible(False)
        # Body container (Sidebar + Divider + Page Stack)
        body_container = QWidget(self.main_splitter)
        body_layout = QHBoxLayout(body_container)
        body_layout.setContentsMargins(12, 0, 8, 0)
        body_layout.setSpacing(0)

        # Left Sidebar
        self.sidebar = QListWidget(body_container)
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        install_smooth_scroll(self.sidebar)

        self.hydrus_page = HydrusPage(self)
        self.video_page = VideoPage(self)
        self.models_page = ModelsPage(self)
        self.filters_page = FiltersPage(self)
        self.app_db_page = AppDbPage(self)

        page_specs: list[tuple[PageIndex, str | None, str | None, BaseConfigPage]] = [
            (PageIndex.HYDRUS, app_fields["hydrus"].title, app_fields["hydrus"].description, self.hydrus_page),
            (PageIndex.VIDEO, app_fields["video"].title, app_fields["video"].description, self.video_page),
            (PageIndex.MODELS, app_fields["inference"].title, app_fields["inference"].description, self.models_page),
            (
                PageIndex.FILTERS,
                app_fields["output_filter"].title,
                app_fields["output_filter"].description,
                self.filters_page,
            ),
            (
                PageIndex.APP_DB,
                f"{app_fields['database'].title} & App",
                f"{app_fields['database'].description} {app_fields['hyvis'].description}",
                self.app_db_page,
            ),
        ]
        page_specs.sort(key=lambda spec: spec[0])

        for _idx, title, desc, _page in page_specs:
            item = QListWidgetItem(title or "")
            if desc:
                item.setToolTip(desc)
            self.sidebar.addItem(item)

        # Set width based on longest item size + some extra to make it more distinct
        self.sidebar.setFixedWidth(self.sidebar.sizeHintForColumn(0) + 2 * self.sidebar.frameWidth())

        body_layout.addWidget(self.sidebar)

        # Vertical Divider between sidebar and page stack
        v_divider = Divider(body_container, QFrame.Shape.VLine)
        body_layout.addWidget(v_divider)

        # Right Stacked Pages
        self.page_stack = QStackedWidget(body_container)
        self.pages: list[BaseConfigPage] = []
        for _idx, _title, _desc, page in page_specs:
            self.pages.append(page)
            self.page_stack.addWidget(page)

        body_layout.addWidget(self.page_stack, stretch=1)
        self.main_splitter.addWidget(body_container)

        # 3. Resizable Issues Panel (Drawer)
        self.issues_panel = QFrame(self.main_splitter)
        self.issues_panel.setObjectName("issues_panel")
        self.issues_panel.setFrameShape(QFrame.Shape.StyledPanel)
        issues_layout = QVBoxLayout(self.issues_panel)
        issues_layout.setContentsMargins(12, 6, 12, 8)
        issues_layout.setSpacing(6)

        issues_header = QHBoxLayout()
        # Clean, unstyled label
        self.issues_title = QLabel("Issues (0)", self.issues_panel)
        issues_header.addWidget(self.issues_title)
        issues_header.addStretch(1)

        # Issues panel close button
        self.close_issues_btn = AppButton(
            icon=AppIcon.CLOSE,
            variant=ButtonVariant.GHOST,
            size=ButtonSize.SM,
            parent=self.issues_panel,
        )
        self.close_issues_btn.setToolTip("Hide Issues Panel")
        self.close_issues_btn.clicked.connect(lambda: self.issues_panel.setVisible(False))
        issues_header.addWidget(self.close_issues_btn)
        issues_layout.addLayout(issues_header)

        self.issues_list = QListWidget(self.issues_panel)
        self.issues_list.setObjectName("issues_list")
        self.issues_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.issues_list.customContextMenuRequested.connect(self._on_issues_context_menu)
        self.issues_list.itemClicked.connect(self._on_issue_selected)
        issues_layout.addWidget(self.issues_list)

        self.main_splitter.addWidget(self.issues_panel)
        self.issues_panel.setVisible(False)
        self.main_splitter.setStretchFactor(0, 1)
        self.main_splitter.setStretchFactor(1, 0)

        root_layout.addWidget(self.main_splitter, stretch=1)

        # 4. Bottom Action & Status Bar
        bottom_bar_divider = Divider(self, QFrame.Shape.HLine)
        root_layout.addWidget(bottom_bar_divider)

        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(8, 8, 8, 8)
        bottom_bar.setSpacing(8)

        # Bottom Action & Status Bar buttons
        # NOTE: status_btn has exclusive QSS!
        self.status_btn = AppButton(variant=ButtonVariant.GHOST, parent=self)
        self.status_btn.setObjectName("status_btn")
        self.status_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_btn.clicked.connect(self._toggle_issues_panel)
        bottom_bar.addWidget(self.status_btn, stretch=1)

        self.copy_btn = CopyButton(
            "Copy CLI Command",
            self._get_cli_command_to_copy,
            parent=self,
        )
        bottom_bar.addWidget(self.copy_btn)

        self.launch_btn = AppButton(
            "Launch in Terminal...",
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.MD,
            parent=self,
        )
        self.launch_btn.clicked.connect(self._on_launch_terminal)
        bottom_bar.addWidget(self.launch_btn)

        root_layout.addLayout(bottom_bar)
        self.sidebar.setCurrentRow(0)

    def _setup_signals(self) -> None:
        self.sidebar.currentRowChanged.connect(self.page_stack.setCurrentIndex)
        self.state.dirty_changed.connect(lambda _: self._update_title())
        self.state.config_saved.connect(lambda _: self._update_title())
        self.state.config_loaded.connect(self._load_config_to_pages)

        # Hydrus entity sourcing signals
        self.state.services_updated.connect(self._on_services_updated)
        self.state.pages_updated.connect(self._on_pages_updated)
        self.state.connection_changed.connect(self._on_connection_changed)

        self._setup_page_signals()

    def refresh_theme(self) -> None:
        tokens = self.tokens
        self.app_title_label.setText(
            f"<span style='font-size: 24px; font-weight: 650; letter-spacing: 0.5px;'>HyVis</span> "
            f"<span style='color: {tokens.text_secondary}; font-size: 14px; font-weight: 450;'>{get_version()}</span>"
        )
        for action, icon_name in self._menu_icon_actions:
            action.setIcon(make_icon(icon_name, color=tokens.text_primary, color_disabled=tokens.text_disabled))
        self._style_status_button(self.issues_list.count() == 0)
        self._render_connection_indicator(self.state.connection_status, self.state.connection_info)

    def _style_status_button(self, is_valid: bool) -> None:
        state = WidgetState.DEFAULT if is_valid else WidgetState.ERROR
        self.status_btn.setProperty(ThemeProperty.STATE, state)
        style = self.status_btn.style()
        if style:
            style.unpolish(self.status_btn)
            style.polish(self.status_btn)
            self.status_btn.update()

    def _render_connection_indicator(self, status: ConnectionStatus, info: str) -> None:
        tokens = self.tokens
        if status == "connected":
            text, color = f"● {info}", tokens.status_success
        elif status == "connecting":
            text, color = "◌ Connecting...", tokens.status_warning
        elif status == "error":
            text, color = "▲ Connection Failed", tokens.status_danger
        else:
            text, color = "○ Hydrus Offline", tokens.status_warning
        self.conn_indicator.setText(f"<span style='color: {color}; font-weight: 600;'>{text}</span>")

    def _setup_page_signals(self) -> None:
        """Connect cross-page and modification signals for the current page set."""
        self.models_page.request_filter_scope.connect(self._on_request_filter_scope)
        self.models_page.request_tryout.connect(self._open_tryout_dialog)
        self.models_page.changed.connect(lambda: self.filters_page.sync_models(self.models_page._models_data))
        self.filters_page.changed.connect(
            lambda: self.models_page.update_filter_overrides(self.filters_page._models_data)
        )
        self.app_db_page.db_path_picker.textChanged.connect(self.video_page.set_database_path)

        # Universal page modification tracking
        for page in self.pages:
            page.changed.connect(self._on_page_modified)

    def _rebuild_recent_menu(self) -> None:
        """Populate the Open Recent submenu from persistent GUI settings."""
        self.recent_menu.clear()
        recent_paths = [p for p in self.gui_settings.recent_configs if Path(p).is_file()]

        if not recent_paths:
            empty_action = self.recent_menu.addAction("(No recent files)")
            empty_action.setEnabled(False)
            return

        for p_str in recent_paths:
            path = Path(p_str)
            action = self.recent_menu.addAction(f"{path.name}  ({path.parent})")
            action.setData(p_str)
            action.triggered.connect(lambda _, p=p_str: self._on_open_recent_path(p))

        self.recent_menu.addSeparator()
        clear_action = self.recent_menu.addAction("Clear Recent")
        clear_action.triggered.connect(self._on_clear_recent_configs)

    def _on_open_recent_path(self, path_str: str) -> None:
        """Open a configuration path selected from the Open Recent submenu."""
        if self.state.is_dirty and not self._prompt_unsaved_changes(allow_discard=True):
            return

        file_path = Path(path_str)
        if not file_path.is_file():
            AppMessageDialog.warning(
                self,
                "File Not Found",
                f"The file '{file_path.name}' no longer exists at:\n{file_path}",
            )
            self.gui_settings.recent_configs = [p for p in self.gui_settings.recent_configs if p != path_str]
            save_gui_settings(self.gui_settings)
            self._rebuild_recent_menu()
            return

        ok, err = self.state.load_from_file(file_path)
        if ok:
            self._record_recent_file(file_path)
        elif err:
            AppMessageDialog.critical(
                self,
                "Failed to Open Configuration",
                f"Could not read or parse '{file_path.name}':\n\n{err}",
            )

    def _record_recent_file(self, file_path: Path | str) -> None:
        """Record an opened or saved file in recent history and save settings."""
        self.gui_settings.add_recent_config(file_path)
        save_gui_settings(self.gui_settings)
        self._rebuild_recent_menu()

    def _on_clear_recent_configs(self) -> None:
        """Clear the MRU history list and persist the change."""
        self.gui_settings.recent_configs.clear()
        self.gui_settings.last_opened_config = None
        save_gui_settings(self.gui_settings)
        self._rebuild_recent_menu()

    def _on_preferences(self) -> None:
        dialog = PreferencesDialog(self.gui_settings, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.gui_settings = dialog.settings

    def _on_about_hyvis(self) -> None:
        dialog = AboutDialog(self)
        dialog.exec()

    def _on_about_qt(self) -> None:
        QMessageBox.aboutQt(self, "About Qt")

    def _on_show_unsaved_changes(self) -> None:
        dialog = UnsavedChangesDialog(current_path=self.state.current_path, parent=self)
        dialog.exec()

    def _simulate_crash(self) -> None:
        """Persist the editor snapshot and terminate without normal Qt shutdown."""
        if not save_session_tmp(self._gather_config_dict()):
            AppMessageDialog.warning(
                self,
                "Could Not Save Recovery Data",
                "The session recovery file could not be written, so the simulated crash was cancelled.",
            )
            return
        os._exit(1)

    def _load_config_to_pages(self, cfg: AppConfig) -> None:
        """Reset pages to a clean baseline before populating the incoming configuration."""
        default_cfg = AppConfig.model_validate(_DEFAULT_CONFIG_DICT)

        # 1. Baseline Reset across all pages (clears tables, lists, and draft overrides)
        for page in self.pages:
            page.load_config(default_cfg)

        # 2. Populate target configuration
        if self.state.pages:
            self._on_pages_updated(self.state.pages)

        for page in self.pages:
            page.load_config(cfg)

        # 3. Synchronize models across dependent pages
        self.filters_page.sync_models(self.models_page._models_data)

        # 4. Run a full validation pass to instantly highlight Pydantic/Schema errors from lenient loads.
        # We restore the dirty flag immediately so opening a file doesn't instantly mark it as unsaved.
        was_dirty = self.state.is_dirty
        issues = self._run_validation()
        self._update_validation_issues(issues)
        self.state.set_dirty(was_dirty)

    def _gather_config_dict(self) -> dict[str, Any]:
        data = self.state.config.model_dump(mode="json")
        for page in self.pages:
            page.apply_to_dict(data)
        return data

    def _get_live_config_snapshot(self) -> AppConfig:
        from hyvis.config import construct_lenient

        data = self._gather_config_dict()
        try:
            return AppConfig.model_validate(data)
        except ValidationError:
            return construct_lenient(AppConfig, data)

    def _open_tryout_dialog(self, model_index: int | None = None) -> None:
        target_idx = model_index if model_index is not None else max(0, self.models_page._current_index)
        if self._tryout_dialog is not None:
            if model_index is not None:
                self._tryout_dialog.select_model_index(target_idx)
            self._tryout_dialog.raise_()
            self._tryout_dialog.activateWindow()
            return

        if not self.gui_settings.tryout_hf_cache_notice_seen:
            AppMessageDialog.information(
                self,
                "About Downloaded Models",
                "HyVis does not currently provide an in-app option to delete automatically downloaded Hugging Face models.",
                informative_text=(
                    "If you ever want to reclaim disk space manually, you can locate the files using "
                    "'Open Folder' on the Inference Models page. The button is located at the bottom right of the Model Details card.\n\n"
                    "It would be best to consult the web on how to manually delete Hugging Face cached models since those are stored in a slightly awkward way with symlinks."
                ),
            )
            self.gui_settings.tryout_hf_cache_notice_seen = True
            save_gui_settings(self.gui_settings)

        if self.gui_settings.show_tryout_memory_notice and not self._tryout_mem_notice_shown:
            mem_dlg = AppMessageDialog(
                "Model Tryout Memory Note",
                "Loading a model in Tryout keeps PyTorch / ONNX libraries in GUI memory until HyVis Configurator is closed.",
                informative_text=(
                    "Clicking 'Unload' frees model weights, while +-500 MB of driver/runtime memory stays allocated by the GUI process."
                    "If RAM / VRAM is tight when running inference, close HyVis Configurator after launching in terminal."
                ),
                icon=MessageIcon.INFO,
                checkbox_text="Don't show this reminder again",
                parent=self,
            )
            mem_dlg.exec()
            self._tryout_mem_notice_shown = True
            if mem_dlg.is_checked():
                self.gui_settings.show_tryout_memory_notice = False
                save_gui_settings(self.gui_settings)

        dlg = ModelTryoutDialog(
            config_provider=self._get_live_config_snapshot,
            initial_model_index=target_idx,
            parent=self,
        )
        self._tryout_dialog = dlg
        dlg.tryout_widget.model_loaded.connect(lambda: setattr(self, "_tryout_ever_loaded_model", True))
        dlg.finished.connect(lambda _res: setattr(self, "_tryout_dialog", None))
        dlg.show()

    def _on_request_filter_scope(self, model_index: int) -> None:
        """Navigate to the Output & Filters page and select the requested model scope."""
        self.sidebar.setCurrentRow(PageIndex.FILTERS)
        self.filters_page.set_scope_by_model_index(model_index)

    def _toggle_issues_panel(self) -> None:
        """Toggle the visibility of the issues drawer."""
        is_visible = self.issues_panel.isVisible()
        self.issues_panel.setVisible(not is_visible)
        if not is_visible:
            sizes = self.main_splitter.sizes()
            total = sum(sizes)
            self.main_splitter.setSizes([max(total - 140, 200), 140])

    def _on_page_modified(self) -> None:
        issues = self._run_validation()
        self._update_validation_issues(issues)

        if self._tryout_dialog is not None:
            self._tryout_dialog.notify_config_changed()

        # Debounced autosave to session.tmp.toml strictly when valid and dirty
        if self.state.is_dirty:
            if len(issues) == 0:
                self._autosave_timer.start()
            else:
                self._autosave_timer.stop()
        else:
            self._autosave_timer.stop()

    def _perform_autosave(self) -> None:
        """Write current valid uncommitted GUI state to the session scratchpad."""
        if self.state.is_dirty:
            data = self._gather_config_dict()
            save_session_tmp(data)

    def _run_validation(self) -> list[ValidationIssue]:
        from hyvis.config import construct_lenient

        issues: list[ValidationIssue] = []
        data = self._gather_config_dict()
        cfg_for_business_rules: AppConfig | None = None

        # 1. Pydantic schema validation
        try:
            cfg_for_business_rules = AppConfig.model_validate(data)
            self.state.update_config(cfg_for_business_rules)
        except ValidationError as exc:
            self.state.set_dirty(True)
            for err in exc.errors():
                issues.append(_parse_pydantic_error(err))

            # Build a lenient config so we can STILL check business rules
            # against the user's current WIP data even if schema validation failed!
            cfg_for_business_rules = construct_lenient(AppConfig, data)
        except Exception as exc:
            self.state.set_dirty(True)
            issues.append(ValidationIssue(message=str(exc), page_index=PageIndex.HYDRUS, section_title="Configuration"))

        # 2. Business rules validation (runs on valid model or lenient fallback)
        if cfg_for_business_rules is not None:
            for err_str in cfg_for_business_rules.hyvis_validate():
                b_issue = _parse_business_rule_issue(err_str)
                # Deduplicate if already reported
                if not any(i.message == b_issue.message for i in issues):
                    issues.append(b_issue)

        return issues

    def _update_validation_issues(self, issues: list[ValidationIssue]) -> None:
        self.issues_list.clear()
        count = len(issues)
        self.issues_title.setText(f"Issues ({count})")

        # 1. Clear previous error highlights and cancel active link flashes on them
        from hyvis.gui.schema_binding import set_widget_override_state

        for w in self._highlighted_error_widgets:
            flash = self._flash_states.pop(w, None)
            if flash is not None:
                flash[1].stop()
                flash[1].deleteLater()
            set_widget_override_state(w, is_overridden=False, is_error=False)
        self._highlighted_error_widgets.clear()

        # 2. Update status button and panel
        if count == 0:
            self.status_btn.setText("● Configuration Valid")
            self._style_status_button(is_valid=True)
            self.status_btn.setToolTip("No validation issues found")
            self.launch_btn.setEnabled(True)
            self.issues_panel.setVisible(False)
        else:
            self.status_btn.setText(f"▲ {count} Issue{'s' if count != 1 else ''} Found  (Click to view)")
            self._style_status_button(is_valid=False)
            self.status_btn.setToolTip(f"{count} validation issues blocking launch. Click to toggle panel.")
            self.launch_btn.setEnabled(False)
            # self.issues_panel.setVisible(True)  # Auto-expand drawer on issues detected

            for issue in issues:
                item = QListWidgetItem(f"▲ [{issue.section_title}] {issue.message}")
                item.setData(Qt.ItemDataRole.UserRole, issue)
                item.setToolTip(f"Click to navigate to {issue.section_title}")
                self.issues_list.addItem(item)

                # 3. Real-time red error highlight on the source widget
                if issue.field_name and 0 <= issue.page_index < len(self.pages):
                    target_page = self.pages[issue.page_index]

                    # For FiltersPage, only highlight if the issue matches the actively displayed scope
                    if isinstance(target_page, FiltersPage):
                        active_model_idx = target_page._current_scope - 1 if target_page._current_scope > 0 else None
                        if issue.model_index != active_model_idx:
                            continue

                    w = target_page.findChild(QWidget, issue.field_name)
                    if w:
                        flash = self._flash_states.pop(w, None)
                        if flash is not None:
                            flash[1].stop()
                            flash[1].deleteLater()
                        set_widget_override_state(w, is_overridden=False, is_error=True)
                        self._highlighted_error_widgets.add(w)

    def navigate_to_setting(self, target_ref: str) -> None:
        """Navigate to a 'section.field_name' setting, smooth-scroll to it, and flash an accent highlight."""
        section, sep, field_name = target_ref.partition(".")
        if not sep or not field_name or section not in _SIMPLE_ERROR_SECTIONS:
            return
        page_idx, _title, _cls = _SIMPLE_ERROR_SECTIONS[section]
        same_page = self.sidebar.currentRow() == page_idx
        if not same_page:
            self.sidebar.setCurrentRow(page_idx)
        target_page = self.pages[page_idx]
        widget = target_page.findChild(QWidget, field_name)
        if widget is None:
            return

        def _reveal() -> None:
            self._scroll_to_widget(target_page, widget)
            self._flash_widget_highlight(widget)

        if same_page:
            _reveal()
        else:
            QTimer.singleShot(0, _reveal)

    def _scroll_to_widget(self, page: QWidget, widget: QWidget, margin: int = 36) -> None:
        scroll = page.findChild(SmoothScrollArea)
        if scroll is not None:
            scroll.smooth_scroll_to_widget(widget, margin=margin)
            return
        fallback = page.findChild(QScrollArea)
        if fallback is not None:
            fallback.ensureWidgetVisible(widget, 50, margin)

    def _flash_widget_highlight(self, widget: QWidget, duration_ms: int = 1400) -> None:
        """Temporarily set WidgetState.HIGHLIGHT, then restore the widget's prior state."""
        existing = self._flash_states.get(widget)
        if existing is not None:
            orig_state, old_timer = existing
            old_timer.stop()
            old_timer.deleteLater()
        else:
            orig_state = widget.property(ThemeProperty.STATE)

        widget.setProperty(ThemeProperty.STATE, WidgetState.HIGHLIGHT)
        style = widget.style()
        if style:
            style.unpolish(widget)
            style.polish(widget)
            widget.update()

        timer = QTimer(self)
        timer.setSingleShot(True)

        def _restore() -> None:
            saved = self._flash_states.pop(widget, None)
            if saved is None:
                return
            restore_state = saved[0] if saved[0] is not None else WidgetState.DEFAULT
            try:
                widget.setProperty(ThemeProperty.STATE, restore_state)
                w_style = widget.style()
                if w_style:
                    w_style.unpolish(widget)
                    w_style.polish(widget)
                    widget.update()
            except RuntimeError:
                pass
            timer.deleteLater()

        self._flash_states[widget] = (orig_state, timer)
        timer.timeout.connect(_restore)
        timer.start(duration_ms)

    def _on_issue_selected(self, item: QListWidgetItem) -> None:
        issue: ValidationIssue | None = item.data(Qt.ItemDataRole.UserRole)
        if not issue:
            return

        if not (0 <= issue.page_index < len(self.pages)):
            return

        # 1. Switch to target page
        same_page = self.sidebar.currentRow() == issue.page_index
        if not same_page:
            self.sidebar.setCurrentRow(issue.page_index)

        # 2. Scope navigation
        scope_changed = False
        if issue.page_index == PageIndex.FILTERS:
            target_scope = issue.model_index + 1 if issue.model_index is not None else 0
            if self.filters_page.scope_combo.currentIndex() != target_scope:
                scope_changed = True
                if issue.model_index is not None:
                    self.filters_page.set_scope_by_model_index(issue.model_index)
                else:
                    self.filters_page.scope_combo.setCurrentIndex(0)
        elif (
            issue.page_index == PageIndex.MODELS
            and issue.model_index is not None
            and self.models_page.model_list.currentRow() != issue.model_index
        ):
            scope_changed = True
            self.models_page.model_list.setCurrentRow(issue.model_index)

        # 3. Focus & smooth-scroll to widget
        if issue.field_name:
            target_page = self.pages[issue.page_index]
            widget = target_page.findChild(QWidget, issue.field_name)
            if widget:

                def _reveal() -> None:
                    widget.setFocus()
                    self._scroll_to_widget(target_page, widget, margin=50)

                if same_page and not scope_changed:
                    _reveal()
                else:
                    QTimer.singleShot(0, _reveal)

    def _on_issues_context_menu(self, pos: QPoint) -> None:
        """Display right-click context menu to copy issue details."""
        item = self.issues_list.itemAt(pos)
        if not item:
            return

        issue: ValidationIssue | None = item.data(Qt.ItemDataRole.UserRole)
        if not issue:
            return

        menu = QMenu(self)
        copy_msg_action = menu.addAction("Copy Message")

        action = menu.exec_(self.issues_list.mapToGlobal(pos))
        if action == copy_msg_action:
            clean_text = item.text().lstrip("▲ ").strip()
            QApplication.clipboard().setText(clean_text)

    def _on_sync_services(self) -> None:
        """Trigger connection query to Hydrus using active credentials from the page."""
        url = self.hydrus_page.api_url_edit.text().strip()
        key = self.hydrus_page.api_key_edit.text().strip()

        if not url or not key:
            AppMessageDialog.warning(
                self,
                "Missing Credentials",
                "Please enter a valid Hydrus API URL and API Key on the Hydrus page before connecting.",
            )
            return

        self._manual_connect_requested = True
        self.state.sync_hydrus_services(api_url=url, api_key=key)

    def _on_services_updated(self, all_tags: dict[str, str], writable_tags: dict[str, str]) -> None:
        """Propagate updated tag services to dependent pages."""
        self.hydrus_page.update_services(all_tags, writable_tags)
        self.models_page.update_services(all_tags, writable_tags)

    def _on_pages_updated(self, pages: list[dict[str, Any]]) -> None:
        """Propagate open Hydrus media pages to the page queries editor."""
        self.hydrus_page.update_pages(pages)

    def _on_connection_changed(self, status: ConnectionStatus, info: str) -> None:
        """Update top-bar status badge and button state based on connection health."""
        self._render_connection_indicator(status, info)
        if status == "connected":
            self._manual_connect_requested = False
            url = self.hydrus_page.api_url_edit.text().strip()
            self.conn_indicator.setToolTip(
                f"Connected to {info} at {url}.\nClick 'Refresh' to re-sync tag services and open tabs."
            )
            self.sync_services_btn.setText("Refresh")
            self.sync_services_btn.set_icon(AppIcon.REFRESH)
            self.sync_services_btn.setToolTip("Re-sync available tag services and open media tabs from Hydrus")
            self.sync_services_btn.setEnabled(True)

        elif status == "connecting":
            self.conn_indicator.setToolTip("Attempting to reach Hydrus Client API...")
            self.sync_services_btn.setText("Connecting...")
            self.sync_services_btn.set_icon(AppIcon.REFRESH)
            self.sync_services_btn.setToolTip("Connection attempt in progress")
            self.sync_services_btn.setEnabled(False)

        elif status == "error":
            was_manual = self._manual_connect_requested
            self._manual_connect_requested = False

            self.conn_indicator.setToolTip(
                f"Hydrus connection failed:\n{info}\n\nClick 'Retry' to attempt reconnection."
            )
            self.sync_services_btn.setText("Retry")
            self.sync_services_btn.set_icon(AppIcon.REFRESH)
            self.sync_services_btn.setToolTip("Retry connection to Hydrus Client API")
            self.sync_services_btn.setEnabled(True)

            # Only show modal error dialog if user explicitly clicked Connect/Retry
            if was_manual:
                AppMessageDialog.warning(
                    self,
                    "Hydrus Connection Failed",
                    "Could not connect to the Hydrus Client API.",
                    informative_text=(
                        "Suggestions:\n"
                        "  • Verify that your Hydrus client is running.\n"
                        "  • Check that the Client API is enabled (services -> manage services -> client api).\n"
                        "  • Verify the API URL and port match your Hydrus settings.\n"
                        "  • Ensure your API key is authorized with read and write permissions."
                    ),
                    detailed_text=info,
                )

        else:  # offline
            self._manual_connect_requested = False
            self.conn_indicator.setToolTip(
                "Hydrus Client API is not connected.\nClick 'Connect' to fetch live tag services and open tabs."
            )
            self.sync_services_btn.setText("Connect")
            self.sync_services_btn.set_icon(AppIcon.CONNECT)
            self.sync_services_btn.setToolTip("Connect to Hydrus Client API and fetch tag services")
            self.sync_services_btn.setEnabled(True)

    def _update_title(self) -> None:
        path = self.state.current_path
        path_str = path.name if path else "Untitled Config"
        dirty_str = " *" if self.state.is_dirty else ""
        self.setWindowTitle(f"HyVis Configurator — {path_str}{dirty_str}")

        self.save_btn.setEnabled(self.state.is_dirty)
        if not self.state.is_dirty:
            self.save_btn.setToolTip("No unsaved changes")
        elif path is not None:
            self.save_btn.setToolTip(f"Save {path.name} (Ctrl+S)")
        else:
            self.save_btn.setToolTip("Save configuration (Ctrl+S)")

    def _on_new_config(self) -> None:
        if self.state.is_dirty and not self._prompt_unsaved_changes(allow_discard=True):
            return
        self._autosave_timer.stop()
        delete_session_tmp()
        self.state.new_config()

    def _on_open_config(self) -> None:
        if self.state.is_dirty and not self._prompt_unsaved_changes(allow_discard=True):
            return

        file_path, _ = QFileDialog.getOpenFileName(
            self, "Open HyVis TOML Configuration", "", "TOML Files (*.toml);;All Files (*)"
        )
        if file_path:
            ok, err = self.state.load_from_file(file_path)
            if ok:
                self._record_recent_file(file_path)
            elif err:
                AppMessageDialog.critical(
                    self,
                    "Failed to Open Configuration",
                    f"Could not read or parse '{Path(file_path).name}':\n\n{err}",
                )

    def _on_save_config(self) -> bool:
        if self.state.current_path is None:
            return self._on_save_as_config()

        data = self._gather_config_dict()
        try:
            validated = AppConfig.model_validate(data)
            self.state.update_config(validated)
        except Exception:
            # Allow saving premature / work-in-progress TOMLs without validation hard-blocking
            pass

        try:
            saved = self.state.save_to_file(raw_data=data)
            if saved:
                self._autosave_timer.stop()
                delete_session_tmp()
                if self.state.current_path:
                    self._record_recent_file(self.state.current_path)
            return saved
        except Exception as exc:
            self._show_save_error(exc)
            return False

    def _on_save_as_config(self) -> bool:
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Save HyVis TOML Configuration", "config.toml", "TOML Files (*.toml);;All Files (*)"
        )
        if not file_path:
            return False

        data = self._gather_config_dict()
        try:
            validated = AppConfig.model_validate(data)
            self.state.update_config(validated)
        except Exception:
            pass

        try:
            saved = self.state.save_to_file(path=file_path, raw_data=data)
            if saved:
                self._autosave_timer.stop()
                delete_session_tmp()
                self._record_recent_file(file_path)
            return saved
        except Exception as exc:
            self._show_save_error(exc)
            return False

    def _show_save_error(self, exc: Exception) -> None:
        AppMessageDialog.critical(
            self,
            "Failed to Save Configuration",
            "An error occurred while serializing or saving the configuration file.",
            detailed_text=str(exc),
        )

    def _prompt_unsaved_changes(
        self,
        *,
        allow_discard: bool = True,
        message: str | None = None,
    ) -> bool:
        """
        Unified prompt when unsaved changes exist.
        Returns True if the caller should proceed, False if cancelled or save aborted.
        """
        # Dev: immediately discard and proceed without prompting
        if self.gui_settings.dev_auto_discard_unsaved and allow_discard:
            self._autosave_timer.stop()
            delete_session_tmp()
            return True

        action = prompt_unsaved_changes(
            parent=self,
            current_path=self.state.current_path,
            allow_discard=allow_discard,
            message=message,
        )

        if action == UnsavedChangesAction.SAVE:
            return self._on_save_config()
        if action == UnsavedChangesAction.SAVE_AS:
            return self._on_save_as_config()
        if action == UnsavedChangesAction.DISCARD:
            self._autosave_timer.stop()
            delete_session_tmp()
            return True
        return False

    def _check_session_recovery(self) -> None:
        """Prompt to restore an uncommitted session if session.tmp.toml is found."""
        if not has_session_tmp():
            return

        tmp_path = get_session_tmp_path()
        dlg = AppMessageDialog(
            "Restore Unsaved Session",
            "HyVis found an unsaved session from a previous run.",
            informative_text="Would you like to restore where you left off, or discard those changes?",
            icon=MessageIcon.QUESTION,
            buttons=[
                MessageButton(
                    "discard",
                    "Discard",
                    icon=AppIcon.DELETE,
                    variant=ButtonVariant.DANGER_GHOST,
                    align_left=True,
                ),
                MessageButton(
                    "restore",
                    "Restore Session",
                    icon=AppIcon.CHECK,
                    variant=ButtonVariant.PRIMARY,
                    default=True,
                ),
            ],
            cancel_id="discard",
            parent=self,
        )
        dlg.exec()

        if dlg.clicked_id == "restore":
            ok, err = self.state.load_from_file(tmp_path)
            if ok:
                # Re-link original file path if known from last session
                last_file = self.gui_settings.last_opened_config
                if last_file and Path(last_file).is_file():
                    self.state._current_path = Path(last_file)
                else:
                    self.state._current_path = None

                self.state.set_dirty(True)
                self._update_title()
            else:
                AppMessageDialog.warning(self, "Recovery Failed", f"Could not restore session: {err}")
                delete_session_tmp()
        else:
            delete_session_tmp()

    def _get_cli_command_to_copy(self) -> str | None:
        if self.state.current_path is None:
            AppMessageDialog.information(
                self, "Save Required", "Please save your configuration file first to generate the CLI command."
            )
            return None

        return format_cli_command_str(self.state.current_path)

    def _on_launch_terminal(self) -> None:
        # Configuration must be saved to disk before launching external terminal
        if (self.state.current_path is None or self.state.is_dirty) and not self._prompt_unsaved_changes(
            allow_discard=False,
            message="The configuration must be saved to disk before launching.",
        ):
            return

        assert self.state.current_path is not None
        dialog = LaunchDialog(
            self.state.config,
            self.state.current_path,
            self,
            has_lingering_tryout_memory=self._tryout_ever_loaded_model,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.close_gui_after_launch:
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event) -> None:
        if self.state.is_dirty:
            if self._prompt_unsaved_changes(allow_discard=True):
                if self._tryout_dialog is not None:
                    self._tryout_dialog.close()
                event.accept()
            else:
                event.ignore()
        else:
            if self._tryout_dialog is not None:
                self._tryout_dialog.close()
            event.accept()
