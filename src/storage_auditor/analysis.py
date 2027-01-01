"""Apply the classifier to a stored scan. Works from the database, not the disk."""
import json
import os
import re
import time

from .approvals import Approvals
from .classifier import Classifier, Places, is_game_folder
from .kinds import by_kind
from .policy import INVENTORY, Policy, norm
from .store import Store


def analyze(store: Store, policy: Policy, scan_id: int, *, places: Places | None = None,
            now_ns: int | None = None, cancel=None) -> str:
    places = places or Places.detect()
    c = Classifier(places, policy, now_ns or time.time_ns())
    temps, groups = set(c.places.temps), {}
    if not store.totals_ready(scan_id):
        store.compute_totals(scan_id)
    db = store.db
    db.execute("BEGIN IMMEDIATE")
    try:
        last = 0
        while folders := store.directories_after(scan_id, last, 500):
            if cancel and cancel.is_set():
                db.execute("ROLLBACK")
                return "cancelled"
            last = folders[-1]["id"]
            for d in folders:
                _classify_folder(store, c, d, temps, groups)
        store.save_overview(scan_id, json.dumps(overview(store, policy, scan_id)))
        store.log("scan_classified", scan_id, "")
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    Approvals(store, policy).recheck(scan_id)
    store.drop_old_scans()
    return "completed"


def _classify_folder(store, c, d, temps, groups):
    files = store.files_in(d["id"])
    if not files:
        return
    newest = _temp_group_newest(store, d, temps, groups) if c.temp_root(d["path"]) else 0
    libraries = any(f["ext"] == ".dll" for f in files)
    updates = []
    for f in files:
        v = c.classify(d["path"].rstrip("\\") + "\\" + f["name"], mtime_ns=f["mtime_ns"],
                       ctime_ns=f["ctime_ns"], attrs=f["attrs"], reparse_tag=f["reparse_tag"],
                       cloud_only=bool(f["cloud_only"]), group_newest_ns=newest,
                       folder_has_libraries=libraries)
        updates.append((v.rule, v.classification, int(v.suggested), int(v.synced), f["id"]))
    store.save_verdicts(updates)


def _temp_group_newest(store, d, temps, groups) -> int:
    """Newest change in the folder directly under the temporary folder that holds d.

    A folder that could not be read completely may hide recent files, so it counts as new.
    """
    if norm(d["path"]) in temps:
        return 0  # loose file: judged on its own
    while d["parent_id"] and norm(os.path.dirname(d["path"])) not in temps:
        d = store.directory(d["parent_id"])
    if d["id"] not in groups:
        groups[d["id"]] = (time.time_ns() * 2 if store.has_unread_folders(d)
                           else d["newest_ns"])
    return groups[d["id"]]


def _token(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def possible_leftovers(store: Store, scan_id: int, places: Places, days: int = 180) -> list[dict]:
    """AppData folders, long unchanged, whose name matches no program found on disk.

    Only a hint for a person to look into: these files stay 'unknown' and can't be approved.
    """
    installed = set()
    for base in (*places.programs, os.path.join(places.local, "Programs")):
        for d in store.children(scan_id, base):
            installed.add(_token(os.path.basename(d["path"])))
            installed.update(_token(os.path.basename(x["path"])) for x in
                             store.children(scan_id, d["path"]))
    installed.update(_token(n) for n in store.shortcut_names(scan_id))
    installed = {t for t in installed if len(t) >= 3}
    ignore = {"microsoft", "packages", "temp", "programs", "crashdumps", "cache",
              "npm", "packagecache", "aspnet", "isolatedstorage"}
    cutoff = time.time_ns() - days * 86400 * 10**9
    found = []
    for base in (places.local, places.roaming):
        for d in store.children(scan_id, base):
            t = _token(os.path.basename(d["path"]))
            if len(t) < 3 or t in ignore or not d["total_allocated"] or d["newest_ns"] > cutoff:
                continue
            if not any(t in i or i in t for i in installed):
                found.append(d)
    return sorted(found, key=lambda d: -d["total_allocated"])


# What fills a drive, in plain terms. Anything not listed is "Unrecognised".
GROUPS = {
    "Windows": ("windows", "system-attribute"),
    "Programs": ("programs", "programdata", "store-app", "program-component"),
    "Program data": ("app-settings", "app-unknown", "browser-profile", "database", "credentials",
                     "tool-managed", "virtual-disk", "project-history"),
    "Games": ("game", "saves"),
    "Your files": ("personal", "installer-old", "recent-download", "archive-old",
                   "disk-image-old", "downloaded-program", "temp-personal", "model-cache"),
    "Caches and temporary": ("shader-cache", "browser-cache", "app-cache", "package-cache",
                             "cache-recent", "temp-old", "temp-recent", "crash-dump",
                             "crash-dump-recent", "error-report"),
}


def overview(store: Store, policy: Policy, scan_id: int) -> dict:
    """Whole-scan totals, saved once because they are slow to work out on a large drive."""
    summary, rules = store.summary(scan_id), store.rule_totals(scan_id)
    roots = store.roots(scan_id)
    drive = os.path.splitdrive(roots[0]["path"])[0].upper()
    groups = {}
    if policy.drives.get(drive) == INVENTORY:
        # Every file here has the same rule, so go by top-level folder instead.
        for root in roots:
            for d in store.children(scan_id, root["path"]):
                group = "Games" if is_game_folder(os.path.basename(d["path"])) else "Your files"
                groups[group] = groups.get(group, 0) + d["total_allocated"]
        rest = summary["allocated"] - sum(groups.values())
        groups["Your files"] = groups.get("Your files", 0) + rest
    else:
        group_of = {rule: g for g, names in GROUPS.items() for rule in names}
        for r in rules:
            group = group_of.get(r["rule"], "Unrecognised")
            groups[group] = groups.get(group, 0) + r["allocated"]
    return {"drive": drive, "summary": summary, "rules": rules, "groups": groups,
            "kinds": by_kind(store.extensions(scan_id))}
