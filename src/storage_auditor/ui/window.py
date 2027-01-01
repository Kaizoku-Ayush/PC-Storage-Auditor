"""The main window: navigation and the pages."""
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QMainWindow, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

from ..policy import Policy
from ..store import Store
from . import theme
from .dashboard import Dashboard
from .desk import Desk
from .duplicates import Duplicates
from .explorer import Explorer
from .history import History
from .largefiles import LargeFiles
from .loader import Loader
from .review import Approver, Review
from .runner import ScanRunner
from .widgets import label


class MainWindow(QMainWindow):
    def __init__(self, db_path: str, policy: Policy):
        super().__init__()
        Store(db_path).close()  # create or update the database before anything reads it
        self.setWindowTitle("PC Storage Auditor")
        self.resize(1240, 820)
        self.setMinimumSize(1120, 740)
        self.setFont(theme.font(10))
        self.loader, self.runner = Loader(db_path), ScanRunner(db_path, policy)
        self.desk = Desk(db_path, policy)
        self._closing = False
        self.approver = Approver(self, self.desk, self.runner)
        self.dashboard = Dashboard(self.loader, self.runner, policy)
        self.explorer, self.large_files = Explorer(self.loader), LargeFiles(self.loader)
        self.review = Review(self.loader, self.desk, self.approver)
        self.duplicates = Duplicates(self.loader, self.runner, self.approver)
        self.history = History(self.loader, self.runner, Path(db_path).absolute().parent)
        self._pages = {"dashboard": (self.dashboard, "Dashboard"),
                       "review": (self.review, "Review workspace"),
                       "duplicates": (self.duplicates, "Duplicates"),
                       "explorer": (self.explorer, "Storage explorer"),
                       "large": (self.large_files, "Large files"),
                       "history": (self.history, "History")}
        self._stale = set(self._pages) - {"dashboard"}
        self.stack = QStackedWidget()
        side = QFrame(objectName="sidebar")
        side.setFixedWidth(210)
        nav = QVBoxLayout(side)
        nav.setContentsMargins(12, 24, 12, 16)
        nav.setSpacing(4)
        title = label("PC Storage Auditor", size=12, weight=QFont.Weight.DemiBold, display=True)
        title.setContentsMargins(12, 0, 0, 14)
        nav.addWidget(title)
        self._nav = QButtonGroup(self, exclusive=True)
        self._buttons = {}
        for key, (page, name) in self._pages.items():
            self.stack.addWidget(page)
            b = QPushButton(name, objectName="nav", checkable=True)
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self._nav.addButton(b)
            self._buttons[key] = b
            nav.addWidget(b)
        nav.addStretch()
        note = label("Files are only moved from the final review, after you confirm, and only to the Recycle Bin.",
                     size=9, muted=True, wrap=True)
        note.setContentsMargins(12, 0, 4, 0)
        nav.addWidget(note)
        body = QWidget()
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(side)
        row.addWidget(self.stack, 1)
        self.setCentralWidget(body)
        self.runner.finished.connect(self._scan_finished)
        self.runner.duplicates_finished.connect(self._compared)
        self.runner.cleanup_finished.connect(self._scan_finished)
        self.approver.changed.connect(self._decided)
        self.review.confirmed.connect(self._clean)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._restyle)
        self.setStyleSheet(theme.stylesheet(theme.current()))
        self.show_page("dashboard")

    def show_page(self, key):
        self._buttons[key].setChecked(True)
        self.stack.setCurrentWidget(self._pages[key][0])
        if key in self._stale:
            self._stale.discard(key)
            self._pages[key][0].refresh()

    def _scan_finished(self, *_):
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        self._stale = set(self._pages) - {"dashboard"}
        self.show_page(self._current())

    def _clean(self, decision_ids):
        self.show_page("history")
        self.history.start(decision_ids)

    def _decided(self):
        self._stale |= {"review", "duplicates"}
        self.show_page(self._current())

    def _current(self):
        return next(k for k, b in self._buttons.items() if b.isChecked())

    def _compared(self, *_):
        if self._closing:
            QTimer.singleShot(0, self.close)

    def _restyle(self, *_):
        self.setStyleSheet(theme.stylesheet(theme.current()))
        self.dashboard.refresh()

    def closeEvent(self, event):
        if self.runner.busy:
            # Let a scan save its place, or a cleanup finish its current file, then close.
            self._closing = True
            self.runner.cancel()
            self.setEnabled(False)
            self.setWindowTitle("PC Storage Auditor: finishing safely")
            event.ignore()
            return
        self.shut_down()
        event.accept()

    def shut_down(self):
        self.runner.cancel()
        self.runner.wait(30)
        self.desk.close()
        self.loader.close()
