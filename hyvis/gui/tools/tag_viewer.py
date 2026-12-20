"""
tag_viewer.py — Virtualized standalone tag catalog viewer powered by vibe's LabelCatalog.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from vibe.metadata import LabelCatalog, ThresholdTable

from hyvis.gui.base_widgets import AppButton, Divider, SemanticLabel, install_smooth_scroll
from hyvis.gui.theme import AppIcon, ButtonSize, ButtonVariant, TextRole, ThemeSubscriberMixin

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_EMPTY_INDEX = QModelIndex()


class _TagHeaderDragFilter(QObject):
    """Forward header clicks to the native window move handler."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            isinstance(obj, QWidget)
            and event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            handle = obj.window().windowHandle()
            if handle is not None and handle.startSystemMove():
                return True
        return super().eventFilter(obj, event)


def _norm_search(text: str) -> str:
    return text.strip().lower().replace("_", " ")


class TagCatalogTableModel(QAbstractTableModel):
    """Lightweight read-only Qt table model over a vibe LabelCatalog (+ optional thresholds)."""

    COL_INDEX = 0
    COL_TAG = 1
    COL_CATEGORY = 2
    COL_THRESHOLD = 3
    COL_ALIASES = 4

    def __init__(
        self,
        catalog: LabelCatalog,
        thresholds: ThresholdTable | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._catalog = catalog
        self._threshold_values = dict(thresholds.values) if thresholds is not None else {}

        self._rows: list[tuple[int, str, str, float | None, str, str]] = []
        has_thresholds = False
        has_aliases = False

        for info in catalog.labels:
            cat = info.category.value if isinstance(info.category, Enum) else str(info.category)
            thresh = info.threshold if info.threshold is not None else self._threshold_values.get(info.name)
            if thresh is not None:
                has_thresholds = True
            aliases_str = ", ".join(info.aliases) if info.aliases else ""
            if aliases_str:
                has_aliases = True

            search_blob = _norm_search(f"{info.name} {' '.join(info.aliases)}")
            self._rows.append((info.index, info.name, cat, thresh, aliases_str, search_blob))

        self.has_thresholds = has_thresholds
        self.has_aliases = has_aliases
        self._headers = ("Index", "Tag", "Category", "Threshold", "Aliases")

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _EMPTY_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _EMPTY_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._headers)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(self._headers)
        ):
            return self._headers[section]
        return None

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_INDEX:
                return str(row[0])
            if col == self.COL_TAG:
                return row[1]
            if col == self.COL_CATEGORY:
                return row[2]
            if col == self.COL_THRESHOLD:
                return f"{row[3]:.4f}" if row[3] is not None else "-"
            if col == self.COL_ALIASES:
                return row[4]
        elif role == SORT_ROLE:
            if col == self.COL_INDEX:
                return row[0]
            if col == self.COL_THRESHOLD:
                return row[3] if row[3] is not None else -1.0
            if col == self.COL_TAG:
                return row[1].lower()
            if col == self.COL_CATEGORY:
                return row[2].lower()
            if col == self.COL_ALIASES:
                return row[4].lower()
        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (self.COL_INDEX, self.COL_THRESHOLD):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        return None

    def raw_tag_at(self, row_idx: int) -> str:
        return self._rows[row_idx][1]

    def search_blob_at(self, row_idx: int) -> str:
        return self._rows[row_idx][5]

    def category_at(self, row_idx: int) -> str:
        return self._rows[row_idx][2]


class TagFilterProxyModel(QSortFilterProxyModel):
    """Fast proxy filtering by category and space/underscore-insensitive tag substring."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search_norm: str = ""
        self._category: str | None = None
        self.setSortRole(SORT_ROLE)

    def set_filters(self, search: str, category: str | None) -> None:
        self._search_norm = _norm_search(search)
        self._category = category
        self.invalidateFilter()

    def filterAcceptsRow(
        self,
        source_row: int,
        source_parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        del source_parent
        model = self.sourceModel()
        if not isinstance(model, TagCatalogTableModel):
            return True

        return not (
            self._category is not None
            and model.category_at(source_row) != self._category
            or self._search_norm
            and self._search_norm not in model.search_blob_at(source_row)
        )


class TagViewerWidget(ThemeSubscriberMixin, QWidget):
    """Reusable filterable tag table widget for any vibe LabelCatalog."""

    status_message = Signal(str)

    def __init__(
        self,
        catalog: LabelCatalog,
        *,
        thresholds: ThresholdTable | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._catalog = catalog
        self._thresholds = thresholds
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.timeout.connect(self._update_match_count)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # Controls Bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("Filter tags or aliases (spaces and underscores match)...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_filter_changed)
        filter_row.addWidget(self.search_edit, stretch=1)

        self.category_combo = QComboBox(self)
        self.category_combo.addItem(f"All Categories ({len(catalog.labels):,})", userData=None)
        by_cat = catalog.by_category
        for cat in sorted(by_cat.keys()):
            self.category_combo.addItem(f"{cat} ({len(by_cat[cat]):,})", userData=cat)
        self.category_combo.currentIndexChanged.connect(self._on_filter_changed)
        filter_row.addWidget(self.category_combo)

        root.addLayout(filter_row)

        # Model + Proxy + Virtualized TableView
        self._model = TagCatalogTableModel(catalog, thresholds, parent=self)
        self._proxy = TagFilterProxyModel(parent=self)
        self._proxy.setSourceModel(self._model)

        self.table_view = QTableView(self)
        self.table_view.setModel(self._proxy)
        # Catalog rows arrive in index order; enabling the proxy sort here causes
        # an unnecessary Python lessThan/data callback storm during startup.
        self.table_view.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.table_view.setSortingEnabled(True)
        self.table_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.verticalHeader().setDefaultSectionSize(24)

        header = self.table_view.horizontalHeader()
        header.setSectionResizeMode(TagCatalogTableModel.COL_INDEX, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(TagCatalogTableModel.COL_TAG, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(TagCatalogTableModel.COL_CATEGORY, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(TagCatalogTableModel.COL_THRESHOLD, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(TagCatalogTableModel.COL_ALIASES, QHeaderView.ResizeMode.Stretch)
        self.table_view.setColumnWidth(TagCatalogTableModel.COL_INDEX, 70)
        self.table_view.setColumnWidth(TagCatalogTableModel.COL_CATEGORY, 120)
        self.table_view.setColumnWidth(TagCatalogTableModel.COL_THRESHOLD, 95)

        if not self._model.has_thresholds:
            self.table_view.setColumnHidden(TagCatalogTableModel.COL_THRESHOLD, True)
        if not self._model.has_aliases:
            self.table_view.setColumnHidden(TagCatalogTableModel.COL_ALIASES, True)

        self.table_view.doubleClicked.connect(self._on_row_double_clicked)
        self.table_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table_view.customContextMenuRequested.connect(self._on_context_menu)
        install_smooth_scroll(self.table_view)

        root.addWidget(self.table_view, stretch=1)

        # Match count footer
        self.count_label = SemanticLabel("", role=TextRole.MUTED, parent=self, word_wrap=False)
        root.addWidget(self.count_label)
        self._update_match_count()

    def _on_filter_changed(self) -> None:
        self._proxy.set_filters(
            self.search_edit.text(),
            self.category_combo.currentData(),
        )
        self._update_match_count()

    def _update_match_count(self) -> None:
        shown = self._proxy.rowCount()
        total = self._model.rowCount()
        if shown == total:
            self.count_label.setText(f"Showing {total:,} tags  (double-click or right-click to copy)")
        else:
            self.count_label.setText(f"Showing {shown:,} of {total:,} tags  (double-click or right-click to copy)")

    def selected_raw_tags(self) -> list[str]:
        sel = self.table_view.selectionModel()
        if sel is None:
            return []
        tags: list[str] = []
        for proxy_idx in sel.selectedRows():
            src_idx = self._proxy.mapToSource(proxy_idx)
            if src_idx.isValid():
                tags.append(self._model.raw_tag_at(src_idx.row()))
        return tags

    def copy_tags(self, tags: Sequence[str], *, replace_underscores: bool = False) -> None:
        if not tags:
            return
        formatted = [t.replace("_", " ") if replace_underscores else t for t in tags]
        QApplication.clipboard().setText("\n".join(formatted))
        msg = f"Copied: {formatted[0]}" if len(formatted) == 1 else f"Copied {len(formatted)} tags to clipboard"
        self.count_label.setText(msg)
        self.status_message.emit(msg)
        self._copy_reset_timer.start(2000)

    def _on_row_double_clicked(self, proxy_idx: QModelIndex) -> None:
        src_idx = self._proxy.mapToSource(proxy_idx)
        if src_idx.isValid():
            self.copy_tags([self._model.raw_tag_at(src_idx.row())])

    def _on_context_menu(self, pos: QPoint) -> None:
        tags = self.selected_raw_tags()
        if not tags:
            return

        menu = QMenu(self)
        if len(tags) == 1:
            raw = tags[0]
            spaced = raw.replace("_", " ")
            act_raw = menu.addAction(f"Copy Raw Tag  ({raw})")
            act_spaced = menu.addAction(f"Copy With Spaces  ({spaced})") if spaced != raw else None
            chosen = menu.exec_(self.table_view.viewport().mapToGlobal(pos))
            if chosen == act_raw:
                self.copy_tags([raw], replace_underscores=False)
            elif act_spaced is not None and chosen == act_spaced:
                self.copy_tags([raw], replace_underscores=True)
        else:
            act_raw = menu.addAction(f"Copy {len(tags)} Raw Tags")
            act_spaced = menu.addAction(f"Copy {len(tags)} Tags (With Spaces)")
            chosen = menu.exec_(self.table_view.viewport().mapToGlobal(pos))
            if chosen == act_raw:
                self.copy_tags(tags, replace_underscores=False)
            elif chosen == act_spaced:
                self.copy_tags(tags, replace_underscores=True)


class TagViewerDialog(ThemeSubscriberMixin, QDialog):
    """Non-modal standalone window displaying a model's normalized tag catalog."""

    def __init__(
        self,
        *,
        model_id: str,
        display_name: str,
        catalog: LabelCatalog,
        thresholds: ThresholdTable | None = None,
        variant_id: str | None = None,
        loaded_from_weights: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(f"Tag Catalog - {display_name or model_id}")
        self.resize(780, 620)
        self.setMinimumSize(520, 380)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Header
        header_row = QHBoxLayout()
        header_row.setContentsMargins(14, 0, 14, 0)
        header_row.setSpacing(8)
        header_area = QWidget(self)
        header_layout = QVBoxLayout(header_area)
        header_layout.setContentsMargins(0, 12, 0, 0)
        header_layout.setSpacing(10)
        header_host = QWidget(header_area)
        header_host.setLayout(header_row)
        title_lbl = QLabel(f"<b>{display_name or model_id}</b>", self)
        title_lbl.setStyleSheet("font-size: 15px;")
        header_row.addWidget(title_lbl)

        sub_parts = [model_id]
        if variant_id:
            sub_parts.append(variant_id)
        sub_lbl = SemanticLabel(" · ".join(sub_parts), role=TextRole.SECONDARY, parent=self, word_wrap=False)
        header_row.addWidget(sub_lbl)
        header_row.addStretch(1)

        badge_parts = [f"{len(catalog.labels):,} tags"]
        if thresholds and thresholds.values:
            badge_parts.append(f"thresholds: {thresholds.source}")
        elif not loaded_from_weights:
            badge_parts.append("catalog only")
        meta_lbl = SemanticLabel(" · ".join(badge_parts), role=TextRole.MUTED, parent=self, word_wrap=False)
        header_row.addWidget(meta_lbl)
        header_layout.addWidget(header_host)

        header_divider = Divider(self)
        header_layout.addWidget(header_divider)
        root.addWidget(header_area)

        # Let the dialog paint its header before building the catalog model.
        self.viewer: TagViewerWidget | None = None
        self._catalog = catalog
        self._thresholds = thresholds
        self._viewer_host = QWidget(self)
        self._viewer_layout = QVBoxLayout(self._viewer_host)
        self._viewer_layout.setContentsMargins(14, 0, 14, 0)
        self._loading_label = SemanticLabel("Loading tags…", role=TextRole.MUTED, parent=self, word_wrap=False)
        self._viewer_layout.addWidget(self._loading_label)
        root.addWidget(self._viewer_host, stretch=1)

        # Keep the footer divider and buttons together so root spacing does not
        # add a gap between them.
        footer_container = QWidget(self)
        footer_layout = QVBoxLayout(footer_container)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(0)
        footer_layout.addWidget(Divider(self))

        # Footer Buttons
        footer = QHBoxLayout()
        footer.setContentsMargins(8, 8, 8, 8)
        footer.setSpacing(8)
        self.copy_selected_btn = AppButton(
            "Copy Selected",
            icon=AppIcon.COPY,
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.MD,
            parent=self,
        )
        self.copy_selected_btn.setEnabled(False)
        self.copy_selected_btn.clicked.connect(self._copy_selected_tags)
        footer.addWidget(self.copy_selected_btn)

        footer.addStretch(1)

        close_btn = AppButton(
            "Close",
            variant=ButtonVariant.DEFAULT,
            size=ButtonSize.MD,
            parent=self,
        )
        close_btn.clicked.connect(self.close)
        footer.addWidget(close_btn)

        footer_layout.addLayout(footer)
        root.addWidget(footer_container)
        self._drag_filter = _TagHeaderDragFilter(self)
        header_area.installEventFilter(self._drag_filter)
        header_host.installEventFilter(self._drag_filter)
        for widget in (title_lbl, sub_lbl, meta_lbl):
            widget.installEventFilter(self._drag_filter)
        QTimer.singleShot(30, self._load_viewer)

    def _load_viewer(self) -> None:
        if self.isHidden() or self.viewer is not None:
            return
        self._loading_label.deleteLater()
        self.viewer = TagViewerWidget(self._catalog, thresholds=self._thresholds, parent=self._viewer_host)
        self._viewer_layout.addWidget(self.viewer)
        self.copy_selected_btn.setEnabled(True)

    def _copy_selected_tags(self) -> None:
        if self.viewer is not None:
            self.viewer.copy_tags(self.viewer.selected_raw_tags())
