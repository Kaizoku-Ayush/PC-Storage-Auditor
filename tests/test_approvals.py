import _winapi
import ctypes
import os
import shutil
import time

import pytest
from conftest import make

from storage_auditor.analysis import analyze
from storage_auditor.approvals import Approvals
from storage_auditor.browse import Browser, FileQuery
from storage_auditor.classifier import Places
from storage_auditor.duplicates import find_duplicates
from storage_auditor.policy import Policy
from storage_auditor.scanner import create_scan, run_scan

LATER = 100 * 86400 * 10**9


class Box:
    """A small scanned profile with a OneDrive folder, and helpers to act on it."""

    def __init__(self, store, policy, root):
        self.store, self.policy, self.root = store, policy, root
        u = root / "me"
        self.downloads, self.cloud = u / "Downloads", u / "OneDrive"
        self.temp = u / "AppData" / "Local" / "Temp"
        self.places = Places(
            str(root / "W"), (str(root / "PF"),), str(root / "PD"), str(u),
            str(u / "AppData" / "Local"), str(u / "AppData" / "Roaming"), (str(self.temp),),
            (str(self.downloads), str(self.cloud)), (str(self.cloud),))
        self.approvals = Approvals(store, policy)

    def scan(self):
        self.scan_id = create_scan(self.store, self.policy, 1, [str(self.root / "me")])
        run_scan(self.store, self.policy, self.scan_id, intensity="high")
        analyze(self.store, self.policy, self.scan_id, places=self.places,
                now_ns=time.time_ns() + LATER)

    def id(self, name):
        return self.store.db.execute("SELECT id FROM files WHERE scan_id=? AND name=?",
                                     (self.scan_id, name)).fetchone()[0]

    def candidates(self, **kw):
        b = Browser(self.store.path)
        try:
            return {r["name"] for r in
                    b.files(FileQuery((self.scan_id,), candidates=True, **kw), 100, 0).rows}
        finally:
            b.close()

    def queue(self):
        return {os.path.basename(a["path"]) for a in self.approvals.queue()}


@pytest.fixture
def box(store, policy, tmp_path):
    b = Box(store, policy, tmp_path / "pc")
    make(b.downloads / "old.zip", 50)
    make(b.downloads / "other.zip", 50, 6000)
    make(b.downloads / "video.mp4", 50, 7000)
    make(b.downloads / "mystery.xyz", 50, 7100)
    make(b.downloads / "settings.ini", 50, 7200)
    make(b.cloud / "synced.zip", 50, 7300)
    make(b.temp / "a.tmp", 50, 7400)
    b.scan()
    return b


def snapshot(root):
    return {p: (p.lstat().st_size, p.lstat().st_mtime_ns) for p in root.rglob("*")}


def reason(outcome):
    assert not outcome.approved
    return outcome.skipped[0][1]


def test_approving_only_records_a_decision(box):
    before = snapshot(box.root)
    out = box.approvals.approve([box.id("old.zip")])
    assert [os.path.basename(p) for p in out.approved] == ["old.zip"]
    assert box.queue() == {"old.zip"}
    assert "old.zip" not in box.candidates()
    assert snapshot(box.root) == before


def test_nothing_is_ever_approved_by_scanning(box):
    assert box.queue() == set()


@pytest.mark.parametrize("name", ["mystery.xyz", "settings.ini"])
def test_protected_and_unknown_files_cannot_be_approved(box, name):
    assert "can't be approved" in reason(box.approvals.approve([box.id(name)]))


def test_batch_never_includes_protected_unknown_or_onedrive(box):
    everything = [r[0] for r in box.store.db.execute("SELECT id FROM files")]
    out = box.approvals.approve(everything)
    assert box.queue() == {"old.zip", "other.zip", "video.mp4", "a.tmp"}
    assert {os.path.basename(p) for p, _ in out.skipped} == {"mystery.xyz", "settings.ini",
                                                             "synced.zip"}


def test_onedrive_file_needs_its_own_warning_accepted(box):
    i = box.id("synced.zip")
    out = box.approvals.approve([i])
    assert out.needs == {"cloud"} and not out.approved
    assert "one at a time" in reason(box.approvals.approve([i], batch=True, accept={"cloud"}))
    assert box.approvals.approve([i], accept={"cloud"}).approved


def test_changed_missing_or_replaced_file_is_refused(box):
    i = box.id("old.zip")
    path = box.downloads / "old.zip"
    path.write_bytes(b"y" * 5000)
    assert "changed" in reason(box.approvals.approve([i]))
    os.unlink(path)
    assert "no longer" in reason(box.approvals.approve([i]))


def test_same_size_and_date_but_different_file_is_refused(box):
    path = box.downloads / "old.zip"
    st = path.stat()
    other = box.downloads / "swap"
    other.write_bytes(b"z" * st.st_size)
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, path)
    assert "changed" in reason(box.approvals.approve([box.id("old.zip")]))


def test_parent_replaced_by_junction_is_refused(box, tmp_path):
    i = box.id("old.zip")
    moved = tmp_path / "moved"
    shutil.move(str(box.downloads), str(moved))
    _winapi.CreateJunction(str(moved), str(box.downloads))
    assert "link" in reason(box.approvals.approve([i]))


def test_inventory_drive_is_refused_even_if_marked_reviewable(box):
    strict = Approvals(box.store, Policy(drives={"C:": "inventory"}))
    assert "inventory" in reason(strict.approve([box.id("old.zip")]))


def test_take_back_returns_file_to_candidates(box):
    box.approvals.approve([box.id("old.zip")])
    box.approvals.withdraw([a["id"] for a in box.approvals.queue()])
    assert box.queue() == set() and "old.zip" in box.candidates()


def test_reject_hides_file_through_later_scans_until_undone(box):
    box.approvals.reject([box.id("old.zip")])
    assert "old.zip" not in box.candidates()
    box.scan()
    assert "old.zip" not in box.candidates()
    assert "rejected" in reason(box.approvals.approve([box.id("old.zip")]))
    box.approvals.undo_rejection(box.approvals.rejections()[0]["id"])
    assert "old.zip" in box.candidates()


def test_excluded_folder_hides_files_through_later_scans_and_drops_approvals(box):
    box.approvals.approve([box.id("old.zip")])
    box.approvals.exclude(str(box.downloads))
    assert box.queue() == set()
    assert box.candidates() == {"synced.zip", "a.tmp"}
    box.scan()
    assert box.candidates() == {"synced.zip", "a.tmp"}
    assert "excluded" in reason(box.approvals.approve([box.id("old.zip")]))
    box.approvals.undo_exclusion(box.approvals.exclusions()[0]["id"])
    assert "old.zip" in box.candidates()


def test_approval_survives_rescan_only_if_file_is_unchanged(box):
    box.approvals.approve([box.id("old.zip"), box.id("other.zip")])
    make(box.downloads / "other.zip", 40, 6001)
    box.scan()
    assert box.queue() == {"old.zip"}
    assert "old.zip" not in box.candidates() and "other.zip" in box.candidates()


def test_recheck_drops_files_that_changed(box):
    box.approvals.approve([box.id("old.zip"), box.id("other.zip")])
    make(box.downloads / "other.zip", 1, 9)
    lapsed = box.approvals.recheck()
    assert [(os.path.basename(p), "changed" in why) for p, why in lapsed] == [("other.zip", True)]
    assert box.queue() == {"old.zip"}


def test_unsuggested_files_appear_only_when_asked_for(box):
    assert "video.mp4" not in box.candidates()
    assert "video.mp4" in box.candidates(everything=True)
    assert not box.candidates(everything=True) & {"mystery.xyz", "settings.ini"}


def test_last_remaining_copy_needs_its_own_warning(box):
    data = os.urandom(300_000)
    for n in ("c1.zip", "c2.zip", "c3.zip"):
        make(box.downloads / n, 50)
        (box.downloads / n).write_bytes(data)
    box.scan()
    find_duplicates(box.store, [box.scan_id], min_size=1000, intensity="high")
    ids = [box.id(n) for n in ("c1.zip", "c2.zip", "c3.zip")]
    out = box.approvals.approve(ids)
    assert len(out.approved) == 2 and "last copy" in reason_of(out)
    left = ids[2]
    assert box.approvals.approve([left]).needs == {"last_copy"}
    assert box.approvals.approve([left], accept={"last_copy"}).approved


def reason_of(out):
    return out.skipped[0][1]


def test_copy_that_vanished_does_not_count_as_remaining(box):
    data = os.urandom(300_000)
    for n in ("c1.zip", "c2.zip"):
        make(box.downloads / n, 50)
        (box.downloads / n).write_bytes(data)
    box.scan()
    find_duplicates(box.store, [box.scan_id], min_size=1000, intensity="high")
    os.unlink(box.downloads / "c2.zip")
    assert box.approvals.approve([box.id("c1.zip")]).needs == {"last_copy"}


def test_file_from_an_older_scan_is_refused(box):
    old = box.id("old.zip")
    box.store.drop_old_scans = lambda: None  # as when duplicate groups still need the old list
    box.scan()
    assert "older scan" in reason(box.approvals.approve([old]))


def test_every_decision_is_logged(box):
    box.approvals.approve([box.id("old.zip")])
    box.approvals.withdraw([a["id"] for a in box.approvals.queue()])
    box.approvals.reject([box.id("old.zip")])
    box.approvals.exclude(str(box.downloads))
    events = [r[0] for r in box.store.db.execute("SELECT event FROM audit_log ORDER BY id")]
    for e in ("file_approved", "approval_taken_back", "file_rejected", "path_excluded"):
        assert e in events


def test_file_replaced_by_a_link_is_refused(box, tmp_path):
    path = box.downloads / "old.zip"
    os.unlink(path)
    _winapi.CreateJunction(str(tmp_path), str(path))
    assert "now a link" in reason(box.approvals.approve([box.id("old.zip")]))


def test_online_only_files_are_refused(box):
    # Marked online only by the scan, even if the classifier had let it through.
    box.store.db.execute("UPDATE files SET cloud_only=1 WHERE name='old.zip'")
    assert "Online only" in reason(box.approvals.approve([box.id("old.zip")]))
    # Became online only after the scan.
    ctypes.windll.kernel32.SetFileAttributesW(str(box.downloads / "other.zip"), 0x1000)
    assert "now online only" in reason(box.approvals.approve([box.id("other.zip")]))


@pytest.mark.parametrize("accepted", [False, True])
def test_approval_lapses_when_the_other_copies_disappear(box, accepted):
    data = os.urandom(300_000)
    for n in ("c1.zip", "c2.zip"):
        make(box.downloads / n, 50)
        (box.downloads / n).write_bytes(data)
    box.scan()
    find_duplicates(box.store, [box.scan_id], min_size=1000, intensity="high")
    box.approvals.approve([box.id("c1.zip")])
    if accepted:  # you knowingly approved every copy
        box.approvals.approve([box.id("c2.zip")], accept={"last_copy"})
    assert box.approvals.recheck() == []
    os.unlink(box.downloads / "c2.zip")
    lapsed = {os.path.basename(p): why for p, why in box.approvals.recheck()}
    assert ("c1.zip" in lapsed) != accepted
