"""Past cleanups with their before-and-after figures, the one running now, and the full log."""
import json
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QProgressBar, QPushButton, QSplitter,
                               QTabWidget, QVBoxLayout, QWidget)

from .. import winfs
from ..browse import Page
from ..report import human
from .widgets import PagedTable, label


def describe(c: dict) -> str:
    """The before-and-after figures of one cleanup, in a few lines."""
    before, after = json.loads(c["before"] or "{}"), json.loads(c["after"] or "{}")
    lines = [c["note"]] if c["note"] else []
    for drive, b in before.items():
        a = after.get(drive)
        if a and (a["bin_files"] != b["bin_files"] or drive == next(iter(before))):
            lines.append(f"{drive} free space {human(b['free'])} before, {human(a['free'])} after. "
                         f"Recycle Bin {human(b['bin_size'])} before, {human(a['bin_size'])} after.")
    if c["moved"]:
        lines.append(f"About {human(c['moved_size'])} is freed when you empty the Recycle Bin. "
                     "Until then you can restore these files, unless Windows clears old items itself "
                     "(Storage Sense). Scan again to update "
                     "the other pages.")
    return "\n".join(lines)


class History(QWidget):
    def __init__(self, loader, runner, data: Path):
        super().__init__()
        self.setObjectName("page")
        self._loader, self._runner, self._data = loader, runner, data
        self._chosen = None
        self.cleanups = PagedTable(
            loader, "cleanups", ["started", "status", "moved", "moved_size", "skipped"],
            lambda b, s, d, n, o: b.cleanups(s, d, n, o), sort="started",
            empty="No cleanups yet. Approve files, then open the final review.")
        self.items = PagedTable(loader, "cleanup-items", ["name", "allocated", "state", "outcome",
                                                          "path"], self._items, sort="state",
                                widths=(170, 105, 130, 330), empty="Select a cleanup.")
        self.log = PagedTable(loader, "events", ["ts", "event", "detail"],
                              lambda b, s, d, n, o: b.events(s, d, n, o), sort="ts",
                              empty="Nothing logged yet.")
        self.summary = label("", wrap=True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status = label("", muted=True)
        self.report_button = QPushButton("Show report file")
        self.bin_button = QPushButton("Open Recycle Bin")

        self.live = QFrame(objectName="panel")
        live = QHBoxLayout(self.live)
        live.setContentsMargins(18, 12, 18, 12)
        self.bar = QProgressBar(textVisible=False)
        self.counts = label("")
        self.stop = QPushButton("Stop after this file")
        self.stop.clicked.connect(self._stop)
        live.addWidget(self.counts)
        live.addWidget(self.bar, 1)
        live.addWidget(self.stop)
        self.live.hide()

        past = QWidget()
        pbox = QVBoxLayout(past)
        pbox.setContentsMargins(0, 8, 0, 0)
        lower = QWidget()
        lbox = QVBoxLayout(lower)
        lbox.setContentsMargins(0, 6, 0, 0)
        lbox.addWidget(self.summary)
        lbox.addWidget(self.items, 1)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.cleanups)
        split.addWidget(lower)
        split.setSizes([210, 430])
        split.setChildrenCollapsible(False)
        pbox.addWidget(split, 1)
        tabs = QTabWidget()
        tabs.addTab(past, "Cleanups")
        tabs.addTab(self.log, "Everything recorded")
        head = QHBoxLayout()
        head.addWidget(label("History", size=20, weight=QFont.Weight.DemiBold, display=True))
        head.addStretch()
        head.addWidget(self.status)
        head.addWidget(self.report_button)
        head.addWidget(self.bin_button)
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 24, 28, 20)
        box.setSpacing(12)
        box.addLayout(head)
        box.addWidget(self.live)
        box.addWidget(tabs, 1)

        self.cleanups.selected.connect(self._choose)
        self.cleanups.loaded.connect(self._show_newest)
        self.report_button.clicked.connect(self._report)
        self.bin_button.clicked.connect(self._bin)
        runner.cleaned.connect(self._progress)
        runner.cleanup_finished.connect(self._finished)
        self.report_button.setEnabled(False)

    def refresh(self):
        self.cleanups.refresh()
        self.log.refresh()

    def start(self, decision_ids):
        """Called only after the final confirmation."""
        self._chosen = None
        self.bar.setRange(0, len(decision_ids))
        self.bar.setValue(0)
        self.counts.setText("Trying the Recycle Bin with the app's own trial file first")
        self.status.setText("")
        self.stop.setEnabled(True)
        self.live.show()
        self._runner.start_cleanup(decision_ids)

    def _progress(self, done, total):
        self.bar.setValue(done)
        self.counts.setText(f"Checked {done:,} of {total:,}, one at a time")

    def _stop(self):
        self._runner.cancel()
        self.stop.setEnabled(False)
        self.counts.setText("Stopping after this file")

    def _finished(self, message):
        self.live.hide()
        self._message = message
        self.refresh()
        if message:
            self.summary.setText(f"Nothing was moved. {message}")

    _message = ""

    def _show_newest(self):
        if self.cleanups.rows and self._chosen is None and not self._message:
            self.cleanups.select_row(0)

    def _items(self, b, sort, descending, limit, offset):
        return b.cleanup_items(self._chosen, sort, descending, limit, offset) if self._chosen \
            else Page([], 0)

    def _choose(self, c):
        if c is None:
            return
        self._chosen = c["id"]
        self._message = ""
        self.summary.setText(describe(c))
        self.report_button.setEnabled(True)
        self.items.reload()

    def _open(self, action):
        try:
            action()
        except OSError as e:
            self.status.setText(f"Could not open it: {e.strerror or e}")

    def _report(self):
        path = self._data / "reports" / f"cleanup-{self._chosen}.txt"
        self._open(lambda: winfs.show_in_windows_explorer(str(path.resolve())))

    def _bin(self):
        self._open(winfs.open_recycle_bin)
