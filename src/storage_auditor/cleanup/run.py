"""Carry out one confirmed cleanup: check, move and record one file at a time."""
import json
import os
import threading
import time
from pathlib import Path

from .. import winfs
from ..classifier import Places
from ..policy import Policy
from ..report import drive_usage, visible
from ..store import Store
from . import bin as recycle_bin
from . import gate, recycle
from .preflight import Preflight
from .summary import build


def run(store: Store, policy: Policy, data: Path, decision_ids: list[int], *,
        cancel: threading.Event | None = None, progress=None, places: Places | None = None,
        now_ns: int | None = None) -> int:
    """Move exactly these approvals, as confirmed on screen. Returns the cleanup's number.

    Files that fail a check are skipped. Anything unexpected stops the run at once.
    """
    cancel = cancel or threading.Event()
    with recycle.apartment():
        settle(store)
        gate.check(store, data)
        number = store.begin_cleanup(list(dict.fromkeys(decision_ids)), json.dumps(_drives(policy)))
        status, note = "stopped", ""
        try:
            preflight = Preflight(store, policy, places or Places.detect(), now_ns or time.time_ns())
            status = _each(store, preflight, number, gate.trial_drive(data), cancel, progress)
        except Exception as e:
            note = str(e) or type(e).__name__
        finally:
            store.end_cleanup(number, status, json.dumps(_drives(policy)), note)
    target = data / "reports" / f"cleanup-{number}.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(visible(build(store, number)), encoding="utf-8", errors="replace")
    return number


def _each(store, preflight, number, trial_drive, cancel, progress) -> str:
    items = store.cleanup_items(number)
    for done, item in enumerate(items, 1):
        if cancel.is_set():
            return "cancelled"
        approval, why = preflight.problem(item["decision"])
        if not why and os.path.splitdrive(item["path"])[0].upper() != trial_drive:
            why = f"The Recycle Bin has only been tried on {trial_drive}."
        if why:
            store.item_skipped(item, why)
        else:
            store.item_state(item["id"], "moving")  # written down first, in case of a crash
            try:
                store.item_moved(item, recycle.recycle(item["path"], approval))
            except recycle.NotRecycled as e:
                store.item_skipped(item, str(e))
            except Exception as e:
                store.item_state(item["id"], "uncertain", str(e) or type(e).__name__)
                raise
        if progress:
            progress(done, len(items))
    return "completed"


def settle(store: Store):
    """Find out what happened to files in a cleanup that was cut off by a crash or power cut."""
    for c in store.unfinished_cleanups():
        for item in store.cleanup_items(c["id"]):
            if item["state"] != "moving":
                continue
            who = winfs.identity(item["path"])
            if who and (who.volume, who.file_id) == (item["volume"], item["file_id"]):
                store.item_skipped(item, "The cleanup was cut off before this file was moved.")
                continue
            drive = os.path.splitdrive(item["path"])[0]
            where = recycle_bin.find(drive, item["volume"], item["file_id"])
            if where:
                store.item_moved(item, where)
            else:
                store.item_state(item["id"], "uncertain",
                                 "The cleanup was cut off and this file was not found again.")
        store.end_cleanup(c["id"], "interrupted", None, "The app closed during this cleanup.")


def _drives(policy) -> dict:
    """Free space and Recycle Bin contents per drive."""
    out = {}
    for drive in policy.drives:
        try:
            total, free = drive_usage(drive + "\\")
            size, files = recycle_bin.contents(drive)
        except OSError:
            continue
        out[drive] = {"total": total, "free": free, "bin_size": size, "bin_files": files}
    return out
