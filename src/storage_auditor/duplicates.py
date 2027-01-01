"""Find identical files: same size, then same ends, then same SHA-256.

Nothing is chosen for removal. Online-only files are never opened.
"""
import hashlib
import os
import threading
import time

from . import winfs
from .store import Store

_ENDS = 64 * 1024
_CHUNK = 1024 * 1024
_PAUSE = {"low": 0.004, "normal": 0.0, "high": 0.0}  # rest after each megabyte


class _Skip(Exception):
    pass


class _Cancelled(Exception):
    pass


def find_duplicates(store: Store, scan_ids: list[int], *, min_size: int = 1024 * 1024,
                    intensity: str = "low", cancel: threading.Event | None = None,
                    progress=None) -> str:
    """Replace the stored duplicate groups. Returns 'completed' or 'cancelled'."""
    cancel = cancel or threading.Event()
    store.log("duplicates_started", scan_ids[-1], f"minimum size {min_size}")
    groups, read, last = [], 0, time.monotonic()
    try:
        with winfs.thread_intensity(intensity):
            for size in store.shared_sizes(scan_ids, min_size):
                files = store.files_of_size(scan_ids, size)
                for same_ends in _split(store, files, "partial", _hash_ends, cancel, 0):
                    for match in _split(store, same_ends, "full", _hash_all, cancel,
                                        _PAUSE[intensity]):
                        groups.append((size, match[0]["hash"], [f["id"] for f in match]))
                    read += size * len(same_ends)
                if progress and time.monotonic() - last > 5:
                    progress(len(groups), read)
                    last = time.monotonic()
    except _Cancelled:
        store.log("duplicates_cancelled", scan_ids[-1], "")
        return "cancelled"
    store.replace_duplicates(groups)
    store.log("duplicates_completed", scan_ids[-1], f"{len(groups)} groups")
    return "completed"


def _split(store, files, kind, hasher, cancel, pause):
    """Group files by hash, keeping only groups of two or more."""
    found = {}
    for f in files:
        if cancel.is_set():
            raise _Cancelled
        digest = store.cached_hash(f, kind)
        if digest is None:
            try:
                digest = _checked_hash(f, hasher, cancel, pause)
            except _Skip as e:
                store.add_issue(f["scan_id"], str(e), f["path"], "not compared")
                continue
            store.cache_hash(f, kind, digest)
        found.setdefault(digest, []).append({**f, "hash": digest})
    return [g for g in found.values() if len(g) > 1]


def _unchanged(f, st) -> bool:
    return st.st_size == f["size"] and st.st_mtime_ns == f["mtime_ns"]


def _checked_hash(f, hasher, cancel, pause) -> str:
    """Hash a file only if it is still the one scanned, before and after reading."""
    try:
        st = winfs.lstat(f["path"])
        if winfs.is_cloud_only(st.st_file_attributes):
            raise _Skip("cloud_file_not_read")
        if winfs.is_link(st.st_file_attributes, st.st_reparse_tag):
            raise _Skip("link_not_followed")
        with winfs.open_for_hashing(f["path"]) as handle:
            ident = winfs.identity(f["path"])
            if not _unchanged(f, os.fstat(handle.fileno())) or not ident \
                    or ident.file_id != f["file_id"]:
                raise _Skip("changed_since_scan")
            digest = hasher(handle, f["size"], cancel, pause)
            if not _unchanged(f, os.fstat(handle.fileno())):
                raise _Skip("changed_since_scan")
            return digest
    except OSError as e:
        raise _Skip("could_not_read") from e


def _hash_ends(handle, size, cancel, pause) -> str:
    h = hashlib.sha256(handle.read(_ENDS))
    handle.seek(max(size - _ENDS, 0))
    h.update(handle.read(_ENDS))
    return h.hexdigest()


def _hash_all(handle, size, cancel, pause) -> str:
    h = hashlib.sha256()
    while chunk := handle.read(_CHUNK):
        if cancel.is_set():
            raise _Cancelled
        h.update(chunk)
        if pause:
            time.sleep(pause)
    return h.hexdigest()
