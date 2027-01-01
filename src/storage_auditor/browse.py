"""Read-only, paged queries for the window. The connection itself cannot write."""
import json
import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

from .kinds import KIND_OF, KINDS, by_kind
from .store import RECOVERABLE, shown_scans

_PATH = "rtrim(d.path,'\\') || '\\' || f.name"
_FILE_SORTS = {"name": "f.name COLLATE NOCASE", "size": "f.size", "allocated": "f.allocated",
               "mtime_ns": "f.mtime_ns", "ext": "f.ext", "classification": "f.classification",
               "path": "d.path COLLATE NOCASE", "category": "f.rule", "reason": "f.rule"}
_GROUP_SORTS = {"name": "name COLLATE NOCASE", "size": "size", "copies": "copies", "extra": "extra"}
_HIDDEN_SORTS = {"path": "path COLLATE NOCASE", "hidden": "hidden", "name": "path COLLATE NOCASE"}
# Leaves out files already approved or rejected, and anything in an excluded folder.
_UNDECIDED = f"""NOT EXISTS (SELECT 1 FROM decisions x WHERE x.state='active'
      AND x.path = ({_PATH}) COLLATE NOCASE)
    AND f.id NOT IN (SELECT file FROM decisions WHERE state='moved')
    AND NOT EXISTS (SELECT 1 FROM user_exclusions e WHERE e.undone IS NULL
      AND (e.path = ({_PATH}) COLLATE NOCASE
        OR substr({_PATH}, 1, length(e.path)+1) = (e.path || '\\') COLLATE NOCASE))"""
_FOLDER_SORTS = {"name": "path COLLATE NOCASE", "path": "path COLLATE NOCASE",
                 "allocated": "total_allocated", "files": "total_files", "mtime_ns": "newest_ns"}
_CONTENT_SORTS = {"name", "allocated", "files", "mtime_ns", "classification"}
_SUBTREE = ("WITH RECURSIVE t(id) AS (SELECT ? UNION ALL"
            " SELECT x.id FROM directories x JOIN t ON x.parent_id=t.id) ")


class Page(NamedTuple):
    rows: list
    total: int
    size: int | None = None  # space the whole result would free, where that is meaningful


@dataclass(frozen=True)
class FileQuery:
    scan_ids: tuple
    under: int | None = None  # a folder id: that folder and everything below it
    min_size: int = 0
    kind: str | None = None
    classification: str | None = None
    text: str = ""
    candidates: bool = False  # only files that may be approved and have no decision yet
    everything: bool = False  # with candidates: also those the rules do not suggest
    rule: str | None = None
    ext: str = ""
    folder: str = ""
    sort: str = "size"
    descending: bool = True


def _order(allowed, sort, descending) -> str:
    if sort not in allowed:
        raise ValueError(f"Cannot sort by {sort!r}")
    column = allowed[sort] if isinstance(allowed, dict) else sort
    return f"ORDER BY {column} {'DESC' if descending else 'ASC'}"


def _like(text: str) -> str:
    for c in "\\%_":
        text = text.replace(c, "\\" + c)
    return f"%{text}%"


class Browser:
    def __init__(self, path: str):
        self.db = sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=30,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row

    def close(self):
        self.db.close()

    def _all(self, sql, args=()):
        return [dict(r) for r in self.db.execute(sql, args)]

    # scans -------------------------------------------------------------------
    def phases(self) -> dict[int, dict]:
        """The latest scan of each phase, and the latest one ready to be shown."""
        out = {}
        for phase in (1, 2, 3):
            last = self._all("SELECT s.*, o.scan_id IS NOT NULL AS classified FROM scans s LEFT JOIN"
                             " overviews o ON o.scan_id=s.id WHERE phase=? ORDER BY id DESC LIMIT 1",
                             (phase,))
            shown = self._all("SELECT s.* FROM scans s JOIN overviews o ON o.scan_id=s.id"
                              " WHERE phase=? AND status='completed' ORDER BY id DESC LIMIT 1",
                              (phase,))
            done = self._all("SELECT 1 FROM scans WHERE phase=? AND status='completed' LIMIT 1",
                             (phase,))
            out[phase] = {"last": last[0] if last else None, "shown": shown[0] if shown else None,
                          "ever_completed": bool(done)}
        return out

    def shown_scans(self) -> tuple[int, ...]:
        return shown_scans(self.db)

    def overview(self, scan_id) -> dict:
        row = self.db.execute("SELECT body FROM overviews WHERE scan_id=?", (scan_id,)).fetchone()
        return json.loads(row[0])

    # folders -----------------------------------------------------------------
    def roots(self, scan_ids) -> list[dict]:
        marks = ",".join("?" * len(scan_ids))
        return self._named(self._all(f"SELECT * FROM directories WHERE scan_id IN ({marks}) AND"
                                     " depth=0 ORDER BY total_allocated DESC", scan_ids))

    def folder(self, dir_id) -> dict:
        return self._named(self._all("SELECT * FROM directories WHERE id=?", (dir_id,)))[0]

    def subfolders(self, dir_id, limit, offset) -> Page:
        rows = self._all("SELECT * FROM directories WHERE parent_id=? ORDER BY total_allocated DESC,"
                         " id LIMIT ? OFFSET ?", (dir_id, limit, offset))
        total = self.db.execute("SELECT COUNT(*) FROM directories WHERE parent_id=?",
                                (dir_id,)).fetchone()[0]
        return Page(self._named(rows), total)

    def contents(self, dir_id, sort, descending, limit, offset) -> Page:
        """Folders and files directly inside one folder."""
        order = _order(_CONTENT_SORTS, sort, descending).replace(" name ", " name COLLATE NOCASE ")
        rows = self._all(f"""SELECT * FROM (
              SELECT 'folder' type, id, path name, path, total_allocated allocated,
                total_files files, newest_ns mtime_ns, NULL classification, NULL ext, state
              FROM directories WHERE parent_id=?1
              UNION ALL SELECT 'file', id, name, NULL, allocated, 1, mtime_ns, classification, ext,
                NULL FROM files WHERE dir_id=?1) {order}, id LIMIT ?2 OFFSET ?3""",
                         (dir_id, limit, offset))
        for r in rows:
            if r["type"] == "folder":
                r["name"] = os.path.basename(r["path"])
        total = self.db.execute("SELECT (SELECT COUNT(*) FROM directories WHERE parent_id=?1) +"
                                " (SELECT COUNT(*) FROM files WHERE dir_id=?1)",
                                (dir_id,)).fetchone()[0]
        return Page(rows, total)

    @staticmethod
    def _named(rows):
        for r in rows:
            r["name"] = os.path.basename(r["path"].rstrip("\\")) or r["path"]
            r["allocated"], r["files"] = r["total_allocated"], r["total_files"]
            r["mtime_ns"] = r["newest_ns"]
        return rows

    def _scope(self, query: FileQuery) -> tuple[str, str, list, list]:
        """(CTE, condition, CTE arguments, condition arguments) for the folder being viewed."""
        if query.under is not None:
            d = self.folder(query.under)
            alone = self.db.execute("SELECT COUNT(*) FROM directories WHERE scan_id=? AND depth=0",
                                    (d["scan_id"],)).fetchone()[0] == 1
            if d["depth"] or not alone:
                return _SUBTREE, "{dir} IN (SELECT id FROM t)", [query.under], []
            query = replace(query, scan_ids=(d["scan_id"],))  # whole scan: no need to walk it
        marks = ",".join("?" * len(query.scan_ids))
        return "", f"{{scan}} IN ({marks})", [], list(query.scan_ids)

    def folders(self, query: FileQuery, limit, offset) -> Page:
        cte, where, cte_args, args = self._scope(query)
        where = where.format(dir="id", scan="scan_id")
        if query.under is not None:
            where, args = where + " AND id<>?", args + [query.under]
        if query.min_size:
            where, args = where + " AND total_allocated>=?", args + [query.min_size]
        if query.text:
            where, args = where + " AND path LIKE ? ESCAPE '\\'", args + [_like(query.text)]
        sort = query.sort if query.sort in _FOLDER_SORTS else "allocated"
        order = _order(_FOLDER_SORTS, sort, query.descending)
        rows = self._all(f"{cte}SELECT * FROM directories WHERE {where} {order}, id LIMIT ?"
                         " OFFSET ?", [*cte_args, *args, limit, offset])
        total = self.db.execute(f"{cte}SELECT COUNT(*) FROM directories WHERE {where}",
                                [*cte_args, *args]).fetchone()[0]
        return Page(self._named(rows), total)

    # files -------------------------------------------------------------------
    def files(self, query: FileQuery, limit, offset) -> Page:
        cte, where, cte_args, args = self._scope(query)
        where = where.format(dir="f.dir_id", scan="f.scan_id")
        if query.min_size:
            where, args = where + " AND f.size>=?", args + [query.min_size]
        if query.classification:
            where, args = where + " AND f.classification=?", args + [query.classification]
        if query.kind:
            exts = list(KIND_OF) if query.kind == "Other" else KINDS[query.kind].split()
            negate = "NOT " if query.kind == "Other" else ""
            where += f" AND f.ext {negate}IN ({','.join('?' * len(exts))})"
            args = args + exts
        if query.text:
            where, args = where + " AND f.name LIKE ? ESCAPE '\\'", args + [_like(query.text)]
        if query.rule:
            where, args = where + " AND f.rule=?", args + [query.rule]
        if query.ext:
            where, args = where + " AND f.ext=?", args + ["." + query.ext.lower().lstrip(".")]
        if query.folder:
            where, args = where + " AND d.path LIKE ? ESCAPE '\\'", args + [_like(query.folder)]
        source, size = "files f", None
        if query.candidates:
            allowed = "f.classification IN ('high','review')" if query.everything \
                else "f.suggested=1"
            where += f" AND {allowed} AND f.cloud_only=0 AND {_UNDECIDED}"
        if query.candidates or query.folder:
            source += " JOIN directories d ON d.id=f.dir_id"
        order = _order(_FILE_SORTS, query.sort, query.descending)
        rows = self._all(f"{cte}SELECT f.*, {_PATH} AS path FROM files f JOIN directories d ON"
                         f" d.id=f.dir_id WHERE {where} {order}, f.id LIMIT ? OFFSET ?",
                         [*cte_args, *args, limit, offset])
        total, size = self.db.execute(
            f"{cte}SELECT COUNT(*), {f'SUM({RECOVERABLE})' if query.candidates else 'NULL'}"
            f" FROM {source} WHERE {where}", [*cte_args, *args]).fetchone()
        return Page(rows, total, size)

    def candidate_ids(self, query: FileQuery) -> list[int]:
        """Every match, not just a page, so a whole category can be listed for approval."""
        scans = self.shown_scans()
        if not scans:
            return []
        return [r["id"] for r in self.files(replace(query, scan_ids=scans), -1, 0).rows]

    # decisions ---------------------------------------------------------------
    def queue(self, sort, descending, limit, offset, synced: bool | None = None) -> Page:
        where = "x.kind='approved' AND x.state='active'"
        where += "" if synced is None else f" AND f.synced={int(synced)}"
        source = f"""decisions x JOIN files f ON f.id=x.file JOIN directories d ON d.id=f.dir_id
            WHERE {where}"""
        rows = self._all(f"SELECT f.*, {_PATH} AS path, x.id AS decision FROM {source}"
                         f" {_order(_FILE_SORTS, sort, descending)}, x.id LIMIT ? OFFSET ?",
                         (limit, offset))
        return Page(rows, *self.db.execute(
            f"SELECT COUNT(*), COALESCE(SUM({RECOVERABLE}),0) FROM {source}").fetchone())

    def queue_groups(self) -> list[dict]:
        """What is in the queue, by category."""
        return self._all(f"""SELECT f.rule, f.classification, COUNT(*) files,
            SUM(f.allocated) allocated, SUM({RECOVERABLE}) recoverable, SUM(f.synced) synced
            FROM decisions x JOIN files f ON f.id=x.file
            WHERE x.kind='approved' AND x.state='active'
            GROUP BY f.rule, f.classification ORDER BY allocated DESC""")

    def hidden(self, sort, descending, limit, offset) -> Page:
        """Rejected files and excluded folders."""
        source = """(SELECT id, path, 'Rejected file' hidden FROM decisions WHERE kind='rejected'
              AND state='active' UNION ALL
            SELECT id, path, 'Excluded folder' FROM user_exclusions WHERE undone IS NULL)"""
        rows = self._all(f"SELECT * FROM {source} {_order(_HIDDEN_SORTS, sort, descending)}, id"
                         " LIMIT ? OFFSET ?", (limit, offset))
        for r in rows:
            r["name"] = os.path.basename(r["path"]) or r["path"]
        return Page(rows, self.db.execute(f"SELECT COUNT(*) FROM {source}").fetchone()[0])

    # history -----------------------------------------------------------------
    def cleanups(self, sort, descending, limit, offset) -> Page:
        source = """(SELECT c.*, COUNT(i.id) planned, COALESCE(SUM(i.state='moved'),0) moved,
              COALESCE(SUM(i.state='skipped'),0) skipped,
              COALESCE(SUM((i.state='moved')*i.allocated),0) moved_size
            FROM cleanups c LEFT JOIN cleanup_items i ON i.cleanup_id=c.id GROUP BY c.id)"""
        order = _order({"started", "moved", "skipped", "moved_size", "status"}, sort, descending)
        return Page(self._all(f"SELECT * FROM {source} {order}, id LIMIT ? OFFSET ?",
                              (limit, offset)),
                    self.db.execute("SELECT COUNT(*) FROM cleanups").fetchone()[0])

    def cleanup_items(self, number, sort, descending, limit, offset) -> Page:
        sorts = {"name": "path COLLATE NOCASE", "path": "path COLLATE NOCASE",
                 "allocated": "allocated", "state": "state", "outcome": "reason"}
        rows = self._all(f"SELECT * FROM cleanup_items WHERE cleanup_id=?"
                         f" {_order(sorts, sort, descending)}, id LIMIT ? OFFSET ?",
                         (number, limit, offset))
        for r in rows:
            r["name"] = os.path.basename(r["path"])
        return Page(rows, self.db.execute("SELECT COUNT(*) FROM cleanup_items WHERE cleanup_id=?",
                                          (number,)).fetchone()[0])

    def events(self, sort, descending, limit, offset) -> Page:
        order = _order({"ts", "event", "detail"}, sort, descending)
        return Page(self._all(f"SELECT * FROM audit_log {order}, id DESC LIMIT ? OFFSET ?",
                              (limit, offset)),
                    self.db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])

    # duplicates --------------------------------------------------------------
    def duplicate_state(self) -> dict:
        when = self.db.execute("SELECT MAX(ts) FROM audit_log WHERE"
                               " event='duplicates_completed'").fetchone()[0]
        used = {r["scan_id"] for r in self._all("SELECT DISTINCT f.scan_id FROM duplicate_files m"
                                                " JOIN files f ON f.id=m.file")}
        return {"compared": when, "can_compare": bool(self.shown_scans()),
                "outdated": bool(used - set(self.shown_scans()))}

    def duplicates(self, sort, descending, limit, offset) -> Page:
        groups = """(SELECT g.id, g.size, g.sha256, COUNT(*) copies, (COUNT(*)-1)*g.size extra,
              MIN(f.name) name FROM duplicate_groups g JOIN duplicate_files m ON m.group_id=g.id
              JOIN files f ON f.id=m.file GROUP BY g.id)"""
        rows = self._all(f"SELECT * FROM {groups} {_order(_GROUP_SORTS, sort, descending)}, id"
                         " LIMIT ? OFFSET ?", (limit, offset))
        return Page(rows, self.db.execute("SELECT COUNT(*) FROM duplicate_groups").fetchone()[0])

    def copies(self, group_id, sort, descending, limit, offset) -> Page:
        source = """duplicate_files m JOIN files f ON f.id=m.file JOIN directories d
            ON d.id=f.dir_id WHERE m.group_id=?"""
        rows = self._all(f"""SELECT f.*, {_PATH} AS path, (SELECT x.kind FROM decisions x
              WHERE x.state='active' AND x.path = ({_PATH}) COLLATE NOCASE) AS decided
            FROM {source} {_order(_FILE_SORTS, sort, descending)}, f.id LIMIT ? OFFSET ?""",
                         (group_id, limit, offset))
        return Page(rows, self.db.execute(f"SELECT COUNT(*) FROM {source}",
                                          (group_id,)).fetchone()[0])

    def file(self, file_id) -> dict:
        return self._all(f"SELECT f.*, {_PATH} AS path FROM files f JOIN directories d ON"
                         " d.id=f.dir_id WHERE f.id=?", (file_id,))[0]

    def kinds(self, scan_ids, under) -> list[tuple[str, int, int]]:
        cte, where, cte_args, args = self._scope(FileQuery(scan_ids, under))
        where = where.format(dir="f.dir_id", scan="f.scan_id")
        return by_kind(self._all(f"{cte}SELECT f.ext, COUNT(*) files, SUM(f.allocated*f.counted)"
                                 f" allocated FROM files f WHERE {where} GROUP BY f.ext",
                                 [*cte_args, *args]))
