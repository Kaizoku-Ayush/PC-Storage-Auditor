"""Local SQLite record of scans. Holds metadata only, never file contents."""
import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scans(
  id INTEGER PRIMARY KEY, phase INTEGER NOT NULL, status TEXT NOT NULL,
  created REAL NOT NULL, finished REAL);
CREATE TABLE IF NOT EXISTS directories(
  id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans(id),
  parent_id INTEGER REFERENCES directories(id), depth INTEGER NOT NULL, path TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',
  total_size INTEGER NOT NULL DEFAULT 0, total_allocated INTEGER NOT NULL DEFAULT 0,
  total_files INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS dir_pending ON directories(scan_id, id) WHERE state='pending';
CREATE INDEX IF NOT EXISTS dir_parent ON directories(parent_id);
CREATE INDEX IF NOT EXISTS dir_depth ON directories(scan_id, depth);
CREATE INDEX IF NOT EXISTS dir_size ON directories(scan_id, total_allocated);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans(id),
  dir_id INTEGER NOT NULL REFERENCES directories(id), name TEXT NOT NULL, ext TEXT NOT NULL,
  size INTEGER NOT NULL, allocated INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  atime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL, attrs INTEGER NOT NULL,
  reparse_tag INTEGER NOT NULL, volume TEXT, file_id TEXT, links INTEGER,
  cloud_only INTEGER NOT NULL, counted INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS file_dir ON files(dir_id);
CREATE INDEX IF NOT EXISTS file_size ON files(scan_id, size);
CREATE INDEX IF NOT EXISTS file_ext ON files(scan_id, ext);
CREATE INDEX IF NOT EXISTS file_links ON files(scan_id, volume, file_id) WHERE links > 1;
CREATE TABLE IF NOT EXISTS issues(
  id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans(id), ts REAL NOT NULL,
  kind TEXT NOT NULL, path TEXT NOT NULL, detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS issue_scan ON issues(scan_id, kind);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, event TEXT NOT NULL, scan_id INTEGER,
  detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS overviews(
  scan_id INTEGER PRIMARY KEY REFERENCES scans(id), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hashes(
  volume TEXT NOT NULL, file_id TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  kind TEXT NOT NULL, digest TEXT NOT NULL,
  PRIMARY KEY(volume, file_id, size, mtime_ns, kind)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS duplicate_groups(
  id INTEGER PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS duplicate_files(
  group_id INTEGER NOT NULL REFERENCES duplicate_groups(id),
  file INTEGER NOT NULL REFERENCES files(id), PRIMARY KEY(group_id, file)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS duplicate_file ON duplicate_files(file);
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL, volume TEXT,
  file_id TEXT, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, file INTEGER NOT NULL,
  accepted TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'active', ended REAL,
  reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS decision_path ON decisions(path COLLATE NOCASE)
  WHERE state='active';
CREATE INDEX IF NOT EXISTS decision_file ON decisions(volume, file_id) WHERE state='active';
CREATE TABLE IF NOT EXISTS user_exclusions(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, path TEXT NOT NULL, undone REAL);
CREATE INDEX IF NOT EXISTS decision_moved ON decisions(file) WHERE state='moved';
CREATE TABLE IF NOT EXISTS cleanups(
  id INTEGER PRIMARY KEY, started REAL NOT NULL, finished REAL, status TEXT NOT NULL,
  before TEXT, after TEXT, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS cleanup_items(
  id INTEGER PRIMARY KEY, cleanup_id INTEGER NOT NULL REFERENCES cleanups(id),
  decision INTEGER NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL,
  allocated INTEGER NOT NULL, rule TEXT, volume TEXT, file_id TEXT,
  state TEXT NOT NULL DEFAULT 'not reached', reason TEXT NOT NULL DEFAULT '', bin_path TEXT,
  ts REAL);
CREATE INDEX IF NOT EXISTS cleanup_item ON cleanup_items(cleanup_id);
"""

# Columns added after the first release of the database: (table, column, definition).
_ADDED = (("directories", "newest_ns", "INTEGER NOT NULL DEFAULT 0"), ("files", "rule", "TEXT"),
          ("files", "classification", "TEXT"), ("files", "suggested", "INTEGER NOT NULL DEFAULT 0"),
          ("files", "synced", "INTEGER NOT NULL DEFAULT 0"))
_LATE_INDEXES = """
CREATE INDEX IF NOT EXISTS file_suggested ON files(scan_id, allocated) WHERE suggested=1;
"""

# Freed only if this is the file's sole name; other hard links would keep the data.
RECOVERABLE = "CASE WHEN COALESCE(f.links,1)<=1 THEN f.allocated ELSE 0 END"

_FILE_COLUMNS = ("scan_id, dir_id, name, ext, size, allocated, mtime_ns, atime_ns, ctime_ns, attrs,"
                 " reparse_tag, volume, file_id, links, cloud_only")


def shown_scans(db) -> tuple[int, ...]:
    """One classified scan per drive: all of C: if scanned, else its user folders; then Z:."""
    latest = dict(db.execute("SELECT s.phase, MAX(s.id) FROM scans s JOIN overviews o ON"
                             " o.scan_id=s.id WHERE s.status='completed' GROUP BY s.phase").fetchall())
    return tuple(i for i in (latest.get(2) or latest.get(1), latest.get(3)) if i)


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(_SCHEMA)
        for table, column, definition in _ADDED:
            if column not in {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        self.db.executescript(_LATE_INDEXES)

    def close(self):
        self.db.close()

    # writing -----------------------------------------------------------------
    def create_scan(self, phase: int, roots: list[str]) -> int:
        self.db.execute("BEGIN IMMEDIATE")
        scan_id = self.db.execute("INSERT INTO scans(phase, status, created) VALUES(?,?,?)",
                                  (phase, "created", time.time())).lastrowid
        self.add_directories(scan_id, None, 0, roots)
        self.log("scan_created", scan_id, f"phase {phase}: " + "; ".join(roots))
        self.db.execute("COMMIT")
        return scan_id

    def set_status(self, scan_id: int, status: str):
        finished = time.time() if status == "completed" else None
        self.db.execute("UPDATE scans SET status=?, finished=? WHERE id=?",
                        (status, finished, scan_id))
        self.log("scan_" + status, scan_id, "")

    def log(self, event: str, scan_id: int | None, detail: str):
        self.db.execute("INSERT INTO audit_log(ts, event, scan_id, detail) VALUES(?,?,?,?)",
                        (time.time(), event, scan_id, detail))

    def add_directories(self, scan_id, parent_id, depth, paths):
        self.db.executemany(
            "INSERT INTO directories(scan_id, parent_id, depth, path) VALUES(?,?,?,?)",
            [(scan_id, parent_id, depth, p) for p in paths])

    def add_files(self, rows):
        self.db.executemany(
            f"INSERT INTO files({_FILE_COLUMNS}) VALUES({','.join('?' * 15)})", rows)

    def add_issue(self, scan_id, kind, path, detail=""):
        path = path.encode("utf-8", "backslashreplace").decode("utf-8")
        self.db.execute("INSERT INTO issues(scan_id, ts, kind, path, detail) VALUES(?,?,?,?,?)",
                        (scan_id, time.time(), kind, path, detail))

    def next_directory(self, scan_id):
        return self.db.execute("SELECT id, depth, path FROM directories WHERE scan_id=? AND"
                               " state='pending' ORDER BY id DESC LIMIT 1", (scan_id,)).fetchone()

    def set_directory_state(self, dir_id, state):
        self.db.execute("UPDATE directories SET state=? WHERE id=?", (state, dir_id))

    def compute_totals(self, scan_id):
        """Count hard-linked data once, then add folder sizes up from the deepest level."""
        db = self.db
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE files SET counted=1 WHERE scan_id=? AND counted=0", (scan_id,))
        db.execute("""UPDATE files SET counted=0 WHERE scan_id=?1 AND links>1 AND id NOT IN
            (SELECT MIN(id) FROM files WHERE scan_id=?1 AND links>1 GROUP BY volume, file_id)""",
                   (scan_id,))
        db.execute("""UPDATE directories SET
            (total_size, total_allocated, total_files, newest_ns) =
            (SELECT COALESCE(SUM(size*counted),0), COALESCE(SUM(allocated*counted),0), COUNT(*),
                    COALESCE(MAX(MAX(mtime_ns, ctime_ns)),0)
             FROM files WHERE dir_id=directories.id) WHERE scan_id=?""", (scan_id,))
        deepest = db.execute("SELECT MAX(depth) FROM directories WHERE scan_id=?",
                             (scan_id,)).fetchone()[0] or 0
        for depth in range(deepest - 1, -1, -1):
            db.execute("""UPDATE directories SET
                (total_size, total_allocated, total_files, newest_ns) =
                (SELECT directories.total_size + COALESCE(SUM(c.total_size),0),
                        directories.total_allocated + COALESCE(SUM(c.total_allocated),0),
                        directories.total_files + COALESCE(SUM(c.total_files),0),
                        MAX(directories.newest_ns, COALESCE(MAX(c.newest_ns),0))
                 FROM directories c WHERE c.parent_id=directories.id)
                WHERE scan_id=? AND depth=?""", (scan_id, depth))
        db.execute("COMMIT")

    def drop_old_scans(self):
        """Forget the file lists of scans that a newer one has replaced; each can take 300 MB.

        The record that the scan happened, its problems and every decision are kept. So are file
        lists that approvals or duplicate groups still refer to. Works in short steps so that
        nothing else waits long for the database.
        """
        keep = set(shown_scans(self.db)) | {r[0] for r in self.db.execute("""
            SELECT MAX(s.id) FROM scans s JOIN overviews o ON o.scan_id=s.id
              WHERE s.status='completed' GROUP BY s.phase
            UNION SELECT f.scan_id FROM duplicate_files m JOIN files f ON f.id=m.file
            UNION SELECT f.scan_id FROM decisions x JOIN files f ON f.id=x.file
              WHERE x.kind='approved' AND x.state='active'""")}
        old = [r[0] for r in self.db.execute("""SELECT s.id FROM scans s WHERE s.id <
              (SELECT MAX(n.id) FROM scans n JOIN overviews o ON o.scan_id=n.id
               WHERE n.phase=s.phase AND n.status='completed')
            AND EXISTS (SELECT 1 FROM directories d WHERE d.scan_id=s.id)""") if r[0] not in keep]
        for scan_id in old:
            # Newest folders first, because a folder's parent is always recorded before it.
            for table in ("files", "directories"):
                while self.db.execute(f"""DELETE FROM {table} WHERE id IN (SELECT id FROM {table}
                        WHERE scan_id=? ORDER BY id DESC LIMIT 20000)""", (scan_id,)).rowcount:
                    pass
            self.log("old_scan_list_dropped", scan_id, "replaced by a newer scan")

    # reading -----------------------------------------------------------------
    def _all(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def scan(self, scan_id):
        rows = self._all("SELECT * FROM scans WHERE id=?", scan_id)
        return rows[0] if rows else None

    def latest_scan(self):
        row = self.db.execute("SELECT MAX(id) FROM scans").fetchone()
        return row[0]

    def summary(self, scan_id):
        return self._all("""SELECT COUNT(*) files, COALESCE(SUM(size*counted),0) size,
            COALESCE(SUM(allocated*counted),0) allocated, COALESCE(SUM(cloud_only),0) cloud_files,
            COALESCE(SUM(size*cloud_only),0) cloud_size, COALESCE(SUM(counted=0),0) extra_links,
            (SELECT COUNT(*) FROM directories WHERE scan_id=?1) directories
            FROM files WHERE scan_id=?1""", scan_id)[0]

    def roots(self, scan_id):
        return self._all("SELECT * FROM directories WHERE scan_id=? AND depth=0"
                         " ORDER BY total_allocated DESC", scan_id)

    def largest_directories(self, scan_id, limit=100, offset=0):
        return self._all("SELECT * FROM directories WHERE scan_id=?"
                         " ORDER BY total_allocated DESC, id LIMIT ? OFFSET ?",
                         scan_id, limit, offset)

    def largest_files(self, scan_id, limit=100, offset=0, min_size=0):
        return self._all("""SELECT f.*, rtrim(d.path,'\\') || '\\' || f.name AS path FROM files f
            JOIN directories d ON d.id=f.dir_id WHERE f.scan_id=? AND f.size>=?
            ORDER BY f.size DESC, f.id LIMIT ? OFFSET ?""", scan_id, min_size, limit, offset)

    def extensions(self, scan_id):
        return self._all("""SELECT ext, COUNT(*) files, SUM(allocated*counted) allocated
            FROM files WHERE scan_id=? GROUP BY ext""", scan_id)

    def older_than(self, scan_id, root, cutoff_ns):
        """Files under a root last modified before a time. Age alone says nothing about safety."""
        return self._all("""WITH RECURSIVE t(id) AS (SELECT ? UNION ALL
              SELECT d.id FROM directories d JOIN t ON d.parent_id=t.id)
            SELECT COUNT(*) files, COALESCE(SUM(allocated*counted),0) allocated FROM files
            WHERE scan_id=? AND mtime_ns<? AND dir_id IN (SELECT id FROM t)""",
                         root["id"], scan_id, cutoff_ns)[0]

    def issues(self, scan_id, limit=10_000):
        return self._all("SELECT kind, path, detail FROM issues WHERE scan_id=? ORDER BY id"
                         " LIMIT ?", scan_id, limit)

    def issue_counts(self, scan_id):
        return self._all("SELECT kind, COUNT(*) n FROM issues WHERE scan_id=? GROUP BY kind"
                         " ORDER BY n DESC", scan_id)

    # classification ----------------------------------------------------------
    def latest_completed(self, phase):
        return self.db.execute("SELECT MAX(id) FROM scans WHERE phase=? AND status='completed'",
                               (phase,)).fetchone()[0]

    def save_overview(self, scan_id, body: str):
        self.db.execute("INSERT OR REPLACE INTO overviews VALUES(?,?)", (scan_id, body))

    def totals_ready(self, scan_id):
        return not self.db.execute(
            "SELECT EXISTS(SELECT 1 FROM files WHERE scan_id=?1) AND NOT EXISTS"
            "(SELECT 1 FROM directories WHERE scan_id=?1 AND depth=0 AND newest_ns>0)",
            (scan_id,)).fetchone()[0]

    def directory(self, dir_id):
        return self._all("SELECT * FROM directories WHERE id=?", dir_id)[0]

    def directories_after(self, scan_id, last_id, limit):
        return self._all("SELECT * FROM directories WHERE scan_id=? AND id>? ORDER BY id LIMIT ?",
                         scan_id, last_id, limit)

    def children(self, scan_id, path):
        return self._all("""SELECT * FROM directories WHERE parent_id IN
            (SELECT id FROM directories WHERE scan_id=? AND path=? COLLATE NOCASE)""",
                         scan_id, path)

    def has_unread_folders(self, d):
        return bool(self.db.execute("""WITH RECURSIVE t(id, state) AS (
              SELECT id, state FROM directories WHERE id=? UNION ALL
              SELECT d.id, d.state FROM directories d JOIN t ON d.parent_id=t.id)
            SELECT EXISTS(SELECT 1 FROM t WHERE state IN ('error','pending'))""",
                                    (d["id"],)).fetchone()[0])

    def files_in(self, dir_id):
        return self._all("SELECT id, name, ext, mtime_ns, ctime_ns, attrs, reparse_tag, cloud_only"
                         " FROM files WHERE dir_id=?", dir_id)

    def save_verdicts(self, rows):
        self.db.executemany("UPDATE files SET rule=?, classification=?, suggested=?, synced=?"
                            " WHERE id=?", rows)

    def candidates(self, scan_id, limit=100, offset=0, classification=None):
        return self._all(f"""SELECT f.*, {RECOVERABLE} AS recoverable,
              rtrim(d.path,'\\') || '\\' || f.name AS path
            FROM files f JOIN directories d ON d.id=f.dir_id
            WHERE f.scan_id=? AND f.suggested=1 AND (?2 IS NULL OR f.classification=?2)
            ORDER BY f.allocated DESC, f.id LIMIT ? OFFSET ?""",
                         scan_id, classification, limit, offset)

    def rule_totals(self, scan_id):
        return self._all(f"""SELECT f.rule, COUNT(*) files, SUM(f.allocated*f.counted) allocated,
            SUM({RECOVERABLE}) recoverable, SUM(f.synced) synced FROM files f
            WHERE f.scan_id=? GROUP BY f.rule ORDER BY allocated DESC""", scan_id)

    def largest_by_rule(self, scan_id, rule, limit=10):
        return self._all("""SELECT d.path, COUNT(*) files, SUM(f.allocated*f.counted) allocated
            FROM files f JOIN directories d ON d.id=f.dir_id WHERE f.scan_id=? AND f.rule=?
            GROUP BY d.id ORDER BY allocated DESC LIMIT ?""", scan_id, rule, limit)

    def files_with_ext(self, scan_id, exts, limit=50):
        marks = ",".join("?" * len(exts))
        return self._all(f"""SELECT f.*, rtrim(d.path,'\\') || '\\' || f.name AS path
            FROM files f JOIN directories d ON d.id=f.dir_id
            WHERE f.scan_id=? AND f.ext IN ({marks}) ORDER BY f.size DESC LIMIT ?""",
                         scan_id, *exts, limit)

    def shortcut_names(self, scan_id):
        return [r["name"][:-4] for r in
                self._all("SELECT name FROM files WHERE scan_id=? AND ext='.lnk'", scan_id)]

    def is_classified(self, scan_id) -> bool:
        return bool(self.db.execute("SELECT 1 FROM overviews WHERE scan_id=?",
                                    (scan_id,)).fetchone())

    # cleanups ----------------------------------------------------------------
    def begin_cleanup(self, decision_ids, before: str) -> int:
        """Write down everything that was confirmed before anything is moved."""
        db = self.db
        db.execute("BEGIN IMMEDIATE")
        number = db.execute("INSERT INTO cleanups(started, status, before) VALUES(?,'running',?)",
                            (time.time(), before)).lastrowid
        db.executemany("""INSERT INTO cleanup_items(cleanup_id, decision, path, size, allocated,
              rule, volume, file_id)
            SELECT ?, x.id, x.path, x.size, COALESCE(f.allocated, x.size), f.rule, x.volume,
              x.file_id FROM decisions x LEFT JOIN files f ON f.id=x.file WHERE x.id=?""",
                       [(number, i) for i in decision_ids])
        self.log("cleanup_started", None, f"cleanup {number}: {len(decision_ids)} files confirmed")
        db.execute("COMMIT")
        return number

    def item_state(self, item_id, state, reason="", bin_path=None):
        self.db.execute("UPDATE cleanup_items SET state=?, reason=?, bin_path=?, ts=? WHERE id=?",
                        (state, reason, bin_path, time.time(), item_id))
        if state == "uncertain":
            self.log("file_uncertain", None, reason)

    def item_skipped(self, item, reason):
        self.item_state(item["id"], "skipped", reason)
        self.log("file_skipped", None, f"{item['path']}: {reason}")

    def item_moved(self, item, bin_path):
        self.db.execute("BEGIN IMMEDIATE")
        self.item_state(item["id"], "moved", "", bin_path)
        self.db.execute("UPDATE decisions SET state='moved', ended=? WHERE id=?",
                        (time.time(), item["decision"]))
        self.log("file_recycled", None, f"{item['path']} -> {bin_path}")
        self.db.execute("COMMIT")

    def end_cleanup(self, number, status, after, note):
        self.db.execute("UPDATE cleanups SET status=?, finished=?, after=?, note=? WHERE id=?",
                        (status, time.time(), after, note, number))
        self.log("cleanup_" + status, None, f"cleanup {number}" + (f": {note}" if note else ""))

    def cleanup(self, number) -> dict | None:
        rows = self._all("SELECT * FROM cleanups WHERE id=?", number)
        return rows[0] if rows else None

    def cleanup_items(self, number):
        return self._all("SELECT * FROM cleanup_items WHERE cleanup_id=? ORDER BY id", number)

    def unfinished_cleanups(self):
        return self._all("SELECT * FROM cleanups WHERE status='running'")

    # duplicates --------------------------------------------------------------
    @staticmethod
    def _comparable(scan_ids):
        """Skip online-only files, links, and anything belonging to Windows or a program."""
        ids = ",".join(str(int(i)) for i in scan_ids)
        return f"""f.scan_id IN ({ids}) AND f.cloud_only=0 AND f.file_id IS NOT NULL
            AND f.reparse_tag=0 AND (f.classification IS NULL OR f.rule='inventory-only'
              OR (f.classification<>'protected' AND f.rule<>'app-unknown'))"""

    def shared_sizes(self, scan_ids, min_size):
        rows = self._all(f"""SELECT f.size FROM files f WHERE {self._comparable(scan_ids)}
            AND f.size>=? GROUP BY f.size HAVING COUNT(DISTINCT f.volume || f.file_id)>1
            ORDER BY f.size DESC""", min_size)
        return [r["size"] for r in rows]

    def files_of_size(self, scan_ids, size):
        """One entry per real file, so hard links are not mistaken for copies."""
        return self._all(f"""SELECT f.*, rtrim(d.path,'\\') || '\\' || f.name AS path, MIN(f.id)
            FROM files f JOIN directories d ON d.id=f.dir_id
            WHERE {self._comparable(scan_ids)} AND f.size=? GROUP BY f.volume, f.file_id""", size)

    def cached_hash(self, f, kind):
        row = self.db.execute("SELECT digest FROM hashes WHERE volume=? AND file_id=? AND size=?"
                              " AND mtime_ns=? AND kind=?",
                              (f["volume"], f["file_id"], f["size"], f["mtime_ns"], kind)).fetchone()
        return row and row[0]

    def cache_hash(self, f, kind, digest):
        self.db.execute("INSERT OR REPLACE INTO hashes VALUES(?,?,?,?,?,?)",
                        (f["volume"], f["file_id"], f["size"], f["mtime_ns"], kind, digest))

    def replace_duplicates(self, groups):
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("DELETE FROM duplicate_files")
        self.db.execute("DELETE FROM duplicate_groups")
        for size, digest, files in groups:
            gid = self.db.execute("INSERT INTO duplicate_groups(size, sha256) VALUES(?,?)",
                                  (size, digest)).lastrowid
            self.db.executemany("INSERT INTO duplicate_files VALUES(?,?)",
                                [(gid, f) for f in files])
        self.db.execute("COMMIT")

    def duplicate_groups(self, limit=100, offset=0):
        groups = self._all("""SELECT g.*, COUNT(*) copies, (COUNT(*)-1)*g.size extra
            FROM duplicate_groups g JOIN duplicate_files m ON m.group_id=g.id
            GROUP BY g.id ORDER BY extra DESC, g.id LIMIT ? OFFSET ?""", limit, offset)
        for g in groups:
            g["files"] = self._all("""SELECT f.*, rtrim(d.path,'\\') || '\\' || f.name AS path
                FROM duplicate_files m JOIN files f ON f.id=m.file JOIN directories d
                ON d.id=f.dir_id WHERE m.group_id=? ORDER BY path""", g["id"])
        return groups

    def duplicate_totals(self):
        return self._all("""SELECT COUNT(*) groups, COALESCE(SUM(n),0) files,
            COALESCE(SUM((n-1)*size),0) extra FROM (SELECT g.size, COUNT(*) n
            FROM duplicate_groups g JOIN duplicate_files m ON m.group_id=g.id GROUP BY g.id)""")[0]
