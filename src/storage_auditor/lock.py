"""Only one copy of the app, window or command, may use the data folder at a time."""
from pathlib import Path

from PySide6.QtCore import QLockFile


def hold(data: Path) -> QLockFile | None:
    """The lock, kept for as long as the returned object lives, or None if another copy has it."""
    data.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(data / "app.lock"))
    lock.setStaleLockTime(0)  # only a program that has ended loses its lock, however old it is
    return lock if lock.tryLock(100) else None
