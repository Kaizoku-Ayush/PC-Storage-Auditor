import os
import time

import pytest

from storage_auditor.analysis import analyze
from storage_auditor.classifier import Places
from storage_auditor.cleanup import gate, recycle
from storage_auditor.policy import Policy, is_within
from storage_auditor.scanner import create_scan, run_scan
from storage_auditor.store import Store


@pytest.fixture
def tree(tmp_path):
    """A sample tree that only ever lives in pytest's temporary folder."""
    root = tmp_path / "root"
    (root / "a" / "deep").mkdir(parents=True)
    (root / "b").mkdir()
    (root / "one.txt").write_bytes(b"x" * 10)
    (root / "a" / "two.ZIP").write_bytes(b"x" * 200)
    (root / "a" / "deep" / "three.log").write_bytes(b"x" * 3000)
    (root / "b" / "four").write_bytes(b"x" * 40_000)
    return root


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db" / "audit.db")
    yield s
    s.close()


@pytest.fixture
def policy():
    return Policy()


def make(path, age_days, size=5000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))


@pytest.fixture
def analyzed(store, policy, tmp_path):
    """A miniature profile. 'Now' is moved forward because created dates are always today."""
    u = tmp_path / "me"
    local = u / "AppData" / "Local"
    places = Places(windows=str(tmp_path / "Windows"), programs=(str(tmp_path / "PF"),),
                    programdata=str(tmp_path / "PD"), profile=str(u), local=str(local),
                    roaming=str(u / "AppData" / "Roaming"), temps=(str(local / "Temp"),),
                    user_folders=(str(u / "Downloads"),), onedrive=())
    future = time.time_ns() + 100 * 86400 * 10**9
    make(local / "Temp" / "idle" / "sub" / "a.tmp", 50)
    make(local / "Temp" / "busy" / "deep" / "old.tmp", 50)
    make(local / "Temp" / "busy" / "new.tmp", -99)  # one day before the pretend 'now'
    make(u / "Downloads" / "old.zip", 50)
    make(u / "Downloads" / "tool" / "app.exe", 50)
    make(u / "Downloads" / "tool" / "lib.dll", 50)
    os.link(u / "Downloads" / "old.zip", u / "Downloads" / "linked.zip")
    scan_id = create_scan(store, policy, 1, [str(u)])
    run_scan(store, policy, scan_id, intensity="high")
    analyze(store, policy, scan_id, places=places, now_ns=future)
    return scan_id


@pytest.fixture(autouse=True)
def only_recycle_test_files(monkeypatch, tmp_path):
    """No test can recycle anything outside its own folder, and the bin is left as it was."""
    ask, moved = recycle._ask_windows, []

    def guarded(path):
        assert is_within(path, str(tmp_path)), f"A test tried to recycle {path}"
        where = ask(path)
        if where:
            moved.append((where, path))
        return where

    monkeypatch.setattr(recycle, "_ask_windows", guarded)
    yield
    monkeypatch.undo()
    with recycle.apartment():
        for where, path in moved:
            if os.path.exists(where) and not os.path.exists(path):
                recycle.restore(where, path)
            # Windows keeps a small record after a restore; remove this test's own.
            folder, name = os.path.split(where)
            record = os.path.join(folder, "$I" + name.removeprefix("$R"))
            if name.startswith("$R") and not os.path.lexists(where) and os.path.exists(record):
                os.unlink(record)


def pytest_addoption(parser):
    parser.addoption("--record-safety", action="store_true",
                     help="if every test passes, allow cleanup for exactly this version of the code")


def pytest_configure(config):
    if config.getoption("--record-safety"):
        o = config.option
        if o.keyword or o.markexpr != "not slow" or o.deselect or o.ignore or o.lf or \
                [os.path.basename(a) for a in config.args] != ["tests"]:
            raise pytest.UsageError("--record-safety needs the whole suite")
        config.stash[_BEFORE] = gate.source_hash()


_BEFORE = pytest.StashKey()


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    if not config.getoption("--record-safety"):
        return
    stats = config.pluginmanager.get_plugin("terminalreporter").stats
    passed = len(stats.get("passed", ()))
    problems = [k for k in ("failed", "error", "skipped", "xfailed", "xpassed") if stats.get(k)]
    if exitstatus == 0 and passed and not problems \
            and config.stash[_BEFORE] == gate.source_hash():
        gate.write_record(config.rootpath / "data", passed)
