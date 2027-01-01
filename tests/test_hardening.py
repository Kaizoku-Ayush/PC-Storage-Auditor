"""Problems found in the Stage 7 security review, each kept fixed by a test."""
import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from conftest import make
from PySide6.QtCore import Qt
from test_approvals import box  # noqa: F401  (fixture)
from test_classifier import U, verdict

from storage_auditor import winfs
from storage_auditor.cleanup import bin as recycle_bin
from storage_auditor.cleanup import gate, recycle
from storage_auditor.duplicates import find_duplicates
from storage_auditor.lock import hold
from storage_auditor.policy import PolicyError, load_policy
from storage_auditor.report import visible
from storage_auditor.ui import app
from storage_auditor.ui.widgets import _Model


def test_running_program_counts_as_in_use(tmp_path):
    exe = tmp_path / "runner.exe"
    shutil.copy(os.path.expandvars(r"%WINDIR%\System32\PING.EXE"), exe)
    assert winfs.in_use(str(exe)) is False
    before = exe.stat().st_mtime_ns
    p = subprocess.Popen([str(exe), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        assert winfs.in_use(str(exe)) is True
    finally:
        p.kill()
        p.wait()
    assert exe.stat().st_mtime_ns == before


def test_recycling_some_other_file_stops_the_run(tmp_path, monkeypatch):
    path = tmp_path / "mine.txt"
    path.write_text("x")
    monkeypatch.setattr(recycle, "_ask_windows", lambda p: "C:\\$Recycle.Bin\\S-1\\$Rother.txt")
    with pytest.raises(recycle.Uncertain):
        recycle.recycle(str(path))


@pytest.mark.parametrize("folder", [U + r"\OneDrive - School\Documents", r"C:\OneDrive\Documents"])
def test_onedrive_is_recognised_by_name_when_windows_does_not_report_it(folder):
    assert verdict(folder + r"\old.zip").synced


def test_similar_names_are_not_onedrive():
    assert not verdict(U + r"\Downloads\OneDrive\old.zip").synced
    assert not verdict(U + r"\OneDriver\old.zip").synced


def test_disguised_names_are_spelled_out():
    name = "photo\u202egpj.exe"
    assert visible(name) == "photo[U+202E]gpj.exe"
    m = _Model(["name"])
    m.set_rows([{"name": name, "path": "C:\\" + name}])
    assert m.data(m.index(0, 0)) == "photo[U+202E]gpj.exe"
    assert "\u202e" not in m.data(m.index(0, 0), Qt.ItemDataRole.ToolTipRole)


@pytest.mark.parametrize("body", [
    '{"exclusions": "C:\\\\Keep"}', '{"exclusions": ["Keep"]}', '{"cleanup_folders": [1]}',
    '{"drives": ["C:"]}', '{"drives": {"C:\\\\": "analyze"}}', "[]"])
def test_mistyped_settings_are_refused_not_ignored(tmp_path, body):
    (tmp_path / "settings.json").write_text(body)
    with pytest.raises(PolicyError):
        load_policy(tmp_path / "settings.json")


def test_settings_saved_by_notepad_are_read(tmp_path):
    (tmp_path / "settings.json").write_text('{"exclusions": ["C:\\\\Keep"]}', encoding="utf-8-sig")
    assert load_policy(tmp_path / "settings.json").is_excluded(r"C:\Keep\a.txt")


def test_commands_wait_for_the_window_to_close(tmp_path):
    held = hold(tmp_path)
    run = [sys.executable, "-m", "storage_auditor", "report"]
    env = {**os.environ, "STORAGE_AUDITOR_DATA": str(tmp_path)}
    out = subprocess.run(run, env=env, capture_output=True, text=True)
    assert out.returncode == 2 and "already open" in out.stdout
    held.unlock()
    assert "already open" not in subprocess.run(run, env=env, capture_output=True,
                                                text=True).stdout


def test_lock_left_by_a_crash_is_taken_over(tmp_path):
    subprocess.run([sys.executable, "-c", "import sys, os; from pathlib import Path;"
                    "from storage_auditor.lock import hold; x = hold(Path(sys.argv[1])); os._exit(1)",
                    str(tmp_path)])
    assert (tmp_path / "app.lock").exists() and hold(tmp_path) is not None


def test_moving_code_between_files_changes_the_safety_hash(tmp_path, monkeypatch):
    for d, text in (("a", "1"), ("b", "2")):
        (tmp_path / "s" / "app" / d).mkdir(parents=True)
        (tmp_path / "s" / "app" / d / "same.py").write_text(text)
    monkeypatch.setattr(gate, "_SRC", tmp_path / "s" / "app")
    before = gate.source_hash()
    (tmp_path / "s" / "app" / "a").rename(tmp_path / "s" / "app" / "aa")
    assert gate.source_hash() != before


def test_unexpected_errors_are_written_down_and_shown_once(tmp_path, qtbot, monkeypatch):
    shown = []
    monkeypatch.setattr(app.QMessageBox, "exec", lambda box: shown.append(box.text()))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    app._report_errors(tmp_path)
    for n in (1, 2):
        sys.excepthook(ValueError, ValueError(f"odd {n}"), None)
    log = (tmp_path / "errors.log").read_text()
    assert "odd 1" in log and "odd 2" in log and len(shown) == 1


def test_bin_is_asked_rarely_when_empty_and_always_when_nearly_full(monkeypatch):
    asked = []
    monkeypatch.setattr(recycle_bin, "contents", lambda d: (asked.append(d) or 100, 1))
    monkeypatch.setattr(recycle_bin.time, "monotonic", lambda: 50.0)
    space = recycle_bin.Space()
    assert [space.used("C:", 10, 1000) for _ in range(5)] == [100, 110, 120, 130, 140]
    assert len(asked) == 1
    for _ in range(5):
        assert space.used("C:", 790, 1000) == 100  # near the limit: Windows' own answer each time
    assert len(asked) == 6
    monkeypatch.setattr(recycle_bin.time, "monotonic", lambda: 52.0)
    space.used("C:", 1, 10**9)
    assert len(asked) == 7  # and again after a while, in case other programs recycled something


def test_files_moved_so_far_count_towards_the_limit(monkeypatch):
    monkeypatch.setattr(recycle_bin, "settings", lambda d: {"limit": 1000, "disabled": False})
    full = [0]
    monkeypatch.setattr(recycle_bin, "contents", lambda d: (full[0], 1))
    space = recycle_bin.Space()
    for _ in range(3):
        assert recycle_bin.problem("C:\\a", 300, space) is None
        full[0] += 300
    assert "push older" in recycle_bin.problem("C:\\a", 300, space)


# the app's own disk use ----------------------------------------------------------
def rows(box, scan_id):  # noqa: F811
    return box.store.db.execute("SELECT COUNT(*) FROM files WHERE scan_id=?",
                                (scan_id,)).fetchone()[0]


def test_replaced_scan_lists_are_dropped_but_not_the_history(box):  # noqa: F811
    first = box.scan_id
    assert box.approvals.approve([box.id("old.zip")]).approved
    box.scan()
    assert rows(box, first) == 0 and rows(box, box.scan_id) > 0
    assert box.store.scan(first)["status"] == "completed"
    assert box.queue() == {"old.zip"} and box.approvals.recheck() == []
    events = json.dumps([r["detail"] for r in box.store.db.execute("SELECT detail FROM audit_log")])
    assert "old.zip" in events


def test_lists_that_duplicates_still_need_are_kept(box):  # noqa: F811
    for n in ("c1.zip", "c2.zip"):
        make(box.downloads / n, 50, 300_000)
    box.scan()
    compared = box.scan_id
    find_duplicates(box.store, [compared], min_size=1000, intensity="high")
    box.scan()
    assert rows(box, compared) > 0
    find_duplicates(box.store, [box.scan_id], min_size=1000, intensity="high")
    box.scan()
    assert rows(box, compared) == 0
