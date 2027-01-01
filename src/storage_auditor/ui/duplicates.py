"""Identical files, grouped. You choose which copies to approve; none is ever preselected."""
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QSplitter, QVBoxLayout, QWidget

from .. import winfs
from ..browse import Page
from ..report import human
from .review import count
from .widgets import FileDetails, PagedTable, label


class Duplicates(QWidget):
    def __init__(self, loader, runner, approver):
        super().__init__()
        self.setObjectName("page")
        self._loader, self._runner, self._approver = loader, runner, approver
        self._group = None
        self._can_compare = False
        self.groups = PagedTable(loader, "duplicates", ["name", "size", "copies", "extra"],
                                 lambda b, s, d, n, o: b.duplicates(s, d, n, o), sort="extra",
                                 widths=(150, 85, 75, 110),
                                 empty="No identical files found yet.")
        self.copies = PagedTable(loader, "copies",
                                 ["path", "mtime_ns", "classification", "decided", "name"],
                                 self._copies, sort="path", widths=(240, 105, 130, 110),
                                 empty="Select a group to see where its copies are.")
        self.details = FileDetails()
        self.message = label("", muted=True, wrap=True)
        self.status = label("", muted=True)
        self.hash = label("", muted=True)
        self.hash.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.compare = QPushButton("Compare files", objectName="primary")
        self.stop = QPushButton("Stop")
        self.stop.hide()
        self.approve_button = QPushButton("Approve this copy")
        self.open_button = QPushButton("Show in Explorer")

        head = QHBoxLayout()
        head.addWidget(label("Duplicates", size=20, weight=QFont.Weight.DemiBold, display=True))
        head.addStretch()
        head.addWidget(self.status)
        head.addWidget(self.stop)
        head.addWidget(self.compare)
        right = QWidget()
        rbox = QVBoxLayout(right)
        rbox.setContentsMargins(12, 0, 0, 0)
        rbox.addWidget(self.hash)
        rbox.addWidget(self.copies, 1)
        row = QHBoxLayout()
        row.addWidget(self.approve_button)
        row.addWidget(self.open_button)
        row.addStretch()
        rbox.addLayout(row)
        split = QSplitter()
        split.addWidget(self.groups)
        split.addWidget(right)
        split.setSizes([480, 560])
        split.setChildrenCollapsible(False)
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 24, 28, 20)
        box.setSpacing(12)
        box.addLayout(head)
        box.addWidget(self.message)
        box.addWidget(split, 1)
        box.addWidget(self.details)

        self.groups.selected.connect(self._choose_group)
        self.copies.selected.connect(self._choose_copy)
        self.approve_button.clicked.connect(
            lambda: approver.approve([r["id"] for r in self.copies.chosen()]))
        self.open_button.clicked.connect(self._open)
        self.compare.clicked.connect(self._compare)
        self.stop.clicked.connect(self._stop)
        approver.said.connect(lambda text: self.status.setText(text if self.isVisible() else ""))
        runner.compared.connect(lambda n, size: self.status.setText(
            f"{count(n, 'group')} so far, {human(size)} compared"))
        runner.changed.connect(self._busy)
        runner.duplicates_finished.connect(self._finished)
        self._choose_copy(None)

    def refresh(self):
        self._loader.submit("duplicate-state", lambda b: b.duplicate_state(), self._show_state)
        self.groups.refresh()
        self.copies.refresh()

    def _show_state(self, s):
        text = ("Files with exactly the same contents. Two copies may both be needed, so nothing is "
                "chosen for you. Windows and program files are not compared.")
        if not s["can_compare"]:
            text = "Scan a drive from the dashboard first, then compare its files here."
        elif s["outdated"]:
            text = "You have scanned again since this comparison. Compare again to update it."
        elif s["compared"]:
            text += f" Last compared {datetime.fromtimestamp(s['compared']):%d %b %Y, %H:%M}."
        self.message.setText(text)
        self._can_compare = s["can_compare"]
        self._busy()

    def _copies(self, b, sort, descending, limit, offset):
        if self._group is None:
            return Page([], 0)
        return b.copies(self._group, sort, descending, limit, offset)

    def _choose_group(self, g):
        if g is None and self.groups.total:
            return  # a reload cleared the selection; keep showing the group being worked on
        self._group = g and g["id"]
        self.hash.setText(f"SHA-256 {g['sha256']}" if g else "")
        self.copies.reload()

    def _choose_copy(self, f):
        self.details.show_file(f)
        self.open_button.setEnabled(bool(f))
        self.approve_button.setEnabled(bool(f) and f["classification"] in ("high", "review")
                                       and not f["decided"])

    def _open(self):
        try:
            winfs.show_in_windows_explorer(self.copies.chosen()[0]["path"])
        except OSError as e:
            self.status.setText(f"Could not open the folder: {e.strerror or e}")

    def _compare(self):
        self._group = None
        self.hash.setText("")
        self.status.setText("Comparing. The first time can take several minutes.")
        self._runner.start_duplicates("low")

    def _stop(self):
        self._runner.cancel()
        self.status.setText("Stopping")

    def _busy(self):
        self.compare.setEnabled(self._can_compare and not self._runner.busy)
        self.stop.setVisible(self._runner.comparing)

    def _finished(self, status, message):
        self.status.setText(message or ("Stopped. The previous results are unchanged."
                                        if status == "cancelled" else "Finished comparing."))
        self.refresh()
