"""Record decisions on one background thread, in the order they were made."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from ..approvals import Approvals
from ..cleanup import gate
from ..cleanup.run import settle
from ..policy import Policy
from ..store import Store


class Desk(QObject):
    failed = Signal(str)
    _ready = Signal(object)

    def __init__(self, db_path: str, policy: Policy):
        super().__init__()
        self._path, self._policy = db_path, policy
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="desk")
        self._approvals, self._closed = None, False
        self._data = Path(db_path).parent
        self._ready.connect(self._deliver)
        self.submit(lambda a: settle(a.store))  # a cleanup cut off by a crash

    def submit(self, work, done=lambda _: None):
        """work(approvals) runs in the background; done(result) runs in the window."""
        if not self._closed:
            self._pool.submit(self._run, work, done)

    def final_check(self, done):
        """done((approvals that lapsed, approval ids now in the queue, why cleanup is closed))"""
        def work(a):
            lapsed = a.recheck()
            problems = [c.problem for c in gate.conditions(a.store, self._data) if c.problem]
            return lapsed, [x["id"] for x in a.queue()], problems
        self.submit(work, done)

    def _run(self, work, done):
        try:
            if self._approvals is None:
                self._approvals = Approvals(Store(self._path), self._policy)
            message = (done, work(self._approvals), None)
        except Exception as e:
            message = (None, None, str(e))
        try:
            self._ready.emit(message)
        except RuntimeError:
            pass  # the window has closed

    @Slot(object)
    def _deliver(self, message):
        done, result, error = message
        if self._closed:
            return
        if error is None:
            done(result)
        else:
            self.failed.emit(f"Nothing was recorded: {error}")

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._pool.submit(lambda: self._approvals and self._approvals.store.close())
        self._pool.shutdown(wait=True)
