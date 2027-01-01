import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QLabel, QMenu

from storage_auditor.analysis import analyze
from storage_auditor.scanner import create_scan, run_scan
from storage_auditor.ui import runner as runner_module
from storage_auditor.ui.window import MainWindow


@pytest.fixture
def scanned(store, policy, tree):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    run_scan(store, policy, scan_id, intensity="high")
    analyze(store, policy, scan_id)
    return tree


@pytest.fixture
def window(qtbot, store, policy):
    w = MainWindow(store.path, policy)
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    yield w
    w.shut_down()


def names(table):
    return [r["name"] for r in table.rows]


def test_first_run_explains_what_to_do(window, qtbot):
    qtbot.waitUntil(lambda: window.dashboard.ready)
    assert "Phase 1" in window.dashboard.message.text()
    assert window.dashboard.phase_button(1).isEnabled()
    assert not window.dashboard.phase_button(2).isEnabled()
    assert not window.dashboard.phase_button(3).isEnabled()


def test_dashboard_shows_scan_totals(scanned, window, qtbot):
    qtbot.waitUntil(lambda: window.dashboard.ready)
    assert window.dashboard.figure("files") == "4"
    assert window.dashboard.phase_button(2).isEnabled()
    c_drive = window.dashboard.strips[0]  # both drives are drawn, scanned or not
    assert c_drive.total > 0 and "C: drive" in c_drive.bar.accessibleName()


def test_explorer_opens_folders_and_lists_contents(scanned, window, qtbot):
    window.show_page("explorer")
    ex = window.explorer
    qtbot.waitUntil(lambda: ex.tree.topLevelItemCount() == 1)
    qtbot.waitUntil(lambda: set(names(ex.contents)) == {"a", "b", "one.txt"})
    row = names(ex.contents).index("a")
    ex.contents.activate_row(row)
    qtbot.waitUntil(lambda: names(ex.contents) == ["deep", "two.ZIP"])
    ex.go_up()
    qtbot.waitUntil(lambda: "one.txt" in names(ex.contents))


def test_explorer_tree_loads_children_when_expanded(scanned, window, qtbot):
    window.show_page("explorer")
    tree = window.explorer.tree
    qtbot.waitUntil(lambda: tree.topLevelItemCount() == 1)
    tree.topLevelItem(0).setExpanded(True)
    qtbot.waitUntil(lambda: {tree.topLevelItem(0).child(i).text(0)
                             for i in range(tree.topLevelItem(0).childCount())} == {"a", "b"})


def test_large_files_filters_and_details(scanned, window, qtbot):
    window.show_page("large")
    page = window.large_files
    qtbot.waitUntil(lambda: page.table.loaded_once)
    assert names(page.table) == []  # nothing above 100 MB
    page.set_minimum(0)
    qtbot.waitUntil(lambda: len(page.table.rows) == 4)
    page.filters.text.setText("two")
    qtbot.waitUntil(lambda: names(page.table) == ["two.ZIP"])
    page.table.select_row(0)
    text = page.details.plain_text()
    assert str(scanned / "a" / "two.ZIP") in text
    assert "unreliable" in text
    hints = [x for x in page.details.findChildren(QLabel) if x.text().startswith("Select a file")]
    assert not any(x.isVisible() for x in hints)


def test_older_result_never_replaces_a_newer_one(window, qtbot):
    started, release, got = threading.Event(), threading.Event(), []

    def slow(_browser):
        started.set()
        release.wait(5)
        return "old"

    window.loader.submit("x", slow, got.append)
    assert started.wait(5)
    window.loader.submit("x", lambda b: "new", got.append)
    qtbot.waitUntil(lambda: got == ["new"])
    release.set()
    qtbot.wait(150)
    assert got == ["new"]


def test_scan_runs_in_background_and_updates_dashboard(window, qtbot, tree, monkeypatch):
    monkeypatch.setattr(runner_module, "phase_roots", lambda phase, policy: [str(tree)])
    qtbot.waitUntil(lambda: window.dashboard.ready)
    with qtbot.waitSignal(window.runner.finished, timeout=10_000):
        window.dashboard.phase_button(1).click()
        assert window.runner.busy
    qtbot.waitUntil(lambda: window.dashboard.ready and window.dashboard.figure("files") == "4")


def test_cancelled_scan_offers_to_continue(window, qtbot, tree, monkeypatch, store):
    monkeypatch.setattr(runner_module, "phase_roots", lambda phase, policy: [str(tree)])
    qtbot.waitUntil(lambda: window.dashboard.ready)
    with qtbot.waitSignal(window.runner.finished, timeout=10_000):
        window.runner.start(1, "low")
        window.runner.cancel()
    qtbot.waitUntil(lambda: window.dashboard.phase_button(1).text() == "Continue scan")
    with qtbot.waitSignal(window.runner.finished, timeout=10_000):
        window.dashboard.phase_button(1).click()
    assert store.scan(1)["status"] == "completed"


def test_window_offers_no_way_to_delete(scanned, window, qtbot):
    qtbot.waitUntil(lambda: window.dashboard.ready)
    texts = [b.text() for b in window.findChildren(QAbstractButton)]
    texts += [a.text() for m in window.findChildren(QMenu) for a in m.actions()]
    texts = [t for t in texts if t != "Open Recycle Bin"]  # only opens Windows' own window
    for word in ("delete", "recycle", "clean up", "empty", "remove"):
        assert not any(word in t.lower() for t in texts), word
