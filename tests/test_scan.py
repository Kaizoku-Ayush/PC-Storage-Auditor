import _winapi
import getpass
import os
import subprocess
import sys
import threading

import pytest

from storage_auditor import scanner
from storage_auditor.policy import Policy, PolicyError
from storage_auditor.scanner import create_scan, run_scan


def scan(store, policy, *roots, **kw):
    scan_id = create_scan(store, policy, 1, [str(r) for r in roots])
    return scan_id, run_scan(store, policy, scan_id, intensity="high", **kw)


def names(store, scan_id):
    return sorted(f["name"] for f in store.largest_files(scan_id, limit=1000))


def issue_kinds(store, scan_id):
    return {(i["kind"], os.path.basename(i["path"])) for i in store.issues(scan_id)}


def snapshot(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(base, n)
            st = os.lstat(p)
            out[p] = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_file_attributes, st.st_ino)
    return out


def test_records_every_file_with_metadata(store, policy, tree):
    scan_id, status = scan(store, policy, tree)
    assert status == "completed"
    assert names(store, scan_id) == ["four", "one.txt", "three.log", "two.ZIP"]
    s = store.summary(scan_id)
    assert (s["files"], s["size"]) == (4, 43_210)
    biggest = store.largest_files(scan_id, limit=1)[0]
    assert biggest["path"] == str(tree / "b" / "four")
    assert biggest["mtime_ns"] == (tree / "b" / "four").stat().st_mtime_ns


def test_folder_totals_include_subfolders(store, policy, tree):
    scan_id, _ = scan(store, policy, tree)
    sizes = {d["path"]: (d["total_size"], d["total_files"]) for d in store.largest_directories(scan_id)}
    assert sizes[str(tree)] == (43_210, 4)
    assert sizes[str(tree / "a")] == (3_200, 2)


def test_scan_changes_nothing(store, policy, tree):
    before = snapshot(tree)
    scan(store, policy, tree)
    assert snapshot(tree) == before


def test_junction_outside_root_is_not_followed(store, policy, tree, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x")
    _winapi.CreateJunction(str(outside), str(tree / "link"))
    scan_id, status = scan(store, policy, tree)
    assert status == "completed"
    assert "secret.txt" not in names(store, scan_id)
    assert ("link_not_followed", "link") in issue_kinds(store, scan_id)


def test_junction_loop_terminates(store, policy, tree):
    _winapi.CreateJunction(str(tree), str(tree / "a" / "loop"))
    scan_id, status = scan(store, policy, tree)
    assert status == "completed"
    assert store.summary(scan_id)["files"] == 4


def test_folder_swapped_for_junction_mid_scan_is_not_entered(store, policy, tree, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x")
    swapped = []

    def swap(_progress):
        if not swapped:
            os.rename(tree / "b", tmp_path / "b_moved")
            _winapi.CreateJunction(str(outside), str(tree / "b"))
            swapped.append(1)

    scan_id, status = scan(store, policy, tree, progress=swap, progress_every=1)
    assert swapped and status == "completed"
    assert "secret.txt" not in names(store, scan_id)
    assert ("link_not_followed", "b") in issue_kinds(store, scan_id)


def test_symlinked_file_is_recorded_as_link_not_target(store, policy, tree, tmp_path):
    target = tmp_path / "big.bin"
    target.write_bytes(b"x" * 99_999)
    try:
        os.symlink(target, tree / "sym.bin")
    except OSError:
        pytest.skip("creating symlinks needs Developer Mode on this PC")
    scan_id, _ = scan(store, policy, tree)
    assert store.summary(scan_id)["size"] == 43_210


def test_root_reached_through_junction_is_refused(store, policy, tree, tmp_path):
    _winapi.CreateJunction(str(tree), str(tmp_path / "alias"))
    with pytest.raises(PolicyError, match="link"):
        create_scan(store, policy, 1, [str(tmp_path / "alias" / "a")])


def test_access_denied_is_reported_and_scan_continues(store, policy, tree):
    locked = str(tree / "a" / "deep")
    user = f"{os.environ['USERDOMAIN']}\\{getpass.getuser()}"
    subprocess.run(["icacls", locked, "/deny", f"{user}:(RD)"], check=True, capture_output=True)
    try:
        scan_id, status = scan(store, policy, tree)
    finally:
        subprocess.run(["icacls", locked, "/remove:d", user], check=True, capture_output=True)
    assert status == "completed"
    assert ("access_denied", "deep") in issue_kinds(store, scan_id)
    assert names(store, scan_id) == ["four", "one.txt", "two.ZIP"]


def test_cancel_then_resume_matches_uninterrupted_scan(store, policy, tree):
    for i in range(30):
        d = tree / f"d{i}"
        d.mkdir()
        (d / f"f{i}").write_bytes(b"y" * i)
    full, _ = scan(store, policy, tree)

    cancel = threading.Event()
    seen = []

    def stop_early(p):
        seen.append(p)
        if len(seen) == 5:
            cancel.set()

    part, status = scan(store, policy, tree, cancel=cancel, progress=stop_early, progress_every=1)
    assert status == "cancelled"
    assert 0 < store.summary(part)["files"] < store.summary(full)["files"]
    assert run_scan(store, policy, part, intensity="high") == "completed"
    assert names(store, part) == names(store, full)
    assert store.summary(part)["size"] == store.summary(full)["size"]


def test_crash_mid_scan_resumes_without_double_counting(store, policy, tree):
    def crash(p):
        if p.directories == 2:
            raise RuntimeError("simulated crash")

    scan_id = create_scan(store, policy, 1, [str(tree)])
    with pytest.raises(RuntimeError):
        run_scan(store, policy, scan_id, intensity="high", progress=crash, progress_every=1)
    assert run_scan(store, policy, scan_id, intensity="high") == "completed"
    assert names(store, scan_id) == ["four", "one.txt", "three.log", "two.ZIP"]


def test_drive_disappearing_leaves_scan_resumable(store, policy, tree, monkeypatch):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    with monkeypatch.context() as m:
        m.setattr(scanner.winfs, "volume_available", lambda path: False)
        assert run_scan(store, policy, scan_id, intensity="high") == "interrupted"
    assert run_scan(store, policy, scan_id, intensity="high") == "completed"
    assert store.summary(scan_id)["files"] == 4


def test_hard_links_are_counted_once(store, policy, tree):
    os.link(tree / "b" / "four", tree / "a" / "four_again")
    scan_id, _ = scan(store, policy, tree)
    s = store.summary(scan_id)
    assert s["files"] == 5
    assert s["size"] == 43_210


def test_excluded_folder_is_skipped(store, tree):
    policy = Policy(exclusions=(str(tree / "A"),))
    scan_id, _ = scan(store, policy, tree)
    assert names(store, scan_id) == ["four", "one.txt"]
    assert ("excluded", "a") in issue_kinds(store, scan_id)


def test_long_paths(store, policy, tree):
    deep = "\\\\?\\" + str(tree)
    for _ in range(8):
        deep += "\\" + "n" * 50
        os.mkdir(deep)
    with open(deep + "\\end.txt", "w") as f:
        f.write("x")
    scan_id, _ = scan(store, policy, tree)
    assert "end.txt" in names(store, scan_id)


def test_nested_roots_are_not_scanned_twice(store, policy, tree):
    scan_id, _ = scan(store, policy, tree, tree / "a")
    assert store.summary(scan_id)["files"] == 4


def test_crash_inside_a_folder_does_not_keep_half_of_it(store, policy, tree, monkeypatch):
    scan_id = create_scan(store, policy, 1, [str(tree)])

    def crash(*args):
        raise RuntimeError("simulated crash after the folder's files were written")

    with monkeypatch.context() as m:
        m.setattr(store, "add_directories", crash)
        with pytest.raises(RuntimeError):
            run_scan(store, policy, scan_id, intensity="high")
    assert run_scan(store, policy, scan_id, intensity="high") == "completed"
    assert names(store, scan_id) == ["four", "one.txt", "three.log", "two.ZIP"]


def test_killed_process_can_be_resumed(store, policy, tree):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    code = (
        "import os, sys\n"
        "from storage_auditor.policy import Policy\n"
        "from storage_auditor.scanner import run_scan\n"
        "from storage_auditor.store import Store\n"
        "die = lambda p: os._exit(9) if p.directories == 3 else None\n"
        "run_scan(Store(sys.argv[1]), Policy(), int(sys.argv[2]), intensity='high',"
        " progress=die, progress_every=1)\n"
    )
    done = subprocess.run([sys.executable, "-c", code, store.path, str(scan_id)])
    assert done.returncode == 9
    assert store.scan(scan_id)["status"] == "running"
    assert run_scan(store, policy, scan_id, intensity="high") == "completed"
    assert names(store, scan_id) == ["four", "one.txt", "three.log", "two.ZIP"]
