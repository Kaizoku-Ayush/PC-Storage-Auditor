"""Run one scan at a time on a background thread."""
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from ..analysis import analyze
from ..cleanup.gate import Closed
from ..cleanup.run import run
from ..duplicates import find_duplicates
from ..policy import Policy, PolicyError, check_phase_order, phase_roots
from ..scanner import create_scan, run_scan
from ..store import Store, shown_scans


class ScanRunner(QObject):
    progress = Signal(object)
    classifying = Signal()
    finished = Signal(str, str)  # status, message
    compared = Signal(int, object)  # groups, bytes read
    duplicates_finished = Signal(str, str)
    cleaned = Signal(int, int)  # files dealt with, files confirmed
    cleanup_finished = Signal(str)  # why nothing was moved, or empty
    changed = Signal()  # busy or idle

    def __init__(self, db_path: str, policy: Policy):
        super().__init__()
        self._path, self._policy = db_path, policy
        self._thread, self._job = None, None
        self._cancel = threading.Event()
        self.phase = None

    @property
    def busy(self) -> bool:
        return self._job is not None

    @property
    def scanning(self) -> bool:
        return self._job == "scan"

    @property
    def comparing(self) -> bool:
        return self._job == "duplicates"

    def start(self, phase: int, intensity: str, scan_id: int | None = None):
        """Start a phase, or carry on with an unfinished or unclassified scan of it."""
        if self.busy:
            return
        self.phase = phase
        self._begin("scan", self._run, phase, intensity, scan_id)

    def start_duplicates(self, intensity: str):
        """Compare the files of the scans being shown."""
        if not self.busy:
            self._begin("duplicates", self._compare, intensity)

    @property
    def cleaning(self) -> bool:
        return self._job == "cleanup"

    def start_cleanup(self, decision_ids: list[int]):
        """Move exactly these approvals. Called only from the final confirmation."""
        if not self.busy:
            self._begin("cleanup", self._clean, list(decision_ids))

    def _begin(self, job, work, *args):
        self._cancel.clear()
        self._job = job
        self._thread = threading.Thread(target=work, args=args, name=job, daemon=True)
        self._thread.start()
        self.changed.emit()

    def cancel(self):
        self._cancel.set()

    def wait(self, seconds: float):
        if self._thread:
            self._thread.join(seconds)

    def _run(self, phase, intensity, scan_id):
        status, message, store = "failed", "", None
        try:
            store = Store(self._path)
            if scan_id is None:
                check_phase_order(store, phase)
                scan_id = create_scan(store, self._policy, phase,
                                      phase_roots(phase, self._policy))
            last = 0.0

            def report(p):
                nonlocal last
                if time.monotonic() - last > 0.1:
                    last = time.monotonic()
                    self.progress.emit(p)

            status = run_scan(store, self._policy, scan_id, intensity=intensity,
                              cancel=self._cancel, progress=report, progress_every=20)
            if status == "completed":
                self.classifying.emit()
                if analyze(store, self._policy, scan_id, cancel=self._cancel) == "cancelled":
                    status = "unclassified"
        except PolicyError as e:
            message = str(e)
        except Exception as e:
            message = f"The scan stopped: {e}"
        finally:
            if store:
                store.close()
        self._job = None
        self.finished.emit(status, message)
        self.changed.emit()

    def _clean(self, decision_ids):
        message, store = "", None
        try:
            store = Store(self._path)
            run(store, self._policy, Path(self._path).parent, decision_ids, cancel=self._cancel,
                progress=lambda done, total: self.cleaned.emit(done, total))
        except Closed as e:
            message = str(e)
        except Exception as e:
            message = f"The cleanup could not start or be recorded: {e}"
        finally:
            if store:
                store.close()
        self._job = None
        self.cleanup_finished.emit(message)
        self.changed.emit()

    def _compare(self, intensity):
        status, message, store = "failed", "", None
        try:
            store = Store(self._path)
            status = find_duplicates(store, list(shown_scans(store.db)), intensity=intensity,
                                     cancel=self._cancel,
                                     progress=lambda n, size: self.compared.emit(n, size))
        except Exception as e:
            message = f"The comparison stopped: {e}"
        finally:
            if store:
                store.close()
        self._job = None
        self.duplicates_finished.emit(status, message)
        self.changed.emit()
