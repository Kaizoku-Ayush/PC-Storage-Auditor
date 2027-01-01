"""Run with: uv run pytest -m slow -s"""
import json
import time

import pytest
from PySide6.QtCore import Qt, QTimer

from storage_auditor.analysis import overview
from storage_auditor.ui.window import MainWindow

FOLDERS, FILES = 50_000, 1_000_000


@pytest.fixture
def million(store, policy):
    db = store.db
    db.execute("BEGIN")
    db.execute("INSERT INTO scans VALUES(1, 2, 'completed', 1, 2)")
    db.execute("INSERT INTO directories(id, scan_id, depth, path, state) VALUES(1,1,0,'C:\\','done')")
    # 25,000 folders directly under the root, the rest nested below them.
    db.execute(f"""WITH RECURSIVE n(i) AS (SELECT 2 UNION ALL SELECT i+1 FROM n WHERE i<{FOLDERS})
        INSERT INTO directories(id, scan_id, parent_id, depth, path, state)
        SELECT i, 1, CASE WHEN i<=25001 THEN 1 ELSE i-25000 END, CASE WHEN i<=25001 THEN 1 ELSE 2
        END, CASE WHEN i<=25001 THEN 'C:\\d'||i ELSE 'C:\\d'||(i-25000)||'\\s'||i END, 'done'
        FROM n""")
    db.execute(f"""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<{FILES})
        INSERT INTO files(scan_id, dir_id, name, ext, size, allocated, mtime_ns, atime_ns, ctime_ns,
          attrs, reparse_tag, volume, file_id, links, cloud_only, rule, classification)
        SELECT 1, 1+i%{FOLDERS}, 'file'||i||'.zip', '.zip', (i*7919)%2000000000, (i*7919)%2000000000,
          1, 1, 1, 0, 0, 'v', i, 1, 0, 'unknown', 'unknown' FROM n""")
    db.execute("COMMIT")
    store.compute_totals(1)
    store.save_overview(1, json.dumps(overview(store, policy, 1)))


@pytest.mark.slow
def test_window_stays_responsive_with_a_million_files(million, store, policy, qtbot):
    w = MainWindow(store.path, policy)
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    gaps, last = [], [time.perf_counter()]

    def beat():
        now = time.perf_counter()
        gaps.append(now - last[0])
        last[0] = now

    timer = QTimer(interval=5)
    timer.timeout.connect(beat)
    timer.start()

    def step(name, action, done, limit):
        start = time.perf_counter()
        gaps.clear()
        action()
        qtbot.waitUntil(done, timeout=30_000)
        took = time.perf_counter() - start
        print(f"{name:<28} ready in {took:6.2f} s, longest freeze {max(gaps, default=0) * 1000:4.0f} ms")
        assert took < limit, name
        assert max(gaps, default=0) < 0.25, name

    ex, large = w.explorer, w.large_files
    try:
        step("dashboard", lambda: None, lambda: w.dashboard.ready, 3)
        step("large files", lambda: w.show_page("large"), lambda: len(large.table.rows) == 100, 3)
        step("large files, next page", large.table.next.click,
             lambda: large.table.status.text().startswith("101"), 3)
        step("search all names", lambda: large.filters.text.setText("file77777"),
             lambda: 0 < large.table.total < 1000, 5)
        step("explorer root", lambda: w.show_page("explorer"), lambda: ex.contents.loaded_once, 4)
        step("expand 25,000 folders", lambda: ex.tree.topLevelItem(0).setExpanded(True),
             lambda: ex.tree.topLevelItem(0).childCount() == 201, 3)
        step("largest files in a drive", lambda: ex.tabs.setCurrentIndex(2),
             lambda: ex.files.loaded_once, 5)
        step("kinds of file in a drive", lambda: ex.tabs.setCurrentIndex(3),
             lambda: bool(ex.kinds._rows), 8)
    finally:
        timer.stop()
        w.shut_down()
