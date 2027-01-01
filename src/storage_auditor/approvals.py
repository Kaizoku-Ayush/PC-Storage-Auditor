"""Your decisions about files: approve, reject, exclude. Records choices; never touches a file.

Every rule about what may be approved lives here, so no screen can get around it.
"""
import os
import time
from dataclasses import dataclass, field

from . import winfs
from .classifier import HIGH, PROTECTED, REVIEW
from .policy import Policy, is_within, norm
from .store import Store, shown_scans

CLOUD, LAST_COPY = "cloud", "last_copy"  # warnings that must be accepted for one file at a time
_BATCH_REASONS = {
    CLOUD: "In OneDrive. These are approved one at a time.",
    LAST_COPY: "This would be the last copy. Approve it on its own if you are sure."}
_FILE = """SELECT f.*, rtrim(d.path,'\\') || '\\' || f.name AS path
           FROM files f JOIN directories d ON d.id=f.dir_id """


@dataclass
class Outcome:
    files: list = field(default_factory=list)    # what was, or in a preview would be, approved
    skipped: list = field(default_factory=list)  # (path, reason)
    needs: set = field(default_factory=set)      # warnings to accept before this one file

    @property
    def approved(self) -> list[str]:
        return [f["path"] for f in self.files]


class Approvals:
    def __init__(self, store: Store, policy: Policy):
        self.store, self.db, self.policy = store, store.db, policy

    def _all(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    # approving ---------------------------------------------------------------
    def preview(self, file_ids, *, batch=False, accept=frozenset()) -> Outcome:
        """Check files against the rules and the disk without recording anything."""
        batch = len(file_ids) > 1 or bool(batch)
        accept = frozenset() if batch else accept  # warnings are accepted one file at a time
        out, context = Outcome(), self._context()
        for file_id in dict.fromkeys(file_ids):
            rows = self._all(_FILE + "WHERE f.id=?", file_id)
            if not rows:
                out.skipped.append(("", "No longer in the scan results."))
                continue
            f = rows[0]
            if problem := self._decided(f) or self._refusal(f, context):
                out.skipped.append((f["path"], problem))
                continue
            missing = self._warnings(f, context["taken"]) - set(accept)
            if missing and not batch:
                out.needs = missing
            elif missing:
                out.skipped.append((f["path"], _BATCH_REASONS[sorted(missing)[0]]))
            else:
                out.files.append(f)
                context["taken"].add((f["volume"], f["file_id"]))
        return out

    def approve(self, file_ids, *, batch=False, accept=frozenset()) -> Outcome:
        out = self.preview(file_ids, batch=batch, accept=accept)
        if out.files:
            with self._transaction():
                for f in out.files:
                    self._record("approved", f, ",".join(sorted(accept)))
                    self.store.log("file_approved", f["scan_id"], f["path"])
        return out

    def _context(self) -> dict:
        return {"scans": set(shown_scans(self.db)), "parents": {}, "taken": set(),
                "excluded": [e["path"] for e in self.exclusions()]}

    def _decided(self, f) -> str | None:
        kinds = {r["kind"] for r in self._all(
            "SELECT kind FROM decisions WHERE state='active' AND path=? COLLATE NOCASE", f["path"])}
        if "rejected" in kinds:
            return "You rejected this file. Undo that first."
        return "Already approved." if "approved" in kinds else None

    def _refusal(self, f, context) -> str | None:
        """Why this file may not be in the queue, or None."""
        path = f["path"]
        if f["scan_id"] not in context["scans"]:
            return "From an older scan. Find it again in the latest one."
        if f["classification"] not in (HIGH, REVIEW):
            level = "Protected" if f["classification"] == PROTECTED else "Unknown"
            return f"{level} files can't be approved."
        if not self.policy.recommendations_allowed(path):
            return "On an inventory-only drive."
        if self.policy.is_excluded(path) or any(is_within(path, e) for e in context["excluded"]):
            return "In a folder you excluded."
        if f["cloud_only"]:
            return "Online only. It can't be approved because that would delete the cloud copy."
        if not f["file_id"]:
            return "Windows could not confirm which file this is."
        return disk_problem(f, context["parents"])

    def _warnings(self, f, taken) -> set:
        found = {CLOUD} if f["synced"] else set()
        return found | {LAST_COPY} if self._is_last_copy(f, taken) else found

    def _copies(self, f) -> list[dict]:
        """Other files last found to have exactly this content."""
        digest = self.store.cached_hash(f, "full")
        if not digest:
            return []
        rows = self._all(_FILE + """JOIN duplicate_files m ON m.file=f.id JOIN duplicate_groups g
            ON g.id=m.group_id WHERE g.sha256=? AND g.size=?""", digest, f["size"])
        me = (f["volume"], f["file_id"])
        return [r for r in rows if (r["volume"], r["file_id"]) != me]

    def _is_last_copy(self, f, taken=frozenset()) -> bool:
        copies = self._copies(f)
        return bool(copies) and not any(
            (c["volume"], c["file_id"]) not in taken and not self._approval_of(c)
            and disk_problem(c, {}) is None for c in copies)

    def _approval_of(self, f) -> dict | None:
        rows = self._all("SELECT * FROM decisions WHERE volume=? AND file_id=? AND"
                         " kind='approved' AND state='active'", f["volume"], f["file_id"])
        return rows[0] if rows else None

    # the queue ---------------------------------------------------------------
    def queue(self) -> list[dict]:
        return self._all("SELECT * FROM decisions WHERE kind='approved' AND state='active'"
                         " ORDER BY id")

    def withdraw(self, decision_ids):
        with self._transaction():
            for i in decision_ids:
                self._end(i, "approved", "taken_back", "", "approval_taken_back")

    def recheck(self, scan_id: int | None = None) -> list[tuple[str, str]]:
        """Drop approvals whose file changed in any way. Returns (path, reason) for each."""
        context, lapsed = self._context(), []
        if scan_id in context["scans"]:
            self._follow_to(scan_id)
        for a in self.queue():
            if problem := self.why_lapsed(a, context):
                lapsed.append((a["id"], a["path"], problem))
        if lapsed:
            with self._transaction():
                for i, _, problem in lapsed:
                    self._end(i, "approved", "lapsed", problem, "approval_lapsed")
        return [(path, problem) for _, path, problem in lapsed]

    def approval(self, decision_id) -> dict | None:
        rows = self._all("SELECT * FROM decisions WHERE id=? AND kind='approved' AND"
                         " state='active'", decision_id)
        return rows[0] if rows else None

    def scanned(self, a) -> dict | None:
        """The approved file's scan entry, with the exact size, date and identity you approved."""
        rows = self._all(_FILE + "WHERE f.id=?", a["file"])
        # Compare the disk with what was approved, not with what a later scan saw.
        return {**rows[0], **{k: a[k] for k in ("size", "mtime_ns", "volume", "file_id")}} \
            if rows else None

    def why_lapsed(self, a, context=None) -> str | None:
        """Why this approval no longer holds, checked against the rules and the disk now."""
        f = self.scanned(a)
        if f is None:
            return "No longer in the scan results."
        if problem := self._refusal(f, context or self._context()):
            return problem
        if LAST_COPY not in a["accepted"] and self._is_last_copy(f) and not any(
                LAST_COPY in (self._approval_of(c) or {"accepted": ""})["accepted"]
                for c in self._copies(f)):
            return "Its other copies are gone, so this is now the last one."
        return None

    def _follow_to(self, scan_id):
        """Point approvals at the same file's entry in a newer scan."""
        moved = self._all("""SELECT x.id, f.id AS file FROM files f
            CROSS JOIN decisions x ON x.volume=f.volume AND x.file_id=f.file_id
            CROSS JOIN directories d ON d.id=f.dir_id
            WHERE f.scan_id=? AND x.kind='approved' AND x.state='active'
              AND x.path = (rtrim(d.path,'\\') || '\\' || f.name) COLLATE NOCASE""", scan_id)
        self.db.executemany("UPDATE decisions SET file=? WHERE id=?",
                            [(m["file"], m["id"]) for m in moved])

    # rejecting and excluding -------------------------------------------------
    def reject(self, file_ids):
        """Stop suggesting these files, in later scans too, until undone."""
        with self._transaction():
            for file_id in file_ids:
                for f in self._all(_FILE + "WHERE f.id=?", file_id):
                    for d in self._all("SELECT id, kind FROM decisions WHERE state='active' AND"
                                       " path=? COLLATE NOCASE", f["path"]):
                        self._end(d["id"], d["kind"], "replaced", "", None)
                    self._record("rejected", f, "")
                    self.store.log("file_rejected", f["scan_id"], f["path"])

    def rejections(self) -> list[dict]:
        return self._all("SELECT * FROM decisions WHERE kind='rejected' AND state='active'"
                         " ORDER BY id")

    def undo_rejection(self, decision_id):
        with self._transaction():
            self._end(decision_id, "rejected", "undone", "", "rejection_undone")

    def exclude(self, path: str):
        """Stop suggesting anything at or below this path, and drop approvals there."""
        full = os.path.abspath(winfs.strip_prefix(path)).rstrip("\\")
        with self._transaction():
            if not any(norm(e["path"]) == norm(full) for e in self.exclusions()):
                self.db.execute("INSERT INTO user_exclusions(ts, path) VALUES(?,?)",
                                (time.time(), full))
                self.store.log("path_excluded", None, full)
            for a in self.queue():
                if is_within(a["path"], full):
                    self._end(a["id"], "approved", "lapsed", "You excluded its folder.",
                              "approval_lapsed")

    def exclusions(self) -> list[dict]:
        return self._all("SELECT * FROM user_exclusions WHERE undone IS NULL ORDER BY id")

    def undo_exclusion(self, exclusion_id):
        with self._transaction():
            for e in self._all("SELECT path FROM user_exclusions WHERE id=?", exclusion_id):
                self.db.execute("UPDATE user_exclusions SET undone=? WHERE id=?",
                                (time.time(), exclusion_id))
                self.store.log("exclusion_undone", None, e["path"])

    # storage -----------------------------------------------------------------
    def _transaction(self):
        return _Transaction(self.db)

    def _record(self, kind, f, accepted):
        self.db.execute(
            "INSERT INTO decisions(ts, kind, path, volume, file_id, size, mtime_ns, file, accepted)"
            " VALUES(?,?,?,?,?,?,?,?,?)", (time.time(), kind, f["path"], f["volume"], f["file_id"],
                                           f["size"], f["mtime_ns"], f["id"], accepted))

    def _end(self, decision_id, kind, state, reason, event):
        rows = self._all("SELECT path FROM decisions WHERE id=? AND kind=? AND state='active'",
                         decision_id, kind)
        if rows:
            self.db.execute("UPDATE decisions SET state=?, ended=?, reason=? WHERE id=?",
                            (state, time.time(), reason, decision_id))
            if event:
                self.store.log(event, None, rows[0]["path"] + (f": {reason}" if reason else ""))


class _Transaction:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, kind, *_):
        self.db.execute("ROLLBACK" if kind else "COMMIT")


def disk_problem(f: dict, parents: dict) -> str | None:
    """Is the file on disk still exactly the one scanned? parents caches folder checks."""
    folder = os.path.dirname(f["path"])
    try:
        if folder not in parents:
            parents[folder] = winfs.first_link_in(folder)
        if parents[folder]:
            return f"Its folder now passes through a link at {parents[folder]}."
        st = winfs.lstat(f["path"])
    except (FileNotFoundError, NotADirectoryError):
        return "It is no longer there."
    except OSError as e:
        return f"Windows would not let it be checked: {e.strerror}."
    if winfs.is_link(st.st_file_attributes, st.st_reparse_tag):
        return "It is now a link."
    if st.st_file_attributes & winfs.ATTR_DIRECTORY:
        return "It changed since the scan: it is now a folder."
    if winfs.is_cloud_only(st.st_file_attributes):
        return "It is now online only."
    who = winfs.identity(f["path"])
    if not who:
        return "Windows could not confirm which file this is."
    if (st.st_size, st.st_mtime_ns, who.volume, who.file_id) != (
            f["size"], f["mtime_ns"], f["volume"], f["file_id"]):
        return "It changed since the scan. Scan again to review the new version."
    return None
