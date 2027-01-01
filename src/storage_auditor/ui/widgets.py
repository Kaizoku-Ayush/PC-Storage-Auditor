"""Shared pieces: drive strip, bar list, filters, paged table and file details."""
import html
import json
import os
from datetime import datetime

from PySide6.QtCore import (QAbstractTableModel, QEvent, QItemSelectionModel, QMimeData, QModelIndex,
                            QPointF, QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton, QSizePolicy, QTableView,
                               QToolTip, QVBoxLayout, QWidget)

from shiboken6 import isValid

from ..classifier import RULES
from ..cleanup.summary import STATUS
from ..kinds import KIND_OF, KINDS
from ..report import human, visible
from . import theme

PAGE = 100
MIME = "application/x-storage-auditor-files"  # ids only, useless to other programs
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def label(text="", *, size=10.0, weight=QFont.Weight.Normal, muted=False, display=False,
          wrap=False) -> QLabel:
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)  # file names must never be treated as markup
    w.setFont(theme.font(size, weight, display))
    w.setWordWrap(wrap)
    if muted:
        w.setObjectName("muted")
    return w


def when(ns: int | None) -> str:
    try:
        return f"{datetime.fromtimestamp(ns / 1e9):%d %b %Y}" if ns else ""
    except (OSError, OverflowError, ValueError):
        return "invalid date"


def moment(seconds: float) -> str:
    return f"{datetime.fromtimestamp(seconds):%d %b %Y, %H:%M}"


class DriveStrip(QWidget):
    """A whole drive drawn to scale, left to right, ending in free space."""

    def __init__(self, drive: str, total: int, free: int, groups: dict | None):
        super().__init__()
        self.total = total
        t = theme.current()
        named = groups or {}
        parts = [(g, named.get(g, 0), QColor(c)) for g, c in zip(theme.GROUP_ORDER, t.series)]
        seen = sum(named.values())
        used = total - free
        parts.append(("Unrecognised", named.get("Unrecognised", 0), QColor(t.muted)))
        parts.append(("Not scanned or not visible" if groups else "Used", max(used - seen, 0),
                      QColor(t.unseen)))
        self.parts = [p for p in parts if p[1] > 0]
        self.free = free
        self._hover = -1

        box = QVBoxLayout(self)
        box.setContentsMargins(20, 16, 20, 18)
        box.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(label(f"{drive} drive", size=15, weight=QFont.Weight.DemiBold, display=True))
        head.addStretch()
        head.addWidget(label(f"{human(used)} used of {human(total)}, {human(free)} free", size=11))
        box.addLayout(head)
        self.bar = QWidget()
        self.bar.setFixedHeight(38)
        self.bar.setMouseTracking(True)
        self.bar.installEventFilter(self)
        described = ", ".join(f"{n} {human(s)}" for n, s, _ in self.parts)
        self.bar.setAccessibleName(f"{drive} drive: {described}, free {human(free)}")
        box.addWidget(self.bar)
        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(6)
        entries = [*self.parts, ("Free", free, QColor(t.track))]
        for i, (name, size, colour) in enumerate(entries):
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(_Swatch(colour))
            row.addWidget(label(name))
            row.addStretch()
            row.addWidget(label(human(size), weight=QFont.Weight.DemiBold))
            grid.addLayout(row, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        box.addLayout(grid)
        self.setObjectName("panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

    def _spans(self):
        x, width = 0.0, self.bar.width()
        for name, size, colour in self.parts:
            w = size / self.total * width
            yield x, w, name, size, colour
            x += w

    def eventFilter(self, obj, event):
        if obj is self.bar and event.type() == QEvent.Type.Paint:
            self._paint()
            return True
        if obj is self.bar and event.type() == QEvent.Type.MouseMove:
            x = event.position().x()
            hit = next(((n, s) for a, w, n, s, _ in self._spans() if a <= x < a + w),
                       ("Free", self.free))
            QToolTip.showText(event.globalPosition().toPoint(),
                              f"{hit[0]}: {human(hit[1])} ({hit[1] / self.total:.1%} of the drive)")
        return super().eventFilter(obj, event)

    def _paint(self):
        p = QPainter(self.bar)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        whole = QRectF(0, 0, self.bar.width(), self.bar.height())
        clip = QPainterPath()
        clip.addRoundedRect(whole, 4, 4)
        p.setClipPath(clip)
        p.fillRect(whole, QColor(theme.current().track))
        for x, w, _, _, colour in self._spans():
            p.fillRect(QRectF(x, 0, max(w - 2, 1), whole.height()), colour)  # 2px gap
        p.end()


class _Swatch(QWidget):
    def __init__(self, colour: QColor):
        super().__init__()
        self._colour = colour
        self.setFixedSize(12, 12)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(self._colour)
        p.setPen(QColor(theme.current().muted) if self._colour.name() == theme.current().track
                 else Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0.5, 0.5, 11, 11), 2, 2)


class BarList(QWidget):
    """Named horizontal bars with a value at each tip."""

    def __init__(self):
        super().__init__()
        self.setObjectName("scrolled")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._rows = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def set_rows(self, rows: list[tuple[str, int, str]]):
        """(name, value, note shown on hover)"""
        self._rows = rows
        self.setAccessibleName("; ".join(f"{n}: {human(v)}" for n, v, _ in rows))
        self.setMinimumHeight(len(rows) * 30 + 8)
        self.setMouseTracking(True)
        self.update()

    def paintEvent(self, _):
        if not self._rows:
            return
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(theme.font(10))
        metrics = QFontMetrics(p.font())
        names = max(metrics.horizontalAdvance(r[0]) for r in self._rows) + 16
        values = max(metrics.horizontalAdvance(human(r[1])) for r in self._rows) + 16
        room = max(self.width() - names - values, 40)
        top = max(r[1] for r in self._rows) or 1
        for i, (name, value, _) in enumerate(self._rows):
            y = i * 30 + 4
            p.setPen(QColor(t.ink))
            p.drawText(QRectF(0, y, names, 26), Qt.AlignmentFlag.AlignVCenter, name)
            w = max(value / top * room, 1)
            bar = QPainterPath()
            bar.addRoundedRect(QRectF(names - 4, y + 5, w + 4, 16), 4, 4)
            p.save()
            p.setClipRect(QRectF(names, y, w + 1, 26))  # square at the baseline
            p.fillPath(bar, QColor(t.bar))
            p.restore()
            p.drawText(QRectF(names + w + 8, y, values, 26), Qt.AlignmentFlag.AlignVCenter,
                       human(value))

    def mouseMoveEvent(self, event):
        i = int((event.position().y() - 4) // 30)
        if 0 <= i < len(self._rows):
            name, value, note = self._rows[i]
            QToolTip.showText(event.globalPosition().toPoint(), f"{name}: {human(value)}\n{note}")


class Choice(QComboBox):
    """A drop-down with an arrow that matches the theme."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(theme.current().muted), 1.6))
        x, y = self.width() - 16, self.height() / 2 - 2
        p.drawPolyline([QPointF(x - 4, y), QPointF(x, y + 4), QPointF(x + 4, y)])


class FilterBar(QWidget):
    """One row of filters. Waits for a pause in typing before asking the database."""
    changed = Signal()

    def __init__(self, sizes: tuple[tuple[str, int], ...] = ()):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.text = QLineEdit()
        self.text.setPlaceholderText("Name contains")
        self.text.setClearButtonEnabled(True)
        self.text.setAccessibleName("Name contains")
        self.kind = self._combo("Kind of file", [("All kinds", None),
                                                 *((k, k) for k in (*KINDS, "Other"))])
        self.level = self._combo("Safety", [("Any safety level", None),
                                            *((v, k) for k, v in theme.LEVEL_NAMES.items())])
        row.addWidget(self.text, 1)
        row.addWidget(self.kind)
        self.size = self._combo("Minimum size", list(sizes)) if sizes else None
        if self.size:
            row.addWidget(self.size)
        row.addWidget(self.level)
        self._pause = QTimer(self, singleShot=True, interval=250)
        self._pause.timeout.connect(self.changed)
        self.text.textChanged.connect(lambda _: self._pause.start())

    def _combo(self, name, items):
        c = Choice()
        c.setAccessibleName(name)
        for text, data in items:
            c.addItem(text, data)
        c.currentIndexChanged.connect(lambda _: self.changed.emit())
        return c

    def values(self) -> dict:
        out = {"text": self.text.text().strip(), "kind": self.kind.currentData(),
               "classification": self.level.currentData()}
        if self.size:
            out["min_size"] = self.size.currentData()
        return out


def _level_cell(row, role):
    level = row.get("classification")
    if not level:
        return None
    return theme.LEVEL_NAMES[level] if role == Qt.ItemDataRole.DisplayRole \
        else theme.level_icon(level)


# key -> (heading, text for a row, right-aligned, starting width)
COLUMNS = {
    "name": ("Name", lambda r: r["name"], False, 260),
    "size": ("Size", lambda r: human(r["size"]), True, 90),
    "allocated": ("Size on disk", lambda r: human(r["allocated"]), True, 105),
    "files": ("Files", lambda r: f"{r['files']:,}" if r.get("type") != "file" else "", True, 85),
    "mtime_ns": ("Modified", lambda r: when(r["mtime_ns"]), False, 105),
    "ext": ("Kind", lambda r: KIND_OF.get(r["ext"], "Other") if r["ext"] is not None
            else "Folder", False, 150),
    "classification": ("Safety", None, False, 140),
    "category": ("Category", lambda r: RULES[r["rule"]].category, False, 165),
    "reason": ("Why", lambda r: RULES[r["rule"]].reason, False, 260),
    "copies": ("Copies", lambda r: f"{r['copies']:,}", True, 75),
    "extra": ("Extra space", lambda r: human(r["extra"]), True, 105),
    "hidden": ("Your decision", lambda r: r["hidden"], False, 130),
    "decided": ("Your decision", lambda r: {"approved": "Approved", "rejected": "Rejected"}.get(
        r["decided"], ""), False, 110),
    "started": ("Started", lambda r: moment(r["started"]), False, 150),
    "status": ("Result", lambda r: STATUS[r["status"]], False, 210),
    "moved": ("Moved", lambda r: f"{r['moved']:,}", True, 85),
    "moved_size": ("Size moved", lambda r: human(r["moved_size"]), True, 110),
    "skipped": ("Skipped", lambda r: f"{r['skipped']:,}", True, 90),
    "state": ("Result", lambda r: {"moved": "In Recycle Bin", "uncertain": "Check yourself",
                                   "moving": "Moving"}.get(r["state"], r["state"].capitalize()),
              False, 130),
    "outcome": ("Details", lambda r: r["reason"] or (
        f"As {os.path.basename(r['bin_path'])}" if r["bin_path"] else ""), False, 300),
    "ts": ("When", lambda r: moment(r["ts"]), False, 150),
    "event": ("What happened", lambda r: r["event"].replace("_", " ").capitalize(), False, 180),
    "detail": ("Details", lambda r: r["detail"], False, 500),
    "path": ("Location", lambda r: os.path.dirname(r["path"]), False, 420),
}


_WITH_TOOLTIP = {"name", "path", "reason", "outcome", "detail"}


class _Model(QAbstractTableModel):
    def __init__(self, columns, drag=False):
        super().__init__()
        self.columns, self.rows, self._drag = columns, [], drag

    def flags(self, index):
        drag = Qt.ItemFlag.ItemIsDragEnabled if self._drag else Qt.ItemFlag.NoItemFlags
        return super().flags(index) | drag

    def mimeTypes(self):
        return [MIME]

    def mimeData(self, indexes):
        mime = QMimeData()
        ids = [self.rows[r]["id"] for r in sorted({i.row() for i in indexes})]
        mime.setData(MIME, json.dumps(ids).encode())
        return mime

    def supportedDragActions(self):
        return Qt.DropAction.CopyAction

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return COLUMNS[self.columns[section]][0]
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return _RIGHT if COLUMNS[self.columns[section]][2] else Qt.AlignmentFlag.AlignLeft
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row, key = self.rows[index.row()], self.columns[index.column()]
        if key == "classification":
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.DecorationRole):
                return _level_cell(row, role)
            return None
        _, text, right, _ = COLUMNS[key]
        if role == Qt.ItemDataRole.DisplayRole:
            return visible(text(row) or "")
        if role == Qt.ItemDataRole.ToolTipRole and key in _WITH_TOOLTIP:
            full = (row.get("path") or row["name"]) if key in ("name", "path") else text(row)
            return html.escape(visible(full))
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _RIGHT if right else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.FontRole and key == "name" and row.get("type") == "folder":
            return theme.font(10, QFont.Weight.DemiBold)
        return None

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class PagedTable(QWidget):
    """A table that only ever holds one page of rows; the database sorts and filters."""
    selected = Signal(object)
    opened = Signal(object)
    loaded = Signal()

    def __init__(self, loader, channel, columns, query, *, sort="size", empty="Nothing matches.",
                 multi=False, drag=False, widths=()):
        """query(browser, sort, descending, limit, offset) -> Page"""
        super().__init__()
        self._loader, self._channel, self._query = loader, channel, query
        self._sort, self._descending, self._offset = sort, True, 0
        self._empty, self.total, self.loaded_once = empty, 0, False
        self.size = None
        self.model = _Model(columns, drag)
        v = self.view = QTableView()
        v.setModel(self.model)
        v.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        v.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi
                           else QAbstractItemView.SelectionMode.SingleSelection)
        if drag:
            v.setDragEnabled(True)
            v.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
            v.setDefaultDropAction(Qt.DropAction.CopyAction)
        v.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.setShowGrid(False)
        v.setWordWrap(False)
        v.setTabKeyNavigation(False)
        v.verticalHeader().hide()
        v.verticalHeader().setDefaultSectionSize(30)
        h = v.horizontalHeader()
        h.setHighlightSections(False)
        h.setSectionsClickable(True)
        h.setSortIndicatorShown(True)
        for i, key in enumerate(columns):
            v.setColumnWidth(i, COLUMNS[key][3])
        for i, width in enumerate(widths):
            v.setColumnWidth(i, width)
        h.setStretchLastSection(True)
        h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        h.setSortIndicator(columns.index(sort), Qt.SortOrder.DescendingOrder)
        h.sectionClicked.connect(self._sort_by)
        v.selectionModel().selectionChanged.connect(self._selection)
        v.activated.connect(lambda index: self.activate_row(index.row()))
        self.status = label(muted=True, wrap=True)
        self.previous = QPushButton("Previous")
        self.next = QPushButton("Next")
        self.previous.clicked.connect(lambda: self._turn(-PAGE))
        self.next.clicked.connect(lambda: self._turn(PAGE))
        foot = QHBoxLayout()
        foot.addWidget(self.status, 1)
        foot.addWidget(self.previous)
        foot.addWidget(self.next)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(v, 1)
        box.addLayout(foot)
        self._buttons()

    @property
    def rows(self):
        return self.model.rows

    def reload(self):
        self._offset = 0
        self._load()

    def refresh(self):
        """Read the same page again."""
        self._load()

    def _load(self):
        self.status.setText("Loading")
        sort, descending, offset, query = self._sort, self._descending, self._offset, self._query
        self._loader.submit(self._channel, lambda b: query(b, sort, descending, PAGE, offset),
                            self._show, self._fail)

    def _show(self, page):
        if not isValid(self.view):
            return  # its dialog was closed while this was loading
        if not page.rows and self._offset:
            self._turn(-PAGE)  # the last row of this page has just gone
            return
        self.model.set_rows(page.rows)
        self.view.scrollToTop()
        self.total, self.size, self.loaded_once = page.total, page.size, True
        first = self._offset + 1
        freed = f", {human(page.size)} could be freed" if page.size else ""
        self.status.setText(f"{first:,} to {self._offset + len(page.rows):,} of {page.total:,}{freed}"
                            if page.rows else self._empty)
        self._buttons()
        self.selected.emit(None)
        self.loaded.emit()

    def _fail(self, error):
        self.model.set_rows([])
        self.total = 0
        self.status.setText(f"Could not read the scan results: {error}")
        self._buttons()

    def _buttons(self):
        self.previous.setEnabled(self._offset > 0)
        self.next.setEnabled(self._offset + PAGE < self.total)

    def _turn(self, by):
        self._offset = max(0, self._offset + by)
        self._load()

    def _sort_by(self, section):
        key = self.model.columns[section]
        self._descending = not self._descending if key == self._sort \
            else key not in ("name", "path", "ext", "classification")
        self._sort = key
        order = Qt.SortOrder.DescendingOrder if self._descending else Qt.SortOrder.AscendingOrder
        self.view.horizontalHeader().setSortIndicator(section, order)
        self.reload()

    def _selection(self, *_):
        chosen = self.chosen()
        self.selected.emit(chosen[-1] if chosen else None)

    def chosen(self) -> list[dict]:
        return [self.rows[i.row()] for i in self.view.selectionModel().selectedRows()]

    def clear_choice(self):
        self.view.clearSelection()

    def select_rows(self, rows):
        self.clear_choice()
        flags = QItemSelectionModel.SelectionFlag
        for row in rows:
            self.view.selectionModel().select(self.model.index(row, 0), flags.Select | flags.Rows)

    def select_row(self, row):
        self.view.selectRow(row)

    def activate_row(self, row):
        self.opened.emit(self.rows[row])


class FileDetails(QFrame):
    """Everything recorded about one file, and why it was classified as it was."""

    def __init__(self):
        super().__init__()
        self.setObjectName("panel")
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(18, 14, 18, 14)
        self._body = self._use = None
        self._lines = []
        self.show_file(None)

    def plain_text(self) -> str:
        return "\n".join(self._lines)

    def show_file(self, f: dict | None):
        if self._body:
            self._body.hide()
            self._box.removeWidget(self._body)
            self._body.deleteLater()
        self._body = QWidget()
        grid = QGridLayout(self._body)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(5)
        self._box.addWidget(self._body)
        self._lines, self._use = [], None
        if f is None:
            grid.addWidget(label("Select a file to see what it is and how it was classified.",
                                 muted=True), 0, 0)
            return
        level = f["classification"]
        left = [("Size", f"{human(f['size'])}, {human(f['allocated'])} on disk"),
                ("Modified", when(f["mtime_ns"])), ("Created", when(f["ctime_ns"])),
                ("Last opened", f"{when(f['atime_ns'])} (unreliable, not used as evidence)"),
                ("Kind", f"{KIND_OF.get(f['ext'], 'Other')} {f['ext']}".strip())]
        right = []
        if level:
            r = RULES[f["rule"]]
            right = [("Safety", f"{theme.LEVEL_NAMES[level]}, {r.category}"),
                     ("Confidence", f"{r.confidence}%" if r.confidence else "None"),
                     ("Why", r.reason), ("If it were gone", r.consequence),
                     ("Belongs to", r.owner or "Not identified")]
        if f["synced"]:
            right.append(("OneDrive", "Synced. Changes here reach the cloud and other devices."))
        if f["cloud_only"]:
            right.append(("OneDrive" if f["synced"] else "Cloud", "Online only, not on this PC."))
        if (f["links"] or 1) > 1:
            right.append(("Hard links", f"{f['links']} names share this data."))
        places = [(0, 0, 3, "Path", f["path"])]
        places += [(i, 0, 1, *field) for i, field in enumerate(left, 1)]
        places += [(i, 2, 1, *field) for i, field in enumerate(right, 1)]
        for i, column, span, name, value in places:
            value = visible(value)
            text = label(value, wrap=True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                         | Qt.TextInteractionFlag.TextSelectableByKeyboard)
            grid.addWidget(label(name, muted=True), i, column, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(text, i, column + 1, 1, span, Qt.AlignmentFlag.AlignTop)
            self._lines.append(f"{name}: {value}")
        self._use = label("", muted=True)
        grid.addWidget(self._use, len(left) + 1, 0, 1, 4)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(3, 3)

    def show_in_use(self, in_use: bool | None):
        if self._use:
            self._use.setText({True: "In use: a program has this file open right now.",
                               False: "Not locked by a program right now."}.get(
                                   in_use, "Windows would not say whether it is in use."))

    def sizeHint(self):
        return QSize(600, 190)
