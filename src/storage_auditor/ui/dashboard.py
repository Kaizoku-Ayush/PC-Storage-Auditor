"""Drives at a glance, what the last scans found, and the three scan phases."""
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from ..classifier import RULES
from ..report import drive_usage, human
from .widgets import Choice, DriveStrip, label

PHASES = {1: ("Your folders and temporary files", "Downloads, Desktop, Documents, media and "
              "temporary folders on C:"),
          2: ("All of C:", "Everything readable on C:, including programs and their caches"),
          3: ("Inventory of Z:", "Sizes only. Nothing on Z: is ever suggested for cleanup")}
SPEEDS = (("Gentle, for while you work or play", "low"), ("Normal", "normal"),
          ("Fast, uses more of the PC", "high"))


def _suggested(overview, level) -> int:
    return sum(r["recoverable"] for r in overview["rules"]
               if r["rule"] in RULES and RULES[r["rule"]].suggested
               and RULES[r["rule"]].classification == level)


class Dashboard(QWidget):
    def __init__(self, loader, runner, policy):
        super().__init__()
        self.setObjectName("page")
        self._loader, self._runner, self._policy = loader, runner, policy
        self.ready, self.strips, self._figures, self._phases = False, [], {}, {}
        self._expected, self._stopping = {}, False

        inner = QWidget(objectName="scrolled")
        scroll = QScrollArea(widgetResizable=True)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        box = QVBoxLayout(inner)
        box.setContentsMargins(28, 24, 28, 28)
        box.setSpacing(16)
        box.addWidget(label("Dashboard", size=20, weight=QFont.Weight.DemiBold, display=True))
        self.message = QLabel(objectName="notice", wordWrap=True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.message)
        self._strip_box = QVBoxLayout()
        self._strip_box.setSpacing(12)
        box.addLayout(self._strip_box)
        box.addWidget(self._build_figures())
        box.addWidget(self._build_scans())
        box.addStretch()

        runner.progress.connect(self._progress)
        runner.classifying.connect(self._classifying)
        runner.finished.connect(self._finished)
        runner.changed.connect(self._allow)
        self.refresh()

    # layout ------------------------------------------------------------------
    def _build_figures(self):
        panel = QFrame(objectName="panel")
        row = QHBoxLayout(panel)
        row.setContentsMargins(20, 14, 20, 14)
        for key, name in (("files", "Files scanned"), ("high", "Could free, high confidence"),
                          ("review", "Could free, needs your review"),
                          ("candidates", "Suggested files"), ("protected", "Protected or unknown")):
            column = QVBoxLayout()
            column.setSpacing(2)
            value = label("", size=15, weight=QFont.Weight.DemiBold, display=True)
            column.addWidget(value)
            column.addWidget(label(name, muted=True))
            self._figures[key] = value
            row.addLayout(column, 1)
        return panel

    def _build_scans(self):
        panel = QFrame(objectName="panel")
        box = QVBoxLayout(panel)
        box.setContentsMargins(20, 16, 20, 18)
        box.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(label("Scans", size=13, weight=QFont.Weight.DemiBold, display=True))
        head.addStretch()
        head.addWidget(label("Speed", muted=True))
        self.speed = Choice()
        self.speed.setAccessibleName("Scan speed")
        for text, level in SPEEDS:
            self.speed.addItem(text, level)
        head.addWidget(self.speed)
        box.addLayout(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        for phase, (title, about) in PHASES.items():
            text = QVBoxLayout()
            text.setSpacing(1)
            text.addWidget(label(f"{phase}. {title}", weight=QFont.Weight.DemiBold))
            text.addWidget(label(about, muted=True, wrap=True))
            state = label("", muted=True)
            button = QPushButton("Start scan")
            button.setAccessibleName(f"Start phase {phase} scan")
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(150)
            button.clicked.connect(lambda _=False, p=phase: self._start(p))
            grid.addLayout(text, phase, 0)
            grid.addWidget(state, phase, 1)
            grid.addWidget(button, phase, 2)
            self._phases[phase] = {"state": state, "button": button, "scan_id": None,
                                   "allowed": False}
        grid.setColumnStretch(0, 1)
        box.addLayout(grid)
        self.live = QWidget()
        live = QVBoxLayout(self.live)
        live.setContentsMargins(0, 6, 0, 0)
        self.bar = QProgressBar(textVisible=False)
        self.counts = label("")
        self.where = label("", muted=True)
        self.where.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.stop = QPushButton("Stop scan")
        self.stop.clicked.connect(self._stop)
        row = QHBoxLayout()
        row.addWidget(self.counts)
        row.addWidget(self.where, 1)
        row.addWidget(self.stop)
        live.addWidget(self.bar)
        live.addLayout(row)
        self.live.hide()
        box.addWidget(self.live)
        return panel

    def figure(self, key) -> str:
        return self._figures[key].text()

    def phase_button(self, phase) -> QPushButton:
        return self._phases[phase]["button"]

    # data --------------------------------------------------------------------
    def refresh(self):
        self.ready = False
        drives = list(self._policy.drives)

        def read(b):
            usage = {}
            for d in drives:
                try:
                    usage[d] = drive_usage(d + "\\")
                except OSError:
                    usage[d] = None
            phases = b.phases()
            last = {p: b.overview(v["shown"]["id"])["summary"]["directories"]
                    for p, v in phases.items() if v["shown"]}
            return usage, phases, [b.overview(s) for s in b.shown_scans()], last

        self._loader.submit("dashboard", read, self._show, self._failed)

    def _failed(self, error):
        self._tell(f"Could not read the scan results: {error}")

    def _tell(self, text):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def _show(self, data):
        usage, phases, overviews, self._expected = data
        for s in self.strips:
            self._strip_box.removeWidget(s)
            s.deleteLater()
        by_drive = {o["drive"]: o["groups"] for o in overviews}
        self.strips, missing = [], []
        for drive, sizes in usage.items():
            if sizes is None:
                missing.append(drive)
                continue
            strip = DriveStrip(drive, *sizes, by_drive.get(drive))
            self._strip_box.addWidget(strip)
            self.strips.append(strip)
        rules = [r for o in overviews for r in o["rules"]]
        known = [(RULES[r["rule"]], r) for r in rules if r["rule"] in RULES]
        values = {
            "files": f"{sum(o['summary']['files'] for o in overviews):,}",
            "high": human(sum(_suggested(o, "high") for o in overviews)),
            "review": human(sum(_suggested(o, "review") for o in overviews)),
            "candidates": f"{sum(r['files'] for k, r in known if k.suggested):,}",
            "protected": f"{sum(r['files'] for k, r in known if k.classification in ('protected', 'unknown')):,}"}
        for key, value in values.items():
            self._figures[key].setText(value if overviews else "None yet")
        self._show_phases(phases)
        if not overviews:
            self._tell("Nothing has been scanned yet. Start with Phase 1 below. Scanning only "
                       "reads; it never changes your files.")
        else:
            self._tell(f"{' and '.join(missing)} not available right now." if missing else "")
        self.ready = True

    def _show_phases(self, phases):
        for phase, v in phases.items():
            w, last = self._phases[phase], v["last"]
            unfinished = last and (last["status"] != "completed" or not last["classified"])
            w["scan_id"] = last["id"] if unfinished else None
            allowed = phase == 1 or phases[phase - 1]["ever_completed"]
            if unfinished and last["status"] == "completed":
                state, action = "Scanned, not classified yet", "Finish classifying"
            elif unfinished:
                state, action = "Stopped part way", "Continue scan"
            elif last:
                done = datetime.fromtimestamp(last["finished"])
                state, action = f"Finished {done:%d %b %Y, %H:%M}", "Scan again"
            else:
                state = "Not scanned yet" if allowed else f"Needs phase {phase - 1} first"
                action = "Start scan"
            w["state"].setText(state)
            w["button"].setText(action)
            w["button"].setObjectName("primary" if allowed and not last else "")
            w["button"].style().polish(w["button"])
            w["allowed"] = allowed
        self._allow()

    def _allow(self):
        """One job at a time: no new scan while another scan or comparison runs."""
        for w in self._phases.values():
            w["button"].setEnabled(w["allowed"] and not self._runner.busy)

    # scanning ----------------------------------------------------------------
    def _start(self, phase):
        if self._runner.busy:
            return
        self._runner.start(phase, self.speed.currentData(), self._phases[phase]["scan_id"])
        self._stopping = False
        for w in self._phases.values():
            w["button"].setEnabled(False)
        self.speed.setEnabled(False)
        self._phases[phase]["state"].setText("Scanning")
        expected = self._expected.get(phase, 0) if not self._phases[phase]["scan_id"] else 0
        self.bar.setRange(0, expected)  # 0 shows a moving bar when there is nothing to go by
        self.bar.setValue(0)
        self.counts.setText("Starting")
        self.where.setText("")
        self.stop.setEnabled(True)
        self.live.show()

    def _progress(self, p):
        if self._stopping:
            return
        done = ""
        if self.bar.maximum():
            self.bar.setValue(min(p.directories, self.bar.maximum() - 1))
            done = f", about {min(p.directories / self.bar.maximum(), 0.99):.0%}"
        self.counts.setText(f"{p.files:,} files in {p.directories:,} folders{done}")
        self.where.setText(p.path)

    def _classifying(self):
        self.bar.setRange(0, 0)
        self.counts.setText("Working out what each file is. A whole drive can take a minute or two.")
        self.where.setText("")

    def _stop(self):
        self._stopping = True
        self._runner.cancel()
        self.stop.setEnabled(False)
        self.counts.setText("Stopping. Progress so far is saved.")
        self.where.setText("")

    def _finished(self, status, message):
        self.live.hide()
        self.speed.setEnabled(True)
        self.refresh()
        if message:
            # refresh() clears the notice when it lands, so put the problem back afterwards.
            self._loader.submit("dashboard-note", lambda b: message, self._tell)
