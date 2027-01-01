"""PC Storage Auditor. Opens the window, or runs one command. The commands only read your files.
Cleanup is only in the window."""
import argparse
import os
import signal
import sys
import threading
from pathlib import Path

from . import report
from .analysis import analyze
from .duplicates import find_duplicates
from .lock import hold
from .policy import PolicyError, check_phase_order, load_policy, phase_roots
from .scanner import create_scan, run_scan
from .store import Store

DATA = Path(os.environ.get("STORAGE_AUDITOR_DATA", Path(__file__).parents[2] / "data"))


def _write(name: str, text: str):
    target = DATA / "reports" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report.visible(text), encoding="utf-8", errors="replace")
    print(f"Report: {target}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="storage_auditor", description=__doc__)
    sub = parser.add_subparsers(dest="command")
    commands = {
        "scan": "scan one phase: 1 = user and temp folders, 2 = all of C:, 3 = inventory of Z:",
        "resume": "continue the latest unfinished scan",
        "duplicates": "compare files found by the latest Phase 2 and Phase 3 scans",
        "report": "reclassify the latest scan and rewrite its report"}
    for name, text in commands.items():
        p = sub.add_parser(name, help=text)
        if name == "scan":
            p.add_argument("--phase", type=int, choices=(1, 2, 3), default=1)
        if name != "report":
            p.add_argument("--intensity", choices=("low", "normal", "high"), default="low")
    args = parser.parse_args()
    if args.command is None:
        from .ui.app import run
        return run(DATA)
    sys.stdout.reconfigure(errors="replace")

    lock = hold(DATA)  # kept until the command ends
    if lock is None:
        print("Refused: the app is already open. Close it first.")
        return 2
    cancel = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: cancel.set())
    store = Store(DATA / "audit.db")
    try:
        policy = load_policy(DATA / "settings.json")
        if args.command == "duplicates":
            scans = [s for s in (store.latest_completed(2), store.latest_completed(3)) if s]
            if not scans:
                raise PolicyError("Phase 2 must be completed before looking for duplicates")
            status = find_duplicates(
                store, scans, intensity=args.intensity, cancel=cancel,
                progress=lambda n, size: print(f"{n:,} groups, {report.human(size)} compared",
                                               flush=True))
            print(f"Duplicates: {status}")
            if status == "completed":
                _write("duplicates.txt", report.build_duplicates(store))
            return 0
        if args.command == "scan":
            check_phase_order(store, args.phase)
            scan_id = create_scan(store, policy, args.phase, phase_roots(args.phase, policy))
        else:
            scan_id = store.latest_scan()
            if scan_id is None:
                raise PolicyError("There is no scan yet")
        if args.command != "report":
            status = run_scan(store, policy, scan_id, intensity=args.intensity, cancel=cancel,
                              progress_every=10_000,
                              progress=lambda p: print(f"{p.files:,} files, {p.directories:,}"
                                                       " folders", flush=True))
            print(f"Scan {scan_id}: {status}")
            if status != "completed":
                print("Continue later with: python -m storage_auditor resume")
        if store.scan(scan_id)["status"] == "completed":
            analyze(store, policy, scan_id, cancel=cancel)
        else:
            store.compute_totals(scan_id)
        _write(f"scan-{scan_id}.txt", report.build(store, scan_id))
        return 0
    except PolicyError as e:
        print(f"Refused: {e}")
        return 2
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
