"""
about_dialog.py — About dialog displaying HyVis metadata and environment details.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from hyvis.gui.base_widgets import AppButton, CopyButton, Divider, SmoothScrollArea
from hyvis.gui.theme import AppIcon, ButtonSize, make_icon, theme_manager
from hyvis.system_info import format_system_info_text, get_system_info


class AboutDialog(QDialog):
    """Clean, borderless about dialog for HyVis."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About HyVis")
        self.resize(520, 575)
        self.setMinimumSize(440, 400)
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        self._setup_ui()
        self._populate_dependencies()

    def _setup_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Header (Title + Description on one line, followed by Link & License)
        header_layout = QVBoxLayout()
        header_layout.setContentsMargins(12, 12, 12, 12)
        header_layout.setSpacing(4)

        title_desc_lbl = QLabel(
            "<b>HyVis</b> | Local autotagging utility for Hydrus Network.",
            self,
        )
        title_desc_lbl.setWordWrap(True)
        header_layout.addWidget(title_desc_lbl)

        repo_link_layout = QHBoxLayout()
        repo_link_layout.setContentsMargins(0, 0, 0, 0)
        repo_link_layout.setSpacing(4)

        github_icon = QLabel(self)
        github_icon.setPixmap(make_icon(AppIcon.GITHUB).pixmap(20, 20))
        repo_link_layout.addWidget(github_icon)

        repo_link = QLabel(
            f'<a href="https://github.com/DraconicDragon/HyVis" '
            f'style="color: {theme_manager.current_tokens.status_info};">GitHub Repository</a>',
            self,
        )
        repo_link.setOpenExternalLinks(True)
        repo_link_layout.addWidget(repo_link)
        repo_link_layout.addWidget(QLabel("| License: MIT", self))
        repo_link_layout.addStretch(1)
        header_layout.addLayout(repo_link_layout)

        root_layout.addLayout(header_layout)

        # Native divider separating header from dependencies
        divider_container = QWidget(self)
        divider_layout = QHBoxLayout(divider_container)
        divider_layout.setContentsMargins(12, 0, 12, 0)
        divider_layout.setSpacing(0)

        divider = Divider(divider_container, QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        divider_layout.addWidget(divider)
        root_layout.addWidget(divider_container)

        # 2. Smooth Scrollable Details (Borderless)
        self.scroll_area = SmoothScrollArea(self, scroll_margin=(8, 4))
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        scroll_container = QWidget(self)
        scroll_layout = QVBoxLayout(scroll_container)
        scroll_layout.setContentsMargins(16, 0, 8, 0)
        scroll_layout.setSpacing(0)
        scroll_layout.addWidget(self.scroll_area)

        self.container = QWidget()
        self.content_layout = QVBoxLayout(self.container)
        self.content_layout.setContentsMargins(0, 12, 0, 12)
        self.content_layout.setSpacing(12)

        self.scroll_area.setWidget(self.container)
        root_layout.addWidget(scroll_container, stretch=1)

        # Divider separating the scrollable details from the action buttons
        actions_divider = Divider(self, QFrame.Shape.HLine)
        root_layout.addWidget(actions_divider)

        # 3. Action Buttons
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(8, 8, 8, 8)
        btn_row.setSpacing(8)

        self.copy_btn = CopyButton(
            "Copy Details",
            format_system_info_text,
            tooltip="Copy system and dependency information to clipboard",
            parent=self,
        )
        btn_row.addWidget(self.copy_btn)

        btn_row.addStretch(1)

        self.close_btn = AppButton(
            "Close",
            size=ButtonSize.MD,
            parent=self,
        )
        self.close_btn.setDefault(True)
        self.close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.close_btn)

        root_layout.addLayout(btn_row)

    def _populate_dependencies(self) -> None:
        """Render soft-separated dependency groups using aligned, borderless QFormLayouts."""
        groups = get_system_info()

        for group in groups:
            group_box = QWidget(self.container)
            group_vbox = QVBoxLayout(group_box)
            group_vbox.setContentsMargins(0, 0, 0, 0)
            group_vbox.setSpacing(4)

            # Clean group subheader
            group_header = QLabel(f"<b>{group.title}</b>", group_box)
            group_vbox.addWidget(group_header)

            form_layout = QFormLayout()
            form_layout.setContentsMargins(8, 2, 0, 4)
            form_layout.setHorizontalSpacing(14)
            form_layout.setVerticalSpacing(3)

            for item in group.items:
                name_lbl = QLabel(f"{item.name}:", group_box)
                val_lbl = QLabel(group_box)

                # Format parenthetical details with subtle grey color
                base, separator, detail = item.version.partition(" (")
                if separator and detail.endswith(")"):
                    val_lbl.setText(f"{base}<span style='color: #888;'>{separator}{detail}</span>")
                else:
                    val_lbl.setText(item.version)

                if not item.is_installed:
                    val_lbl.setStyleSheet("color: #777; font-style: italic;")

                # Attach package summary as tooltip on both labels
                if item.summary:
                    name_lbl.setToolTip(item.summary)
                    val_lbl.setToolTip(item.summary)

                form_layout.addRow(name_lbl, val_lbl)

            group_vbox.addLayout(form_layout)
            self.content_layout.addWidget(group_box)

        self.content_layout.addStretch(1)

