"""Folder tree on the left, the chosen folder's contents and largest items on the right."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QHeaderView, QHBoxLayout, QPushButton, QScrollArea, QSizePolicy,
                               QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..browse import FileQuery
from ..report import human, visible
from .widgets import BarList, FilterBar, PagedTable, label

_ID = Qt.ItemDataRole.UserRole
_BATCH = 200
MB = 1024 * 1024


class Explorer(QWidget):
    def __init__(self, loader):
        super().__init__()
        self.setObjectName("page")
        self._loader = loader
        self.current = None
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Folder", "Size", "Files"])
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 84), (2, 92)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(column, width)
            self.tree.headerItem().setTextAlignment(
                column, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.tree.setUniformRowHeights(True)
        self.tree.setAccessibleName("Folders, largest first")
        self.tree.itemExpanded.connect(self._expanded)
        self.tree.currentItemChanged.connect(self._tree_choice)
        self.tree.itemActivated.connect(self._more)
        self.tree.itemClicked.connect(self._more)

        self.up = QPushButton("Up")
        self.up.setAccessibleName("Go to the parent folder")
        self.up.clicked.connect(self.go_up)
        self.path = label("", weight=QFont.Weight.DemiBold)
        self.path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.totals = label("", muted=True)
        head = QHBoxLayout()
        head.addWidget(self.up)
        head.addWidget(self.path, 1)
        head.addWidget(self.totals)

        self.contents = PagedTable(
            loader, "contents", ["name", "allocated", "files", "ext", "mtime_ns", "classification"],
            lambda b, s, d, n, o, : b.contents(self._shown, "classification" if s == "ext" else s,
                                               d, n, o), sort="allocated", empty="Empty folder.")
        self.folders = PagedTable(
            loader, "folders", ["name", "allocated", "files", "mtime_ns", "path"],
            lambda b, s, d, n, o: b.folders(FileQuery((), self._shown, sort=s, descending=d), n, o),
            sort="allocated", empty="No folders inside.")
        self.filters = FilterBar((("Any size", 0), ("Above 1 MB", MB), ("Above 10 MB", 10 * MB),
                                  ("Above 100 MB", 100 * MB), ("Above 1 GB", 1024 * MB)))
        self.files = PagedTable(
            loader, "files", ["name", "size", "ext", "mtime_ns", "classification", "path"],
            lambda b, s, d, n, o: b.files(FileQuery((), self._shown, sort=s, descending=d,
                                                    **self._filter), n, o))
        self.filters.changed.connect(self._filtered)
        self._filter = self.filters.values()
        files = QWidget()
        fbox = QVBoxLayout(files)
        fbox.setContentsMargins(0, 8, 0, 0)
        fbox.addWidget(self.filters)
        fbox.addWidget(self.files, 1)
        self.kinds = BarList()
        kinds = QScrollArea(widgetResizable=True)
        kinds.setWidget(self.kinds)
        self.tabs = QTabWidget()
        for widget, name in ((self.contents, "In this folder"), (self.folders, "Largest folders"),
                             (files, "Largest files"), (kinds, "Kinds of file")):
            self.tabs.addTab(widget, name)
        self._loads = (self.contents.reload, self.folders.reload, self.files.reload,
                       self._load_kinds)
        self._stale = set()
        self.tabs.currentChanged.connect(lambda _: self._load_tab())
        self.contents.opened.connect(self._open_row)
        self.folders.opened.connect(self._open_row)

        right = QWidget()
        rbox = QVBoxLayout(right)
        rbox.setContentsMargins(12, 0, 0, 0)
        rbox.addLayout(head)
        rbox.addWidget(self.tabs, 1)
        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([400, 770])
        split.setChildrenCollapsible(False)
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(14)
        box.addWidget(label("Storage explorer", size=20, weight=QFont.Weight.DemiBold,
                            display=True))
        self.message = label("No scan to explore yet. Start one from the dashboard.", muted=True)
        box.addWidget(self.message)
        box.addWidget(split, 1)
        self._split = split
        split.hide()

    @property
    def _shown(self):
        return self.current["id"]

    def refresh(self):
        self._loader.submit("roots", lambda b: (lambda s: b.roots(s) if s else [])(b.shown_scans()),
                            self._show_roots, lambda e: self.message.setText(
                                f"Could not read the scan results: {e}"))

    def _show_roots(self, roots):
        self.current = None
        self.tree.clear()
        self._split.setVisible(bool(roots))
        self.message.setVisible(not roots)
        for r in roots:
            r["name"] = r["path"]
            self.tree.addTopLevelItem(self._item(r))
        if roots:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    # tree --------------------------------------------------------------------
    def _item(self, d):
        item = QTreeWidgetItem([d["name"], human(d["allocated"]), f"{d['files']:,}"])
        for c in (1, 2):
            item.setTextAlignment(c, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setData(0, _ID, d["id"])
        item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        return item

    def _expanded(self, item):
        if item.childCount() == 0:
            self._load_children(item, 0)

    def _load_children(self, item, offset):
        dir_id = item.data(0, _ID)
        self._loader.submit(("tree", dir_id), lambda b: b.subfolders(dir_id, _BATCH, offset),
                            lambda page: self._add_children(dir_id, page, offset))

    def _find(self, dir_id, parent=None):
        parent = parent or self.tree.invisibleRootItem()
        for i in range(parent.childCount()):
            child = parent.child(i)
            if child.data(0, _ID) == dir_id:
                return child
            if child.childCount() and (hit := self._find(dir_id, child)):
                return hit
        return None

    def _add_children(self, dir_id, page, offset):
        item = self._find(dir_id)
        if item is None or item.childCount() > offset + 1:
            return  # the tree was rebuilt, or this batch is already there
        if offset:
            item.takeChild(item.childCount() - 1)
        item.addChildren([self._item(d) for d in page.rows])
        left = page.total - offset - len(page.rows)
        if left > 0:
            more = QTreeWidgetItem([f"Show more ({left:,} smaller folders)"])
            more.setData(1, _ID, offset + len(page.rows))
            item.addChild(more)
        if not page.total:
            item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator)

    def _more(self, item, _column=0):
        offset = item.data(1, _ID)
        if item.data(0, _ID) is None and offset and item.parent():
            self._load_children(item.parent(), offset)

    def _tree_choice(self, item, _previous):
        if item and item.data(0, _ID) is not None:
            self.open_folder(item.data(0, _ID))

    # chosen folder -----------------------------------------------------------
    def open_folder(self, dir_id):
        if self.current and self.current["id"] == dir_id:
            return
        self._loader.submit("folder", lambda b: b.folder(dir_id), self._show_folder)

    def _open_row(self, row):
        if row.get("type") != "file":
            self.open_folder(row["id"])

    def go_up(self):
        if self.current and self.current["parent_id"]:
            self.open_folder(self.current["parent_id"])

    def _show_folder(self, d):
        self.current = d
        self.path.setText(visible(d["path"]))
        self.path.setToolTip(d["path"].replace("<", "&lt;"))
        problem = {"error": ", not fully readable", "skipped": ", not scanned"}.get(d["state"], "")
        self.totals.setText(f"{human(d['allocated'])} in {d['files']:,} files{problem}")
        self.up.setEnabled(d["parent_id"] is not None)
        item = self._find(d["id"])
        if item and item is not self.tree.currentItem():
            self.tree.setCurrentItem(item)
        self._stale = set(range(len(self._loads)))
        self._load_tab()

    def _load_tab(self):
        """Only the visible tab asks the database for anything."""
        i = self.tabs.currentIndex()
        if self.current and i in self._stale:
            self._stale.discard(i)
            self._loads[i]()

    def _filtered(self):
        self._filter = self.filters.values()
        if self.current:
            self.files.reload()

    def _load_kinds(self):
        self.kinds.set_rows([])
        scan, under = (self.current["scan_id"],), self._shown
        self._loader.submit("kinds", lambda b: b.kinds(scan, under), lambda rows:
                            self.kinds.set_rows([(k, size, f"{n:,} files") for k, n, size in rows]))
