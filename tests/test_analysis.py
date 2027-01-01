import os
import time

import pytest
from conftest import make

from storage_auditor.analysis import analyze
from storage_auditor.classifier import Places
from storage_auditor.policy import PolicyError, check_phase_order
from storage_auditor.scanner import create_scan, run_scan


def test_verdicts_are_saved_for_every_file(store, analyzed):
    rules = {f["name"]: f["rule"] for f in store.largest_files(analyzed)}
    assert rules == {"a.tmp": "temp-old", "old.tmp": "temp-recent", "new.tmp": "temp-recent",
                     "old.zip": "archive-old", "linked.zip": "archive-old",
                     "app.exe": "downloaded-program", "lib.dll": "program-component"}


def test_hard_linked_candidates_promise_no_space(store, analyzed):
    got = {c["name"]: c["recoverable"] for c in store.candidates(analyzed)}
    assert set(got) == {"a.tmp", "old.zip", "linked.zip"}
    assert got["old.zip"] == got["linked.zip"] == 0
    assert got["a.tmp"] > 0


def test_phases_must_run_in_order(store, policy, tree):
    check_phase_order(store, 1)
    with pytest.raises(PolicyError, match="Phase 1"):
        check_phase_order(store, 2)
    scan_id = create_scan(store, policy, 1, [str(tree)])
    with pytest.raises(PolicyError):
        check_phase_order(store, 2)
    run_scan(store, policy, scan_id, intensity="high")
    check_phase_order(store, 2)
    with pytest.raises(PolicyError, match="Phase 2"):
        check_phase_order(store, 3)


def test_temp_folder_that_could_not_be_fully_read_is_left_alone(store, policy, tmp_path):
    temp = tmp_path / "Temp"
    make(temp / "job" / "old.tmp", 50)
    (temp / "job" / "hidden").mkdir()
    places = Places("W:\\", (), "W:\\", "W:\\", "W:\\", "W:\\", (str(temp),), (), ())
    scan_id = create_scan(store, policy, 1, [str(temp)])
    run_scan(store, policy, scan_id, intensity="high")
    later = time.time_ns() + 100 * 86400 * 10**9

    def rule():
        analyze(store, policy, scan_id, places=places, now_ns=later)
        return store.largest_files(scan_id)[0]["rule"]

    assert rule() == "temp-old"
    hidden = next(d for d in store.largest_directories(scan_id) if d["path"].endswith("hidden"))
    store.set_directory_state(hidden["id"], "error")
    assert rule() == "temp-recent"


def test_leftover_hints_skip_tool_and_installer_folders(store, policy, tmp_path):
    from storage_auditor.analysis import possible_leftovers
    local = tmp_path / "Local"
    for name in ("npm", "Package Cache", "GoneApp", "KeptApp"):
        make(local / name / "data.bin", 400)
    make(tmp_path / "PF" / "Kept App" / "app.exe", 400)
    places = Places("W:\\", (str(tmp_path / "PF"),), "W:\\", "W:\\", str(local), "W:\\", (), (), ())
    scan_id = create_scan(store, policy, 1, [str(tmp_path)])
    run_scan(store, policy, scan_id, intensity="high")
    found = possible_leftovers(store, scan_id, places, days=-1)
    assert [os.path.basename(d["path"]) for d in found] == ["GoneApp"]
