"""Read-only, cancellable, resumable directory walk.

The list of folders still to visit lives in the database. Each folder's files,
subfolders and "done" mark are saved together, so an interrupted scan can resume
without missing or double-counting anything.
"""
import os
import threading
import time
from dataclasses import dataclass

from . import winfs
from .policy import Policy, PolicyError, is_within
from .store import Store

_COMMIT_ROWS = 1000
_COMMIT_SECONDS = 2.0
_PAUSE = {"low": 0.002, "normal": 0.0, "high": 0.0}  # rest between folders


@dataclass(frozen=True)
class Progress:
    directories: int
    files: int
    path: str


class _Cancelled(Exception):
    pass


def create_scan(store: Store, policy: Policy, phase: int, roots: list[str]) -> int:
    checked = []
    for root in sorted((policy.check_root(r) for r in roots), key=len):
        if not any(is_within(root, kept) for kept in checked):
            checked.append(root)
    if not checked:
        raise PolicyError("No folders to scan")
    if len({os.path.splitdrive(r)[0].upper() for r in checked}) > 1:
        raise PolicyError("Scan one drive at a time")
    return store.create_scan(phase, checked)


def run_scan(store: Store, policy: Policy, scan_id: int, *, intensity: str = "low",
             cancel: threading.Event | None = None, progress=None,
             progress_every: int = 200) -> str:
    """Run or resume a scan. Returns 'completed', 'cancelled' or 'interrupted'."""
    scan = store.scan(scan_id)
    if scan is None:
        raise ValueError(f"No scan {scan_id}")
    if scan["status"] == "completed":
        return "completed"
    cancel = cancel or threading.Event()
    store.set_status(scan_id, "running")
    db = store.db
    try:
        with winfs.thread_intensity(intensity):
            status = _walk(store, policy, scan_id, _PAUSE[intensity], cancel, progress,
                           progress_every)
            if status == "completed":
                store.compute_totals(scan_id)
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        store.set_status(scan_id, "interrupted")
        raise
    store.set_status(scan_id, status)
    return status


def _walk(store, policy, scan_id, pause, cancel, progress, progress_every) -> str:
    db = store.db
    directories = files = unsaved = 0
    db.execute("BEGIN IMMEDIATE")
    saved_at = time.monotonic()
    status = "completed"
    while (row := store.next_directory(scan_id)) is not None:
        if cancel.is_set():
            status = "cancelled"
            break
        db.execute("SAVEPOINT folder")
        try:
            added = _visit(store, policy, scan_id, row, cancel)
        except _Cancelled:
            db.execute("ROLLBACK TO folder")
            db.execute("RELEASE folder")
            status = "cancelled"
            break
        if added is None:
            db.execute("ROLLBACK TO folder")
            db.execute("RELEASE folder")
            store.add_issue(scan_id, "drive_unavailable", row["path"])
            status = "interrupted"
            break
        db.execute("RELEASE folder")
        directories += 1
        files += added
        unsaved += added + 1
        if unsaved >= _COMMIT_ROWS or time.monotonic() - saved_at > _COMMIT_SECONDS:
            db.execute("COMMIT")
            db.execute("BEGIN IMMEDIATE")
            unsaved, saved_at = 0, time.monotonic()
        if progress and directories % progress_every == 0:
            progress(Progress(directories, files, row["path"]))
        if pause:
            time.sleep(pause)
    db.execute("COMMIT")
    return status


def _visit(store, policy, scan_id, row, cancel) -> int | None:
    """Record one folder. Returns files added, or None if the drive has gone."""
    path, dir_id = row["path"], row["id"]

    def finish(state, kind=None, detail=""):
        if kind:
            store.add_issue(scan_id, kind, path, detail)
        store.set_directory_state(dir_id, state)

    if not winfs.volume_available(path):
        return None
    if policy.is_excluded(path):
        finish("skipped", "excluded")
        return 0
    added = 0
    files, subdirs = [], []
    try:
        # Look again right before entering: the folder may have become a link since it was listed.
        st = winfs.lstat(path)
        if winfs.is_link(st.st_file_attributes, st.st_reparse_tag):
            finish("skipped", "link_not_followed", f"reparse tag {st.st_reparse_tag:#010x}")
            return 0
        if winfs.is_cloud_only(st.st_file_attributes):
            finish("skipped", "cloud_folder_not_listed", "listing it could trigger a download")
            return 0
        with os.scandir(winfs.extended(path)) as entries:
            for n, entry in enumerate(entries):
                if n % 500 == 0 and cancel.is_set():
                    raise _Cancelled
                full = path.rstrip("\\") + "\\" + entry.name
                try:
                    entry.name.encode("utf-8")
                except UnicodeEncodeError:
                    store.add_issue(scan_id, "unreadable_name", full, "not recorded")
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError as e:
                    store.add_issue(scan_id, "metadata_unavailable", full, e.strerror or str(e))
                    continue
                if st.st_file_attributes & winfs.ATTR_DIRECTORY:
                    subdirs.append(full)
                    continue
                files.append(_file_row(scan_id, dir_id, entry.name, full, st))
                if len(files) >= _COMMIT_ROWS:
                    store.add_files(files)
                    added += len(files)
                    files = []
        state, problem = "done", None
    except OSError as e:
        if not winfs.volume_available(path):
            return None
        kind = {5: "access_denied", 2: "vanished", 3: "vanished"}.get(e.winerror, "read_error")
        state, problem = "error", (kind, e.strerror or str(e))
    store.add_files(files)
    store.add_directories(scan_id, dir_id, row["depth"] + 1, subdirs)
    finish(state, *(problem or ()))
    return added + len(files)


def _file_row(scan_id, dir_id, name, full, st):
    attrs, tag = st.st_file_attributes, st.st_reparse_tag
    cloud = winfs.is_cloud_only(attrs)
    ident = winfs.identity(full)
    if ident:
        volume, file_id, allocated, links = ident
    else:
        volume = file_id = links = None
        allocated = 0 if cloud else st.st_size
    return (scan_id, dir_id, name, os.path.splitext(name)[1].lower(), st.st_size, allocated,
            st.st_mtime_ns, st.st_atime_ns, st.st_ctime_ns, attrs, tag, volume, file_id, links,
            int(cloud))
