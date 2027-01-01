import json
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QLabel
from test_approvals import LATER, Box, snapshot
from conftest import make

from storage_auditor import winfs
from storage_auditor.cleanup import gate
from storage_auditor.cleanup import run as run_module
from storage_auditor.ui import review as review_module
from storage_auditor.ui.window import MainWindow


@pytest.fixture
def box(store, policy, tmp_path):
    b = Box(store, policy, tmp_path / "pc")
    make(b.downloads / "old.zip", 50)
    make(b.downloads / "other.zip", 50, 6000)
    make(b.downloads / "mystery.xyz", 50, 7100)
    make(b.cloud / "synced.zip", 50, 7300)
    make(b.temp / "a.tmp", 50, 7400)
    b.scan()
    return b


@pytest.fixture
def review(box, qtbot, store, policy):
    w = MainWindow(store.path, policy)
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(w)
    w.show()
    w.show_page("review")
    qtbot.waitUntil(lambda: len(w.review.candidates.rows) == 4)
    yield w.review
    w.shut_down()


def pick(review, *names):
    rows = [r["name"] for r in review.candidates.rows]
    review.candidates.select_rows([rows.index(n) for n in names])


def drop(review, source=None):
    """Deliver the drop a real drag from the candidates table would make."""
    mime = review.candidates.model.mimeData(review.candidates.view.selectionModel().selectedRows())
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    review.queue_panel.accept_files(event, source or review.candidates.view)
    return event


def queued(review):
    return sorted(r["name"] for r in review.queue.rows)


def test_dropping_a_file_queues_it_and_touches_nothing(box, review, qtbot):
    before = snapshot(box.root)
    pick(review, "old.zip")
    drop(review)
    qtbot.waitUntil(lambda: queued(review) == ["old.zip"])
    qtbot.waitUntil(lambda: len(review.candidates.rows) == 3)
    assert snapshot(box.root) == before
    assert "1 file" in review.queue_panel.summary.text()


def test_drag_carries_no_paths_other_programs_could_act_on(review):
    pick(review, "old.zip")
    mime = review.candidates.model.mimeData(review.candidates.view.selectionModel().selectedRows())
    assert not mime.hasUrls() and not mime.hasText()
    assert review.candidates.model.supportedDragActions() == Qt.DropAction.CopyAction


def test_files_dragged_from_elsewhere_are_ignored(review, qtbot):
    mime = QMimeData()
    mime.setData(review_module.MIME, json.dumps([1, 2, 3]).encode())
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    review.queue_panel.accept_files(event, None)
    qtbot.wait(100)
    assert queued(review) == []


def test_dropping_several_lists_them_before_approving(review, qtbot, monkeypatch):
    shown = []

    def answer(dialog):
        shown.append((dialog.count, dialog.skipped_count))
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(review_module.BatchDialog, "exec", answer)
    pick(review, "old.zip", "other.zip", "synced.zip")
    drop(review)
    qtbot.waitUntil(lambda: queued(review) == ["old.zip", "other.zip"])
    assert shown == [(2, 1)]


def test_declining_the_batch_approves_nothing(review, qtbot, monkeypatch):
    asked = []
    monkeypatch.setattr(review_module.BatchDialog, "exec",
                        lambda d: asked.append(1) or d.DialogCode.Rejected)
    pick(review, "old.zip", "other.zip")
    drop(review)
    qtbot.waitUntil(lambda: bool(asked))
    qtbot.wait(100)
    assert queued(review) == []


def test_onedrive_file_asks_first(review, qtbot, monkeypatch):
    answers, asked = [False, True], []
    monkeypatch.setattr(review_module, "confirm",
                        lambda parent, title, text, action: asked.append(text) or answers.pop(0))
    pick(review, "synced.zip")
    review.approve_button.click()
    qtbot.waitUntil(lambda: len(asked) == 1)
    qtbot.wait(100)
    assert queued(review) == [] and "other devices" in asked[0]
    pick(review, "synced.zip")
    review.approve_button.click()
    qtbot.waitUntil(lambda: queued(review) == ["synced.zip"])


def test_reject_and_undo(review, qtbot):
    pick(review, "old.zip")
    review.reject_button.click()
    qtbot.waitUntil(lambda: len(review.candidates.rows) == 3)
    qtbot.waitUntil(lambda: len(review.hidden.rows) == 1)
    review.hidden.select_rows([0])
    review.undo_button.click()
    qtbot.waitUntil(lambda: len(review.candidates.rows) == 4)


def test_whole_group_needs_a_category_first(review):
    assert not review.approve_all_button.isEnabled()
    review.category.setCurrentIndex(review.category.findData("archive-old"))
    assert review.approve_all_button.isEnabled()


def test_filters_by_category_folder_and_extension(review, qtbot):
    def names():
        return sorted(r["name"] for r in review.candidates.rows)
    review.category.setCurrentIndex(review.category.findData("temp-old"))
    qtbot.waitUntil(lambda: names() == ["a.tmp"])
    review.category.setCurrentIndex(0)
    review.extension.setText("zip")
    qtbot.waitUntil(lambda: names() == ["old.zip", "other.zip", "synced.zip"])
    review.folder.setText("onedrive")
    qtbot.waitUntil(lambda: names() == ["synced.zip"])


def test_open_folder_only_selects_the_file_in_windows(review, monkeypatch, box):
    opened = []
    monkeypatch.setattr(winfs, "show_in_windows_explorer", opened.append)
    pick(review, "old.zip")
    review.open_button.click()
    assert opened == [str(box.downloads / "old.zip")]


def open_final(review, qtbot, monkeypatch, *names, press=True):
    """Approve files, open the final review and optionally press its button."""
    seen = []

    def show(dialog):
        seen.append(dialog)
        if press:
            dialog.cleanup.click()
        return dialog.result()

    monkeypatch.setattr(review_module.FinalReview, "exec", show)
    for name in names:
        pick(review, name)
        review.approve_button.click()
        qtbot.waitUntil(lambda n=name: n in queued(review))
    review.queue_panel.final.click()
    qtbot.waitUntil(lambda: bool(seen))
    return seen[0]


def test_cleanup_is_off_until_the_safety_tests_pass(box, review, qtbot, monkeypatch):
    dialog = open_final(review, qtbot, monkeypatch, "old.zip")
    qtbot.waitUntil(lambda: len(dialog.table.rows) == 1)
    assert not dialog.cleanup.isEnabled()
    assert any("safety tests" in x.text() for x in dialog.findChildren(QLabel))
    qtbot.wait(100)
    assert not review.window().runner.busy and (box.downloads / "old.zip").exists()


@pytest.fixture
def opened(box, monkeypatch):
    """A gate that is open, with the test profile's folders in place of the real ones."""
    gate.write_record(Path(box.store.path).parent, 1)
    monkeypatch.setattr(run_module.Places, "detect", lambda: box.places)
    real = time.time_ns
    monkeypatch.setattr(run_module.time, "time_ns", lambda: real() + LATER)


def test_saying_no_moves_nothing(box, review, opened, qtbot, monkeypatch):
    monkeypatch.setattr(review_module, "confirm", lambda *a: False)
    dialog = open_final(review, qtbot, monkeypatch, "old.zip")
    assert dialog.cleanup.isEnabled() and dialog.cleanup.text() == "Move 1 file to Recycle Bin"
    qtbot.wait(200)
    assert (box.downloads / "old.zip").exists() and box.store.cleanup(1) is None


def test_confirmed_cleanup_moves_the_file_and_shows_it_in_history(box, review, opened, qtbot,
                                                                  monkeypatch):
    monkeypatch.setattr(review_module, "confirm", lambda *a: True)
    w = review.window()
    open_final(review, qtbot, monkeypatch, "old.zip")
    qtbot.waitUntil(lambda: len(w.history.items.rows) == 1, timeout=20_000)
    assert w.history.items.rows[0]["state"] == "moved" and "before" in w.history.summary.text()
    assert not (box.downloads / "old.zip").exists() and (box.downloads / "other.zip").exists()
    assert w.stack.currentWidget() is w.history
    w.show_page("review")
    qtbot.waitUntil(lambda: queued(review) == [] and len(review.candidates.rows) == 3)


def test_final_review_does_not_open_on_an_outdated_list(box, review, qtbot, monkeypatch):
    shown = []
    monkeypatch.setattr(review_module.FinalReview, "exec", lambda d: shown.append(d))
    pick(review, "old.zip")
    review.approve_button.click()
    qtbot.waitUntil(lambda: queued(review) == ["old.zip"])
    review._show_final(([], [1, 2], []))  # two were checked, but only one is in the queue now
    qtbot.waitUntil(lambda: "queue changed" in review.status.text())
    assert not shown


def test_decisions_pause_during_a_cleanup(box, review, qtbot):
    review.window().runner._job = "cleanup"
    pick(review, "old.zip")
    review.approve_button.click()
    qtbot.wait(150)
    review.window().runner._job = None
    assert box.queue() == set() and "cleanup" in review.status.text()


def test_problem_before_the_cleanup_is_explained(box, review, opened, qtbot, monkeypatch):
    monkeypatch.setattr(review_module, "confirm", lambda *a: True)
    monkeypatch.setattr(gate, "canary_problem", lambda data: "no bin today")
    w = review.window()
    open_final(review, qtbot, monkeypatch, "old.zip")
    qtbot.waitUntil(lambda: "no bin today" in w.history.summary.text())
    assert (box.downloads / "old.zip").exists()


def test_compare_and_approve_one_copy_from_the_window(box, review, qtbot):
    w = review.window()
    for name in ("one.zip", "two.zip"):
        make(box.downloads / name, 50, 3 * 1024 * 1024)
    box.scan()
    w.show_page("duplicates")
    d = w.duplicates
    qtbot.waitUntil(lambda: d.compare.isEnabled())
    d.compare.click()
    qtbot.waitUntil(lambda: len(d.groups.rows) == 1, timeout=10_000)
    assert not d.groups.chosen() and d.copies.rows == []  # nothing is preselected
    d.groups.select_row(0)
    qtbot.waitUntil(lambda: len(d.copies.rows) == 2)
    assert len(d.groups.rows[0]["sha256"]) == 64 and d.groups.rows[0]["sha256"] in d.hash.text()
    d.copies.select_row(0)
    d.approve_button.click()
    qtbot.waitUntil(lambda: [c["decided"] for c in d.copies.rows].count("approved") == 1)
    assert box.queue() <= {"one.zip", "two.zip"} and len(box.queue()) == 1


def test_decisions_pause_during_a_scan(review, qtbot, monkeypatch):
    monkeypatch.setattr(type(review._approver._runner), "scanning", True)
    pick(review, "old.zip")
    review.approve_button.click()
    qtbot.wait(100)
    assert queued(review) == [] and "paused" in review.status.text()


def test_a_file_held_open_is_reported_as_in_use(box):
    path = str(box.downloads / "old.zip")
    assert winfs.in_use(path) is False
    with open(path, "rb"):
        assert winfs.in_use(path) is True
    assert (box.downloads / "old.zip").exists()


def test_row_can_be_dragged_and_queue_takes_drops_itself(review, qtbot):
    """The pieces Windows needs for a mouse drag: a draggable row and a willing target."""
    index = review.candidates.model.index(0, 0)
    assert index.flags() & Qt.ItemFlag.ItemIsDragEnabled
    assert review.candidates.view.dragEnabled() and review.queue_panel.acceptDrops()
    assert not review.queue.view.acceptDrops() and not review.queue.view.viewport().acceptDrops()
    assert not review.candidates.view.acceptDrops()


def test_drop_event_from_an_unknown_source_is_refused(review, qtbot):
    pick(review, "old.zip")
    mime = review.candidates.model.mimeData(review.candidates.view.selectionModel().selectedRows())
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    review.queue_panel.dropEvent(event)  # no source, as when another program drops something
    qtbot.wait(100)
    assert not event.isAccepted() and queued(review) == []
