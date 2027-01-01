"""Run database reads off the window's thread and deliver results back on it."""
import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Signal, Slot

from ..browse import Browser


class Loader(QObject):
    """Each channel shows only its newest request; anything older is dropped."""
    _ready = Signal(object)

    def __init__(self, db_path: str):
        super().__init__()
        self._path = db_path
        self._pool = ThreadPoolExecutor(2, thread_name_prefix="reader")
        self._local = threading.local()
        self._browsers, self._latest, self._closed = [], {}, False
        self._ready.connect(self._deliver)

    def submit(self, channel, query, show, failed=None):
        """query(browser) runs in the background; show(result) runs in the window."""
        if self._closed:
            return
        token = self._latest[channel] = object()
        self._pool.submit(self._run, channel, token, query, show, failed)

    def _run(self, channel, token, query, show, failed):
        if self._latest.get(channel) is not token:
            return
        try:
            browser = getattr(self._local, "browser", None)
            if browser is None:
                browser = self._local.browser = Browser(self._path)
                self._browsers.append(browser)
            call = (show, query(browser))
        except Exception as e:
            call = (failed or (lambda _: None), e)
        try:
            self._ready.emit((channel, token, *call))
        except RuntimeError:
            pass  # the window has closed

    @Slot(object)
    def _deliver(self, message):
        channel, token, target, value = message
        if self._latest.get(channel) is token:
            target(value)

    def close(self):
        self._closed = True
        self._latest.clear()
        self._pool.shutdown(wait=True, cancel_futures=True)
        for b in self._browsers:
            b.close()
