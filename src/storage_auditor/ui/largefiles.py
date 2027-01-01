"""The biggest files, one hundred to a page."""
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ..browse import FileQuery, Page
from .widgets import FileDetails, FilterBar, PagedTable, label

MB = 1024 * 1024
SIZES = (("Above 100 MB", 100 * MB), ("Above 500 MB", 500 * MB), ("Above 1 GB", 1024 * MB),
         ("Above 5 GB", 5 * 1024 * MB))


class LargeFiles(QWidget):
    def __init__(self, loader):
        super().__init__()
        self.setObjectName("page")
        self._minimum = SIZES[0][1]
        self._group = QButtonGroup(self, exclusive=True)
        sizes = QHBoxLayout()
        for text, size in SIZES:
            b = QPushButton(text, checkable=True)
            b.setChecked(size == self._minimum)
            b.clicked.connect(lambda _=False, s=size: self.set_minimum(s))
            self._group.addButton(b)
            sizes.addWidget(b)
        sizes.addStretch()
        self.filters = FilterBar()
        self._filter = self.filters.values()
        self.table = PagedTable(
            loader, "large", ["name", "size", "ext", "mtime_ns", "classification", "path"],
            self._query, empty="No files match. Try a smaller size or fewer filters.")
        self.details = FileDetails()
        self.filters.changed.connect(self._filtered)
        self.table.selected.connect(self.details.show_file)
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(12)
        box.addWidget(label("Large files", size=20, weight=QFont.Weight.DemiBold, display=True))
        box.addWidget(label("Being large doesn't make a file safe to remove. Check its safety "
                            "level and what it belongs to.", muted=True))
        box.addLayout(sizes)
        box.addWidget(self.filters)
        box.addWidget(self.table, 1)
        box.addWidget(self.details)

    def _query(self, b, sort, descending, limit, offset):
        scans = b.shown_scans()
        if not scans:
            return Page([], 0)
        return b.files(FileQuery(scans, min_size=self._minimum, sort=sort, descending=descending,
                                 **self._filter), limit, offset)

    def refresh(self):
        self.table.reload()

    def set_minimum(self, size: int):
        self._minimum = size
        self.table.reload()

    def _filtered(self):
        self._filter = self.filters.values()
        self.table.reload()
