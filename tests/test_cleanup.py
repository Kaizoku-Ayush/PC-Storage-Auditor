"""Every file here is created by the test, in its own temporary folder, and is taken back out of
the Recycle Bin afterwards. The guard in conftest.py enforces both."""
import _winapi
import json
import os
import shutil
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import make
from test_approvals import LATER, box  # noqa: F401  (fixture)

from storage_auditor import winfs
from storage_auditor.approvals import Approvals
from storage_auditor.browse import Browser, FileQuery
from storage_auditor.cleanup import bin as recycle_bin
from storage_auditor.cleanup import gate, recycle, run
from storage_auditor.cleanup.preflight import Preflight
from storage_auditor.duplicates import find_duplicates
from storage_auditor.policy import Policy


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    gate.write_record(d, 1)
    return d


@pytest.fixture
def clean(box, data):  # noqa: F811
    def go(*names, ids=None, policy=None, **kw):
        for n in names:
            assert box.approvals.approve([box.id(n)], accept={"cloud", "last_copy"}).approved
        ids = [a["id"] for a in box.approvals.queue()] if ids is None else ids
        kw.setdefault("places", box.places)
        kw.setdefault("now_ns", time.time_ns() + LATER)
        number = run.run(box.store, policy or box.policy, data, ids, **kw)
        return SimpleNamespace(**box.store.cleanup(number), items={
            os.path.basename(i["path"]): i for i in box.store.cleanup_items(number)})
    return go


def approve(box, *names):  # noqa: F811
    for n in names:
        assert box.approvals.approve([box.id(n)], accept={"cloud", "last_copy"}).approved


# moving ----------------------------------------------------------------------
def test_moves_only_the_approved_file_to_the_bin(box, clean):  # noqa: F811
    before = (box.downloads / "old.zip").read_bytes()
    out = clean("old.zip")
    item = out.items["old.zip"]
    assert out.status == "completed" and item["state"] == "moved"
    assert not (box.downloads / "old.zip").exists()
    assert "$recycle.bin" in item["bin_path"].lower()
    with open(item["bin_path"], "rb") as f:
        assert f.read() == before
    assert (box.downloads / "other.zip").exists() and (box.downloads / "video.mp4").exists()
    assert box.queue() == set() and "old.zip" not in box.candidates()


def test_emptied_folder_is_kept(box, clean):  # noqa: F811
    make(box.downloads / "alone" / "only.zip", 50)
    box.scan()
    assert clean("only.zip").items["only.zip"]["state"] == "moved"
    assert (box.downloads / "alone").is_dir()


def test_web_page_folder_is_not_taken_along(box, clean):  # noqa: F811
    """Windows normally deletes 'page_files' together with 'page.htm'."""
    make(box.temp / "page.htm", 50)
    make(box.temp / "page_files" / "x.tmp", 50)
    box.scan()
    assert clean("page.htm").items["page.htm"]["state"] == "moved"
    assert (box.temp / "page_files" / "x.tmp").exists()


def test_only_the_confirmed_list_is_moved(box, clean):  # noqa: F811
    approve(box, "old.zip")
    confirmed = [a["id"] for a in box.approvals.queue()]
    approve(box, "other.zip")
    clean(ids=confirmed)
    assert (box.downloads / "other.zip").exists() and box.queue() == {"other.zip"}


def test_recycled_file_can_be_restored(box, clean):  # noqa: F811
    path = box.downloads / "old.zip"
    before = path.read_bytes(), path.stat().st_mtime_ns
    item = clean("old.zip").items["old.zip"]
    with recycle.apartment():
        recycle.restore(item["bin_path"], str(path))
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert not os.path.exists(item["bin_path"])


# checks right before each move -------------------------------------------------
def skipped(out, name, word):
    item = out.items[name]
    assert item["state"] == "skipped" and word in item["reason"], item
    return True


def test_taken_back_approval_is_not_moved(box, clean):  # noqa: F811
    approve(box, "old.zip")
    ids = [a["id"] for a in box.approvals.queue()]
    box.approvals.withdraw(ids)
    assert skipped(clean(ids=ids), "old.zip", "not approved")
    assert (box.downloads / "old.zip").exists()


def test_changed_file_is_skipped_and_the_rest_continue(box, clean):  # noqa: F811
    approve(box, "old.zip", "other.zip")
    (box.downloads / "old.zip").write_bytes(b"new work")
    out = clean()
    assert skipped(out, "old.zip", "changed") and out.items["other.zip"]["state"] == "moved"
    assert (box.downloads / "old.zip").read_bytes() == b"new work"


def test_swapped_file_with_same_size_and_date_is_skipped(box, clean):  # noqa: F811
    approve(box, "old.zip")
    path = box.downloads / "old.zip"
    st = path.stat()
    other = box.downloads / "swap"
    other.write_bytes(b"z" * st.st_size)
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, path)
    assert skipped(clean(), "old.zip", "changed") and path.exists()


def test_folder_swapped_for_a_junction_is_skipped(box, clean, tmp_path):  # noqa: F811
    approve(box, "old.zip")
    shutil.move(str(box.downloads), str(tmp_path / "moved"))
    _winapi.CreateJunction(str(tmp_path / "moved"), str(box.downloads))
    assert skipped(clean(), "old.zip", "link") and (tmp_path / "moved" / "old.zip").exists()


def test_open_file_is_skipped_and_stays_approved(box, clean):  # noqa: F811
    approve(box, "old.zip")
    with open(box.downloads / "old.zip", "rb"):
        assert skipped(clean(), "old.zip", "in use")
    assert (box.downloads / "old.zip").exists() and box.queue() == {"old.zip"}


def test_read_only_file_is_skipped(box, clean):  # noqa: F811
    approve(box, "old.zip")
    os.chmod(box.downloads / "old.zip", 0o444)
    try:
        assert skipped(clean(), "old.zip", "read-only")
    finally:
        os.chmod(box.downloads / "old.zip", 0o666)


def test_temporary_folder_in_use_again_is_skipped(box, clean):  # noqa: F811
    make(box.temp / "job" / "deep" / "part.tmp", 50)
    box.scan()
    approve(box, "part.tmp")
    make(box.temp / "job" / "fresh.tmp", -99.5)  # half a day before the pretend 'now'
    assert skipped(clean(), "part.tmp", "7 days")


def test_drive_changed_to_inventory_only_is_skipped(box, clean):  # noqa: F811
    approve(box, "old.zip")
    assert skipped(clean(policy=Policy(drives={"C:": "inventory"})), "old.zip", "inventory")


def test_file_now_protected_by_its_place_is_skipped(box, clean):  # noqa: F811
    """The rules are applied again at the last moment, not remembered from the scan."""
    approve(box, "old.zip")
    places = box.places._replace(programs=(str(box.downloads),))
    assert skipped(clean(places=places), "old.zip", "protected")


def test_onedrive_file_without_its_warning_is_skipped(box, clean):  # noqa: F811
    approve(box, "synced.zip")
    box.store.db.execute("UPDATE decisions SET accepted=''")
    assert skipped(clean(), "synced.zip", "OneDrive")


def test_copy_that_became_the_last_one_is_skipped(box, clean):  # noqa: F811
    content = os.urandom(300_000)
    for n in ("c1.zip", "c2.zip"):
        make(box.downloads / n, 50)
        (box.downloads / n).write_bytes(content)
    box.scan()
    find_duplicates(box.store, [box.scan_id], min_size=1000, intensity="high")
    assert box.approvals.approve([box.id("c1.zip")]).approved
    os.unlink(box.downloads / "c2.zip")
    assert skipped(clean(), "c1.zip", "last one")


def test_outside_the_scanned_folders_is_skipped(box, clean):  # noqa: F811
    approve(box, "old.zip")
    box.store.db.execute("UPDATE directories SET path=path || '-elsewhere' WHERE depth=0")
    assert skipped(clean(), "old.zip", "outside")


def test_path_that_leads_elsewhere_is_skipped_even_if_the_link_check_missed_it(  # noqa: F811
        box, clean, tmp_path, monkeypatch):
    approve(box, "old.zip")
    shutil.move(str(box.downloads), str(tmp_path / "moved"))
    _winapi.CreateJunction(str(tmp_path / "moved"), str(box.downloads))
    monkeypatch.setattr(Approvals, "why_lapsed", lambda *a: None)
    assert skipped(clean(), "old.zip", "somewhere else")
    assert (tmp_path / "moved" / "old.zip").exists()


def test_file_that_became_less_certain_is_skipped(box, clean):  # noqa: F811
    make(box.temp / "stale" / "part.tmp", 50)
    box.scan()
    approve(box, "part.tmp")
    places = box.places._replace(onedrive=(str(box.temp),))
    assert skipped(clean(places=places), "part.tmp", "review again")


def test_unreadable_temporary_folder_counts_as_in_use(tmp_path):
    assert Preflight._newest_in(str(tmp_path / "gone")) > time.time_ns()


def test_file_that_changed_at_the_last_moment_is_refused(box):  # noqa: F811
    path = box.downloads / "old.zip"
    with winfs.Held(str(path)) as held:
        expected = held.facts()
    with pytest.raises(recycle.NotRecycled, match="last moment"):
        recycle.recycle(str(path), {**expected, "size": expected["size"] + 1})
    assert path.exists()


def test_drive_without_a_recycle_bin_trial_is_skipped(box, clean, monkeypatch):  # noqa: F811
    monkeypatch.setattr(gate, "trial_drive", lambda data: "Q:")
    assert skipped(clean("old.zip"), "old.zip", "only been tried")


def test_each_move_is_written_down_before_it_happens(box, clean, monkeypatch):  # noqa: F811
    monkeypatch.setattr(gate, "canary_problem", lambda data: None)
    seen = []

    def look(path, expected):
        seen.append(box.store.cleanup_items(1)[0]["state"])
        raise recycle.NotRecycled("test")

    monkeypatch.setattr(recycle, "recycle", look)
    clean("old.zip")
    assert seen == ["moving"]


# the Recycle Bin itself --------------------------------------------------------
@pytest.mark.parametrize("settings, used, word", [
    ({"limit": 1000, "disabled": False}, 0, "too big"),
    ({"limit": 1_000_000, "disabled": False}, 999_000, "push older"),
    ({"limit": 1_000_000_000, "disabled": True}, 0, "turned off"),
    (None, 0, "settings"),
])
def test_file_the_bin_cannot_hold_is_skipped(box, clean, monkeypatch, settings, used,  # noqa: F811
                                             word):
    monkeypatch.setattr(gate, "canary_problem", lambda data: None)
    monkeypatch.setattr(recycle_bin, "settings", lambda drive: settings)
    monkeypatch.setattr(recycle_bin, "contents", lambda drive: (used, 3))
    assert skipped(clean("old.zip"), "old.zip", word)
    assert (box.downloads / "old.zip").exists()


def test_path_too_long_for_the_bin_is_skipped():
    assert "too long" in recycle_bin.problem("C:\\" + "x" * 300, 10)


def test_real_bin_settings_can_be_read():
    s = recycle_bin.settings("C:")
    assert s["limit"] > 0 and s["disabled"] is False


def test_windows_is_stopped_when_it_says_it_will_not_recycle():
    sink = recycle.Sink()
    assert sink.PreDeleteItem(0x280, None) == 0
    assert sink.PreDeleteItem(0x200, None) < 0


def test_file_gone_but_not_in_the_bin_is_reported_loudly(box, monkeypatch):  # noqa: F811
    path = str(box.downloads / "old.zip")
    monkeypatch.setattr(recycle, "_ask_windows", lambda p: (os.unlink(p), None)[1])
    with pytest.raises(recycle.Uncertain):
        recycle.recycle(path)


def test_file_left_in_place_is_an_ordinary_refusal(box, monkeypatch):  # noqa: F811
    monkeypatch.setattr(recycle, "_ask_windows", lambda p: None)
    with pytest.raises(recycle.NotRecycled):
        recycle.recycle(str(box.downloads / "old.zip"))


# stopping ----------------------------------------------------------------------
@pytest.mark.parametrize("error", [recycle.Uncertain("gone"), RuntimeError("surprise")])
def test_anything_unexpected_stops_the_whole_run(box, clean, monkeypatch, error):  # noqa: F811
    monkeypatch.setattr(gate, "canary_problem", lambda data: None)

    def fail(path, expected=None):
        raise error

    monkeypatch.setattr(recycle, "recycle", fail)
    out = clean("old.zip", "other.zip")
    assert out.status == "stopped"
    assert [i["state"] for i in out.items.values()] == ["uncertain", "not reached"]


def test_cancel_finishes_the_current_file_then_stops(box, clean):  # noqa: F811
    cancel = threading.Event()
    out = clean("old.zip", "other.zip", cancel=cancel, progress=lambda *a: cancel.set())
    assert out.status == "cancelled"
    assert [i["state"] for i in out.items.values()] == ["moved", "not reached"]
    assert box.queue() == {"other.zip"}


def test_crash_during_a_move_is_sorted_out_next_time(box, clean):  # noqa: F811
    """The app died after Windows moved the file but before it was written down."""
    out = clean("old.zip")
    where = out.items["old.zip"]["bin_path"]
    approve(box, "other.zip")
    db = box.store.db
    db.execute("UPDATE cleanups SET status='running', finished=NULL")
    db.execute("UPDATE cleanup_items SET state='moving', bin_path=NULL")
    decision = box.approvals.queue()[0]
    db.execute("INSERT INTO cleanup_items(cleanup_id, decision, path, size, allocated, rule, volume,"
               " file_id, state) SELECT 1, id, path, size, size, 'archive-old', volume, file_id,"
               " 'moving' FROM decisions WHERE id=?", (decision["id"],))
    run.settle(box.store)
    items = {os.path.basename(i["path"]): i for i in box.store.cleanup_items(1)}
    assert items["old.zip"]["state"] == "moved" and items["old.zip"]["bin_path"] == where
    assert items["other.zip"]["state"] == "skipped"
    assert box.store.cleanup(1)["status"] == "interrupted"


# the gate ----------------------------------------------------------------------
def closed(box, clean, word):  # noqa: F811
    approve(box, "old.zip")
    with pytest.raises(gate.Closed) as e:
        clean()
    assert word in str(e.value)
    assert (box.downloads / "old.zip").exists() and box.store.cleanup(1) is None


def test_closed_without_a_passed_safety_check(box, clean, data):  # noqa: F811
    os.unlink(data / gate.RECORD)
    closed(box, clean, "safety tests")


def test_closed_when_the_code_changed_since_the_check(box, clean, data):  # noqa: F811
    record = json.loads((data / gate.RECORD).read_text())
    (data / gate.RECORD).write_text(json.dumps({**record, "source": "0" * 64}))
    closed(box, clean, "changed since")


def test_closed_as_administrator(box, clean, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winfs, "is_elevated", lambda: True)
    closed(box, clean, "administrator")


def test_closed_while_the_latest_scan_is_unfinished(box, clean):  # noqa: F811
    approve(box, "old.zip")
    box.store.create_scan(1, [str(box.downloads)])
    with pytest.raises(gate.Closed, match="scan"):
        clean()


def test_closed_when_the_trial_file_is_not_recycled(box, clean, monkeypatch):  # noqa: F811
    def fail(path):
        raise recycle.NotRecycled("no bin here")
    monkeypatch.setattr(recycle, "recycle", fail)
    closed(box, clean, "no bin here")


def test_trial_file_comes_back_and_leaves_nothing_behind(data):
    before = recycle_bin.contents("C:")
    with recycle.apartment():
        assert gate.canary_problem(data) is None
        assert gate.canary_problem(data) is None
    assert recycle_bin.contents("C:") == before
    assert (data / "recycle-test" / "trial-file.txt").exists()


# the report --------------------------------------------------------------------
def test_report_shows_before_after_and_every_skipped_file(box, clean, data):  # noqa: F811
    approve(box, "old.zip", "other.zip")
    (box.downloads / "other.zip").write_bytes(b"new")
    out = clean()
    text = (data / "reports" / f"cleanup-{out.id}.txt").read_text(encoding="utf-8")
    assert "Moved to the Recycle Bin   1 file" in text and "Skipped                    1 file" in text
    assert "other.zip" in text and "changed" in text and "old.zip" in text
    assert "empty the Recycle Bin" in text
    before, after = json.loads(out.before), json.loads(out.after)
    assert after["C:"]["bin_files"] == before["C:"]["bin_files"] + 1
    events = [r[0] for r in box.store.db.execute("SELECT event FROM audit_log")]
    assert {"cleanup_started", "file_recycled", "file_skipped", "cleanup_completed"} <= set(events)


def test_file_restored_by_you_is_suggested_again_only_after_a_new_scan(box, clean):  # noqa: F811
    item = clean("old.zip").items["old.zip"]
    with recycle.apartment():
        recycle.restore(item["bin_path"], str(box.downloads / "old.zip"))
    assert "old.zip" not in box.candidates()
    box.scan()
    assert "old.zip" in box.candidates()
    b = Browser(box.store.path)
    assert b.files(FileQuery((box.scan_id,)), 1, 0).total > 0
    b.close()
