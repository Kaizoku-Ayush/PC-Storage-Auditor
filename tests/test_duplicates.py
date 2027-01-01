import hashlib
import os
import threading

import pytest

from storage_auditor import duplicates, winfs
from storage_auditor.duplicates import find_duplicates
from storage_auditor.scanner import create_scan, run_scan

BIG = 300_000


@pytest.fixture
def scanned(store, policy, tmp_path):
    root = tmp_path / "dups"
    root.mkdir()

    def run():
        scan_id = create_scan(store, policy, 1, [str(root)])
        run_scan(store, policy, scan_id, intensity="high")
        return scan_id

    return root, run


def groups(store, scan_id, **kw):
    find_duplicates(store, [scan_id], min_size=1000, intensity="high", **kw)
    return [sorted(os.path.basename(f["path"]) for f in g["files"])
            for g in store.duplicate_groups()]


def test_groups_identical_files_with_true_sha256(store, scanned):
    root, run = scanned
    data = os.urandom(BIG)
    for n in "abc":
        (root / n).write_bytes(data)
    (root / "other").write_bytes(os.urandom(BIG))
    assert groups(store, run()) == [["a", "b", "c"]]
    g = store.duplicate_groups()[0]
    assert g["sha256"] == hashlib.sha256(data).hexdigest()
    assert g["size"] == BIG


def test_difference_in_the_middle_is_detected(store, scanned):
    root, run = scanned
    data = bytearray(os.urandom(BIG))
    (root / "a").write_bytes(data)
    data[BIG // 2] ^= 1
    (root / "b").write_bytes(data)
    assert groups(store, run()) == []


def test_hard_links_are_not_duplicates(store, scanned):
    root, run = scanned
    (root / "a").write_bytes(os.urandom(BIG))
    os.link(root / "a", root / "b")
    assert groups(store, run()) == []


def test_unique_sizes_are_never_opened(store, scanned, monkeypatch):
    root, run = scanned
    (root / "a").write_bytes(b"x" * BIG)
    (root / "b").write_bytes(b"x" * (BIG + 1))
    scan_id = run()
    monkeypatch.setattr(winfs, "open_for_hashing", lambda p: pytest.fail("opened a file"))
    assert groups(store, scan_id) == []


def test_online_only_files_are_never_opened(store, scanned, monkeypatch):
    root, run = scanned
    for n in "ab":
        (root / n).write_bytes(b"x" * BIG)
    scan_id = run()
    real = winfs.lstat

    class Cloud:
        def __init__(self, st):
            self.st = st

        def __getattr__(self, k):
            v = getattr(self.st, k)
            return v | winfs.ATTR_RECALL_ON_DATA if k == "st_file_attributes" else v

    monkeypatch.setattr(winfs, "lstat", lambda p: Cloud(real(p)))
    monkeypatch.setattr(winfs, "open_for_hashing", lambda p: pytest.fail("opened a file"))
    assert groups(store, scan_id) == []


def test_file_changed_since_scan_is_skipped(store, scanned):
    root, run = scanned
    for n in "ab":
        (root / n).write_bytes(b"x" * BIG)
    scan_id = run()
    (root / "b").write_bytes(b"y" * BIG)
    os.utime(root / "b", (1, 1))
    assert groups(store, scan_id) == []
    assert any(i["kind"] == "changed_since_scan" for i in store.issues(scan_id))


def test_locked_file_is_skipped(store, scanned):
    import msvcrt
    root, run = scanned
    for n in "ab":
        (root / n).write_bytes(b"x" * BIG)
    scan_id = run()
    with open(root / "a", "r+b") as f:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, BIG)
        assert groups(store, scan_id) == []
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, BIG)


def test_cancel_then_rerun(store, scanned):
    root, run = scanned
    for n in "ab":
        (root / n).write_bytes(b"x" * BIG)
    scan_id = run()
    stop = threading.Event()
    stop.set()
    assert find_duplicates(store, [scan_id], min_size=1000, intensity="high",
                           cancel=stop) == "cancelled"
    assert groups(store, scan_id) == [["a", "b"]]
