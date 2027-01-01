"""Cleanup stays closed unless every condition here holds."""
import hashlib
import json
import os
import time
from pathlib import Path
from typing import NamedTuple

from .. import winfs
from ..store import Store
from . import bin as recycle_bin
from . import recycle

RECORD = "safety-check.json"
_SRC = Path(__file__).parents[1]
_TRIAL = "PC Storage Auditor recycles and restores this file to test the Recycle Bin.\n"


class Closed(Exception):
    pass


class Condition(NamedTuple):
    name: str
    problem: str | None


def source_hash() -> str:
    """Identifies exactly this version of the app and the packages it was tested with."""
    h = hashlib.sha256()
    lock = _SRC.parents[1] / "uv.lock"
    for path in [*sorted(_SRC.rglob("*.py")), *([lock] if lock.exists() else [])]:
        h.update(os.path.relpath(path, _SRC).encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def write_record(data: Path, tests: int):
    """Called by the test suite once every test has passed."""
    data.mkdir(parents=True, exist_ok=True)
    (data / RECORD).write_text(json.dumps(
        {"source": source_hash(), "tests": tests, "passed": time.time()}), encoding="utf-8")


def _tests_problem(data: Path) -> str | None:
    try:
        record = json.loads((data / RECORD).read_text(encoding="utf-8"))
        source = record["source"]
    except (OSError, ValueError, KeyError, TypeError):
        return "The safety tests have not passed on this PC. Run verify.cmd."
    return None if source == source_hash() else \
        "The app's code has changed since the safety tests passed. Run verify.cmd."


def _scan_problem(store: Store) -> str | None:
    last = store.latest_scan()
    if last is None:
        return "Nothing has been scanned."
    if store.scan(last)["status"] != "completed" or not store.is_classified(last):
        return "The latest scan is not finished. Finish it on the dashboard."
    return None


def conditions(store: Store, data: Path) -> list[Condition]:
    """The conditions that can be checked without moving anything."""
    return [
        Condition("Safety tests passed for this version", _tests_problem(data)),
        Condition("Latest scan finished", _scan_problem(store)),
        Condition("Running without administrator rights",
                  "The app is running as administrator. Start it normally." if winfs.is_elevated()
                  else None)]


def canary_problem(data: Path) -> str | None:
    """Recycle and restore the app's own trial file, to prove the bin works right now."""
    path = Path(os.path.realpath(data)) / "recycle-test" / "trial-file.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(_TRIAL, encoding="utf-8")
        before = path.read_bytes()
        if why := recycle_bin.problem(str(path), len(before)):
            return why
        where = recycle.recycle(str(path))
        recycle.restore(where, str(path))
        if path.read_bytes() != before or os.path.lexists(where):
            return "The trial file did not come back from the Recycle Bin unchanged."
    except (recycle.NotRecycled, recycle.Uncertain, OSError) as e:
        return str(e)
    except Exception as e:  # any surprise from Windows keeps the gate closed
        return f"Unexpected problem with the trial file: {e}"
    return None


def check(store: Store, data: Path):
    """Raise Closed unless everything holds, including the live Recycle Bin trial."""
    problems = [c.problem for c in conditions(store, data) if c.problem]
    if not problems and (why := canary_problem(data)):
        problems = [f"The Recycle Bin trial failed: {why}"]
    if problems:
        raise Closed(" ".join(problems))


def trial_drive(data: Path) -> str:
    return os.path.splitdrive(os.path.realpath(data))[0].upper()
