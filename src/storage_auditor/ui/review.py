"""The review workspace: candidates on the left, your approved queue on the right.

Every action here records a decision through Approvals. Only the final review can start a cleanup,
and only after you confirm it.
"""
import json
import os
from functools import partial

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QDialog, QFrame, QHBoxLayout, QLineEdit, QListWidget,
                               QMessageBox, QPushButton, QSplitter, QTabWidget, QVBoxLayout,
                               QWidget)

from .. import winfs
from ..approvals import CLOUD, LAST_COPY
from ..browse import FileQuery, Page
from ..classifier import HIGH, REVIEW, RULES
from ..report import human, visible
from . import theme
from .widgets import MIME, Choice, FileDetails, PagedTable, label

MB = 1024 * 1024
_WARNINGS = {
    CLOUD: ("This file is in OneDrive",
            "{path}\n\nCleaning it up later would also take it off OneDrive and your other "
            "devices, not just this PC.\n\nApprove it anyway?"),
    LAST_COPY: ("This is the last copy",
                "{path}\n\nEvery other identical copy is already approved or gone. If you approve "
                "this one too, no copy will be left.\n\nApprove it anyway?")}


def count(n: int, thing: str = "file") -> str:
    return f"{n:,} {thing}{'' if n == 1 else 's'}"


def confirm(parent, title: str, text: str, action: str) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, title, visible(text), parent=parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    yes = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
    box.exec()
    return box.clickedButton() is yes


class BatchDialog(QDialog):
    """Lists every file before several are approved together. Cancel is the default."""

    def __init__(self, parent, outcome):
        super().__init__(parent)
        self.count, self.skipped_count = len(outcome.files), len(outcome.skipped)
        self.setWindowTitle("Approve several files")
        self.resize(820, 560)
        size = sum(f["allocated"] for f in outcome.files)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 18, 20, 18)
        title = f"Approve {count(self.count)}, {human(size)}?" if self.count \
            else "None of these files can be approved together"
        box.addWidget(label(title, size=14, weight=QFont.Weight.DemiBold, display=True))
        if self.count:
            box.addWidget(label("This only adds them to your queue. Nothing is moved or deleted.",
                                muted=True))
            box.addWidget(self._list([f"{human(f['allocated'])}    {f['path']}"
                                      for f in outcome.files], "Files to approve"), 3)
        if outcome.skipped:
            box.addWidget(label(f"{count(self.skipped_count)} will be left out:"))
            box.addWidget(self._list([f"{why}    {path}" for path, why in outcome.skipped],
                                     "Files left out"), 1)
        row = QHBoxLayout()
        row.addStretch()
        approve = QPushButton(f"Approve {count(self.count)}")
        approve.setVisible(self.count > 0)
        approve.setAutoDefault(False)
        approve.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.setDefault(True)
        cancel.clicked.connect(self.reject)
        row.addWidget(approve)
        row.addWidget(cancel)
        box.addLayout(row)
        cancel.setFocus()

    @staticmethod
    def _list(lines, name):
        w = QListWidget()
        w.setUniformItemSizes(True)
        w.setAccessibleName(name)
        w.addItems([visible(line) for line in lines])
        return w


class Approver(QObject):
    """The one way any page approves files: check, warn or list, then record."""
    changed = Signal()
    said = Signal(str)

    def __init__(self, window, desk, runner):
        super().__init__(window)
        self._window, self._desk, self._runner = window, desk, runner
        desk.failed.connect(self.said)

    def busy(self) -> bool:
        return self._runner.busy

    def paused(self) -> bool:
        if self._runner.scanning or self._runner.cleaning:
            what = "scan" if self._runner.scanning else "cleanup"
            self.said.emit(f"Decisions are paused until the {what} finishes.")
            return True
        return False

    def approve(self, ids: list[int]):
        if not ids or self.paused():
            return
        if len(ids) == 1:
            self._one(ids, frozenset())
            return
        self.said.emit(f"Checking {count(len(ids))}")
        self._desk.submit(lambda a: a.preview(ids), self._several)

    def _one(self, ids, accept):
        self._desk.submit(lambda a: a.approve(ids, accept=accept), partial(self._answer, ids))

    def _answer(self, ids, out):
        if not out.needs:
            self._done(out)
            return
        self._desk.submit(lambda a: a.store.db.execute(
            "SELECT rtrim(d.path,'\\') || '\\' || f.name FROM files f JOIN directories d"
            " ON d.id=f.dir_id WHERE f.id=?", ids).fetchone()[0],
            partial(self._warn, ids, out.needs))

    def _warn(self, ids, needs, path):
        for need in sorted(needs):
            title, text = _WARNINGS[need]
            if not confirm(self._window, title, text.format(path=path), "Approve this file"):
                self.said.emit("Not approved.")
                return
        self._one(ids, frozenset(needs))

    def _several(self, out):
        dialog = BatchDialog(self._window, out)
        agreed = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not agreed:
            self.said.emit("Nothing was approved.")
        elif not self.paused():
            ids = [f["id"] for f in out.files]  # exactly the files that were listed
            self._desk.submit(lambda a: a.approve(ids, batch=True), self._done)

    def _done(self, out):
        said = f"Approved {count(len(out.files))}." if out.files else "Not approved."
        if out.skipped:
            said += f" {out.skipped[0][1]}" if len(out.skipped) == 1 \
                else f" Left out {count(len(out.skipped))}."
        self.said.emit(said)
        self.changed.emit()

    def record(self, work, said: str):
        """Any other decision: reject, exclude, take back or undo."""
        if not self.paused():
            self._desk.submit(work, lambda _: (self.said.emit(said), self.changed.emit()))


class QueuePanel(QFrame):
    """The approved list. Accepts files dragged from the candidates table and nothing else."""
    dropped = Signal(list)

    def __init__(self, loader, source):
        super().__init__(objectName="queue")
        self._source = source
        self.setAcceptDrops(True)
        self.table = PagedTable(
            loader, "queue", ["name", "allocated", "classification", "path"],
            lambda b, s, d, n, o: b.queue(s, d, n, o), sort="allocated", multi=True,
            widths=(125, 105, 140), empty="Drag files here, or select them and press Approve.")
        self.summary = label("", weight=QFont.Weight.DemiBold)
        self.back = QPushButton("Take back")
        self.final = QPushButton("Final review", objectName="primary")
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 12, 14, 12)
        box.addWidget(label("Approved for cleanup", size=12, weight=QFont.Weight.DemiBold,
                            display=True))
        box.addWidget(self.summary)
        box.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addWidget(self.back)
        row.addStretch()
        row.addWidget(self.final)
        box.addLayout(row)
        self.table.loaded.connect(self._summarise)
        self._summarise()

    def _summarise(self):
        total = self.table.total
        self.summary.setText(f"{count(total)}, {human(self.table.size or 0)}" if total
                             else "Nothing approved yet")
        self.final.setEnabled(total > 0)

    def _mark(self, on):
        self.setProperty("dropping", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def _ours(self, event, source) -> bool:
        return source is self._source and event.mimeData().hasFormat(MIME)

    def dragEnterEvent(self, event):
        if self._ours(event, event.source()):
            self._mark(True)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dragLeaveEvent(self, _):
        self._mark(False)

    def dropEvent(self, event):
        self._mark(False)
        self.accept_files(event, event.source())

    def accept_files(self, event, source):
        if not self._ours(event, source):
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        ids = json.loads(bytes(event.mimeData().data(MIME)))
        # Let the drag finish before any question appears on screen.
        QTimer.singleShot(0, lambda: self.dropped.emit(ids))


class FinalReview(QDialog):
    """Everything approved, in one place. The only screen that can start a cleanup."""

    def __init__(self, parent, loader, groups, lapsed, problems):
        super().__init__(parent)
        self.setWindowTitle("Final review")
        self.resize(940, 680)
        files, size = sum(g["files"] for g in groups), sum(g["recoverable"] for g in groups)
        synced = sum(g["synced"] for g in groups)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 18, 20, 18)
        box.setSpacing(10)
        box.addWidget(label(f"{count(files)} approved, {human(size)}", size=16,
                            weight=QFont.Weight.DemiBold, display=True))
        box.addWidget(label("Every file was just checked again and has not changed since the scan.",
                            muted=True))
        if lapsed:
            notice = label(f"{count(len(lapsed))} left the queue because of a change:\n"
                           + "\n".join(f"{p}: {why}" for p, why in lapsed[:5]), wrap=True)
            notice.setObjectName("notice")
            box.addWidget(notice)
        for g in groups:
            r = RULES[g["rule"]]
            box.addWidget(label(f"{r.category}: {count(g['files'])}, {human(g['recoverable'])}. "
                                f"{theme.LEVEL_NAMES[g['classification']]}. {r.consequence}",
                                wrap=True))
        columns = ["name", "allocated", "category", "classification", "path"]
        if synced:
            box.addWidget(label(f"{count(synced)} in OneDrive. Cleaning up also takes these off "
                                "your other devices:", weight=QFont.Weight.DemiBold, wrap=True))
            self.cloud = PagedTable(loader, "final-cloud", columns,
                                    lambda b, s, d, n, o: b.queue(s, d, n, o, synced=True),
                                    sort="allocated")
            box.addWidget(self.cloud, 1)
            self.cloud.reload()
            box.addWidget(label("On this PC only:", weight=QFont.Weight.DemiBold))
        self.table = PagedTable(loader, "final", columns,
                                lambda b, s, d, n, o: b.queue(s, d, n, o, synced=False),
                                sort="allocated", empty="No other files.")
        box.addWidget(self.table, 2)
        self.table.reload()
        if problems:
            notice = label("Cleanup is switched off:\n" + "\n".join(problems), wrap=True)
            notice.setObjectName("notice")
            box.addWidget(notice)
        row = QHBoxLayout()
        row.addWidget(label("Each file is checked once more, then moved to the Recycle Bin. "
                            "Nothing is deleted for good.", muted=True, wrap=True), 1)
        self.cleanup = QPushButton(f"Move {count(files)} to Recycle Bin")
        self.cleanup.setAutoDefault(False)
        self.cleanup.setEnabled(files > 0 and not problems)
        self.cleanup.clicked.connect(lambda: self._confirm(files, size))
        close = QPushButton("Close")
        close.setDefault(True)
        close.clicked.connect(self.reject)
        row.addWidget(self.cleanup)
        row.addWidget(close)
        box.addLayout(row)

    def _confirm(self, files, size):
        if confirm(self, "Move to the Recycle Bin",
                   f"Move {count(files)}, {human(size)}, to the Recycle Bin?\n\nClose programs that "
                   "may be using them first. Files that changed or are in use are skipped. You can "
                   "restore the rest from the Recycle Bin until it is emptied. Windows can be "
                   "set to clear old items from it by itself (Storage Sense).",
                   f"Move {count(files)}"):
            self.accept()


class Review(QWidget):
    confirmed = Signal(list)

    def __init__(self, loader, desk, approver):
        super().__init__()
        self.setObjectName("page")
        self._loader, self._desk, self._approver = loader, desk, approver
        self._filter = {}
        self.candidates = PagedTable(
            loader, "candidates",
            ["name", "allocated", "category", "classification", "reason", "path"], self._query,
            sort="allocated", multi=True, drag=True,
            widths=(165, 105, 155, 140),
            empty="No candidates here. Scan a drive first, or change the filters.")
        self.hidden = PagedTable(loader, "hidden", ["name", "hidden", "path"],
                                 lambda b, s, d, n, o: b.hidden(s, d, n, o), sort="path",
                                 multi=True, empty="You haven't rejected or excluded anything.")
        self.queue_panel = QueuePanel(loader, self.candidates.view)
        self.queue = self.queue_panel.table
        self.details = FileDetails()
        self.status = label("", muted=True)
        self.status.setAccessibleName("Last action")

        self.approve_button = QPushButton("Approve", objectName="primary")
        self.reject_button = QPushButton("Reject")
        self.exclude_button = QPushButton("Exclude folder")
        self.open_button = QPushButton("Show in Explorer")
        self.approve_all_button = QPushButton("Approve category")
        self.undo_button = QPushButton("Undo")
        self.reject_button.setToolTip("Keep this file and stop suggesting it")
        self.exclude_button.setToolTip("Stop suggesting anything in this file's folder")
        self.approve_all_button.setToolTip("Choose a category first. Every file is listed before "
                                           "anything is approved.")

        left = QTabWidget()
        left.addTab(self._with_buttons(self.candidates, self.approve_button, self.reject_button,
                                       self.exclude_button, self.open_button, None,
                                       self.approve_all_button), "Candidates")
        left.addTab(self._with_buttons(self.hidden, self.undo_button, None),
                    "Rejected and excluded")
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.queue_panel)
        split.setStretchFactor(0, 1)
        split.setSizes([620, 400])
        split.setChildrenCollapsible(False)
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 24, 28, 20)
        box.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(label("Review workspace", size=20, weight=QFont.Weight.DemiBold,
                             display=True))
        head.addStretch()
        head.addWidget(self.status)
        box.addLayout(head)
        box.addLayout(self._filters())
        box.addWidget(split, 1)
        box.addWidget(self.details)

        self.candidates.selected.connect(partial(self._selected, self.candidates))
        self.queue.selected.connect(partial(self._selected, self.queue))
        self.hidden.selected.connect(lambda _: self._buttons())
        self.queue_panel.dropped.connect(approver.approve)
        self.approve_button.clicked.connect(lambda: approver.approve(self._ids()))
        self.reject_button.clicked.connect(self._reject)
        self.exclude_button.clicked.connect(self._exclude)
        self.open_button.clicked.connect(self._open)
        self.approve_all_button.clicked.connect(self._approve_all)
        self.undo_button.clicked.connect(self._undo)
        self.queue_panel.back.clicked.connect(self._take_back)
        self.queue_panel.final.clicked.connect(self._final)
        approver.said.connect(lambda text: self.status.setText(text if self.isVisible() else ""))
        self._read_filters()
        self._buttons()

    @staticmethod
    def _with_buttons(table, *buttons):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 8, 0, 0)
        box.addWidget(table, 1)
        row = QHBoxLayout()
        for b in buttons:
            row.addWidget(b) if b else row.addStretch()
        box.addLayout(row)
        return page

    def _filters(self):
        self.category = self._choice("Category", [("All categories", None)] + [
            (r.category, rule) for rule, r in RULES.items()
            if r.classification in (HIGH, REVIEW)])
        self.level = self._choice("Risk", [("Any risk", None)] + [
            (theme.LEVEL_NAMES[v], v) for v in (HIGH, REVIEW)])
        self.size = self._choice("Minimum size", [
            ("Any size", 0), ("Above 1 MB", MB), ("Above 10 MB", 10 * MB),
            ("Above 100 MB", 100 * MB), ("Above 1 GB", 1024 * MB)])
        self.name = self._text("Name contains")
        self.folder = self._text("Folder contains")
        self.extension = self._text("Extension")
        self.extension.setMaximumWidth(110)
        self.everything = QCheckBox("Include personal files")
        self.everything.setToolTip("Also show files that are never suggested but that you may "
                                   "still choose, such as your own videos")
        self.everything.toggled.connect(lambda _: self._filtered())
        rows, first, second = QVBoxLayout(), QHBoxLayout(), QHBoxLayout()
        for w in (self.name, self.folder):
            first.addWidget(w, 1)
        first.addWidget(self.extension)
        for w in (self.category, self.level, self.size, self.everything):
            second.addWidget(w)
        second.addStretch()
        rows.addLayout(first)
        rows.addLayout(second)
        self._pause = QTimer(self, singleShot=True, interval=250)
        self._pause.timeout.connect(self._filtered)
        return rows

    def _choice(self, name, items):
        c = Choice()
        c.setAccessibleName(name)
        for text, data in items:
            c.addItem(text, data)
        c.currentIndexChanged.connect(lambda _: self._filtered())
        return c

    def _text(self, name):
        w = QLineEdit()
        w.setPlaceholderText(name)
        w.setAccessibleName(name)
        w.textChanged.connect(lambda _: self._pause.start())
        return w

    def _read_filters(self):
        self._filter = {"text": self.name.text().strip(), "folder": self.folder.text().strip(),
                        "ext": self.extension.text().strip(), "rule": self.category.currentData(),
                        "classification": self.level.currentData(),
                        "min_size": self.size.currentData(),
                        "everything": self.everything.isChecked()}

    def _filtered(self):
        self._read_filters()
        self._buttons()
        self.candidates.reload()

    def _query(self, b, sort, descending, limit, offset):
        scans = b.shown_scans()
        if not scans:
            return Page([], 0)
        return b.files(FileQuery(scans, candidates=True, sort=sort, descending=descending,
                                 **self._filter), limit, offset)

    def refresh(self):
        """Show the current state without losing your place."""
        for table in (self.candidates, self.queue, self.hidden):
            table.refresh()

    # selection ---------------------------------------------------------------
    def _ids(self):
        return [r["id"] for r in self.candidates.chosen()]

    def _buttons(self):
        n = len(self.candidates.chosen())
        self.approve_button.setEnabled(n > 0)
        self.approve_button.setText(f"Approve {n}" if n > 1 else "Approve")
        self.reject_button.setEnabled(n > 0)
        self.exclude_button.setEnabled(n == 1)
        self.open_button.setEnabled(n == 1)
        rule = self._filter.get("rule")
        # Whole categories only for files the rules suggest, never for personal ones.
        self.approve_all_button.setEnabled(bool(rule) and RULES[rule].suggested)
        self.undo_button.setEnabled(bool(self.hidden.chosen()))
        self.queue_panel.back.setEnabled(bool(self.queue.chosen()))

    def _selected(self, table, row):
        self._buttons()
        if row is None:
            if not self.candidates.chosen() and not self.queue.chosen():
                self.details.show_file(None)
            return
        other = self.queue if table is self.candidates else self.candidates
        other.clear_choice()
        self.details.show_file(row)
        self._loader.submit("in-use", lambda b: winfs.in_use(row["path"]),
                            self.details.show_in_use)

    # actions -----------------------------------------------------------------
    def _reject(self):
        ids = self._ids()
        self._approver.record(lambda a: a.reject(ids), f"Rejected {count(len(ids))}.")

    def _exclude(self):
        folder = os.path.dirname(self.candidates.chosen()[0]["path"])
        if confirm(self.window(), "Exclude this folder",
                   f"{folder}\n\nNothing in this folder or below it will be suggested again, and "
                   "any approvals there are taken back. You can undo this.", "Exclude folder"):
            self._approver.record(lambda a: a.exclude(folder), "Folder excluded.")

    def _open(self):
        try:
            winfs.show_in_windows_explorer(self.candidates.chosen()[0]["path"])
        except OSError as e:
            self.status.setText(f"Could not open the folder: {e.strerror or e}")

    def _approve_all(self):
        query = FileQuery((), candidates=True, **{**self._filter, "everything": False})
        self.status.setText("Listing the category")
        self._loader.submit("category", lambda b: b.candidate_ids(query), self._approver.approve)

    def _take_back(self):
        ids = [r["decision"] for r in self.queue.chosen()]
        self._approver.record(lambda a: a.withdraw(ids), f"Took back {count(len(ids))}.")

    def _undo(self):
        rows = self.hidden.chosen()

        def undo(a):
            for r in rows:
                (a.undo_rejection if r["hidden"] == "Rejected file" else a.undo_exclusion)(r["id"])
        self._approver.record(undo, "Undone. These can be suggested again.")

    def _final(self):
        if self._approver.paused():
            return
        self.status.setText("Checking every approved file again")
        self._desk.final_check(self._show_final)

    def _show_final(self, checked):
        lapsed, ids, problems = checked
        if self._approver.busy():
            problems = [*problems, "Another task is still running. Wait for it to finish."]

        def show(groups):
            if sum(g["files"] for g in groups) != len(ids):
                self.status.setText("The queue changed meanwhile. Open the final review again.")
                return
            self.status.setText(f"{count(len(lapsed))} left the queue." if lapsed else "")
            if lapsed:
                self.refresh()
            dialog = FinalReview(self.window(), self._loader, groups, lapsed, problems)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            if dialog.exec() == QDialog.DialogCode.Accepted and not self._approver.busy():
                self.confirmed.emit(ids)  # exactly what the dialog showed
        self._loader.submit("final-groups", lambda b: b.queue_groups(), show)
