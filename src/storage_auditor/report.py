"""Plain-text storage report. Lists what could be reviewed; approves nothing."""
import ctypes
import os
import re
import time
from datetime import datetime

from .analysis import possible_leftovers
from .classifier import RULES, Places
from .kinds import KINDS, by_kind
from .store import Store


_ISSUES = {"cloud_folder_not_listed": "cloud or virtual folder not listed"}


# Invisible characters that reorder text, so that "exe.jpg" can really be a name ending in ".exe".
_REORDERING = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def visible(text: str) -> str:
    """Text safe to show: characters that could disguise a file name are spelled out."""
    return _REORDERING.sub(lambda m: f"[U+{ord(m[0]):04X}]", text)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def drive_usage(path: str) -> tuple[int, int]:
    """(total, free) bytes for the drive holding path."""
    total, free = ctypes.c_uint64(), ctypes.c_uint64()
    root = os.path.splitdrive(path)[0] + "\\"
    if not ctypes.windll.kernel32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total),
                                                      ctypes.byref(free)):
        raise OSError(f"Cannot read the size of {root}")
    return total.value, free.value


def build(store: Store, scan_id: int) -> str:
    scan, s, roots = store.scan(scan_id), store.summary(scan_id), store.roots(scan_id)
    total, free = drive_usage(roots[0]["path"])
    used = total - free
    when = datetime.fromtimestamp(scan["created"]).strftime("%Y-%m-%d %H:%M")
    out = [f"PC STORAGE AUDITOR: PHASE {scan['phase']} REPORT",
           f"Scan {scan_id}, started {when}, status: {scan['status']}", "",
           "Made by a read-only scan. Nothing has been approved or removed.", ""]
    if scan["status"] != "completed":
        out += ["THIS SCAN IS NOT COMPLETE. Totals below cover only what was visited.", ""]

    def section(title, rows):
        out.extend([title, "-" * len(title), *(rows or ["  none"]), ""])

    section("Drive " + os.path.splitdrive(roots[0]["path"])[0], [
        f"  Capacity       {human(total):>10}",
        f"  Used           {human(used):>10}",
        f"  Free           {human(free):>10}",
        f"  In this scan   {human(s['allocated']):>10}  ({s['allocated'] / used:.1%} of used space)",
    ])
    section("Scanned", [
        f"  Files {s['files']:,}   Folders {s['directories']:,}",
        f"  Size on disk {human(s['allocated'])}   File sizes added up {human(s['size'])}",
        f"  Online-only cloud files {s['cloud_files']:,} ({human(s['cloud_size'])}, "
        "using almost no local space)",
        f"  Extra hard links not counted again {s['extra_links']:,}",
    ])
    cutoff = int((time.time() - 30 * 86400) * 1e9)
    rows = [f"  {'on disk':>10}  {'files':>9}  {'unchanged 30+ days':>18}  location"]
    for r in roots:
        old = store.older_than(scan_id, r, cutoff)
        rows.append(f"  {human(r['total_allocated']):>10}  {r['total_files']:>9,}  "
                    f"{human(old['allocated']):>18}  {r['path']}")
    section("Locations", rows)
    section("By kind of file (from the extension, not a safety judgement)", [
        f"  {human(a):>10}  {n:>9,}  {k}" for k, n, a in by_kind(store.extensions(scan_id))])
    section("25 largest folders (each includes its subfolders)", [
        f"  {human(d['total_allocated']):>10}  {d['total_files']:>9,}  {d['path']}"
        for d in store.largest_directories(scan_id, 25 + len(roots)) if d["depth"]][:25])
    section("50 largest files", [
        f"  {human(f['size']):>10}  {datetime.fromtimestamp(f['mtime_ns'] / 1e9):%Y-%m-%d}  "
        f"{f['path']}{'  [online-only]' if f['cloud_only'] else ''}"
        for f in store.largest_files(scan_id, 50)])
    rules = [r for r in store.rule_totals(scan_id) if r["rule"]]
    if rules:
        _classified(store, scan_id, scan["phase"], rules, section)
    section("Not scanned or not readable", [
        f"  {i['n']:>9,}  {_ISSUES.get(i['kind'], i['kind'].replace('_', ' '))}" for i in store.issue_counts(scan_id)])
    return "\n".join(out)


_HEADINGS = (("high", "HIGH CONFIDENCE"), ("review", "REVIEW REQUIRED"),
             ("protected", "PROTECTED"), ("unknown", "UNKNOWN (treated as protected)"))


def _classified(store, scan_id, phase, rules, section):
    rows = []
    for level, heading in _HEADINGS:
        mine = [r for r in rules if RULES[r["rule"]].classification == level]
        rows.append(f"  {human(sum(r['allocated'] for r in mine)):>10}  "
                    f"{sum(r['files'] for r in mine):>9,}  {heading}")
        rows += [f"  {human(r['allocated']):>10}  {r['files']:>9,}      {RULES[r['rule']].category}"
                 f" [{r['rule']}]" for r in mine]
    section("Safety classification", rows)

    if phase == 3:
        exts = [e for k in ("Archives", "Installers", "Disk images") for e in KINDS[k].split()]
        section("Largest archives, installers and disk images (information only)", [
            f"  {human(f['size']):>10}  {f['path']}"
            for f in store.files_with_ext(scan_id, [*exts, ".apk"], 30)])
        return

    suggested = [r for r in rules if RULES[r["rule"]].suggested]
    for level, heading in _HEADINGS[:2]:
        mine = [r for r in suggested if RULES[r["rule"]].classification == level]
        rows = []
        for r in mine:
            rule = RULES[r["rule"]]
            rows += [f"  {rule.category}: {human(r['recoverable'])} in {r['files']:,} files "
                     f"(confidence {rule.confidence}%)",
                     f"      Why:  {rule.reason}", f"      Risk: {rule.consequence}"]
            if r["synced"]:
                rows.append(f"      {r['synced']:,} are in OneDrive: removing them also removes "
                            "them from the cloud and your other devices.")
            rows += [f"      {human(d['allocated']):>10}  {d['files']:>7,}  {d['path']}"
                     for d in store.largest_by_rule(scan_id, r["rule"], 5)]
        total = human(sum(r["recoverable"] for r in mine))
        section(f"Suggestions, {heading.lower()}: up to {total}", rows)
    for level, heading in _HEADINGS[:2]:
        section(f"40 largest suggestions, {heading.lower()}", [
            f"  {human(c['recoverable']):>10}  {c['rule']:<18}  {c['path']}"
            f"{'  [OneDrive]' if c['synced'] else ''}"
            for c in store.candidates(scan_id, 40, classification=level)])
    section("Managed by developer tools (use the tool's own clean-up)", [
        f"  {human(d['allocated']):>10}  {d['files']:>7,}  {d['path']}"
        for d in store.largest_by_rule(scan_id, "tool-managed", 10)])
    section("Possible leftovers: unchanged 180+ days, no matching program found (a guess)", [
        f"  {human(d['total_allocated']):>10}  {d['path']}"
        for d in possible_leftovers(store, scan_id, Places.detect())[:25]])


def build_duplicates(store: Store) -> str:
    t = store.duplicate_totals()
    out = ["PC STORAGE AUDITOR: DUPLICATE FILES", "",
           "Identical content confirmed by SHA-256. No copy has been chosen for removal.",
           "Copies inside games and programs are usually needed where they are.", "",
           f"{t['groups']:,} groups, {t['files']:,} files. Extra copies add up to "
           f"{human(t['extra'])}.", ""]
    for g in store.duplicate_groups(limit=200):
        out.append(f"{human(g['size'])} x {g['copies']}   sha256 {g['sha256']}")
        for f in g["files"]:
            when = datetime.fromtimestamp(f["mtime_ns"] / 1e9)
            out.append(f"    {when:%Y-%m-%d}  {f['rule'] or '':<18}  {f['path']}")
        out.append("")
    return "\n".join(out)
