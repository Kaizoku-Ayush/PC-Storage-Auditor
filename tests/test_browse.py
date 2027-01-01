import sqlite3

import pytest

from storage_auditor.analysis import analyze
from storage_auditor.browse import Browser, FileQuery
from storage_auditor.scanner import create_scan, run_scan


@pytest.fixture
def browser(store, policy, tree):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    run_scan(store, policy, scan_id, intensity="high")
    analyze(store, policy, scan_id)
    b = Browser(store.path)
    yield b
    b.close()


def found(browser, **kw):
    page = browser.files(FileQuery(scan_ids=(1,), **kw), 100, 0)
    assert page.total == len(page.rows)
    return [r["name"] for r in page.rows]


def folder(browser, name):
    return next(r for r in browser.folders(FileQuery(scan_ids=(1,)), 100, 0).rows
                if r["name"] == name)["id"]


def test_browser_cannot_write(browser):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        browser.db.execute("UPDATE files SET size=0")


def test_filters_and_sorting(browser):
    assert found(browser) == ["four", "three.log", "two.ZIP", "one.txt"]
    assert found(browser, sort="name", descending=False) == ["four", "one.txt", "three.log",
                                                             "two.ZIP"]
    assert found(browser, min_size=3000) == ["four", "three.log"]
    assert found(browser, kind="Archives") == ["two.ZIP"]
    assert found(browser, kind="Other") == ["four"]
    assert found(browser, text="THREE") == ["three.log"]
    assert found(browser, classification="unknown") == []
    assert len(found(browser, classification="protected")) == 4  # recent temporary files


def test_search_text_is_literal(browser):
    assert found(browser, text="%") == []
    assert found(browser, text="_") == []
    assert found(browser, text="' OR 1=1 --") == []


def test_unknown_sort_column_is_refused(browser):
    with pytest.raises(ValueError):
        found(browser, sort="size; DROP TABLE files")


def test_files_under_a_folder_include_subfolders(browser):
    assert found(browser, under=folder(browser, "a")) == ["three.log", "two.ZIP"]


def test_contents_lists_folders_and_files_directly_inside(browser):
    page = browser.contents(folder(browser, "a"), "allocated", True, 100, 0)
    assert [(r["type"], r["name"]) for r in page.rows] == [("folder", "deep"), ("file", "two.ZIP")]
    assert page.total == 2


def test_paging(browser):
    q = FileQuery(scan_ids=(1,))
    first, second = browser.files(q, 3, 0), browser.files(q, 3, 3)
    assert first.total == second.total == 4
    assert [r["name"] for r in second.rows] == ["one.txt"]


def test_kinds_for_folder_and_overview(browser):
    assert {(k, n) for k, n, _ in browser.kinds((1,), folder(browser, "a"))} == {
        ("Archives", 1), ("Logs and dumps", 1)}
    o = browser.overview(1)
    assert o["summary"]["files"] == 4
    assert sum(r["files"] for r in o["rules"]) == 4
    assert sum(o["groups"].values()) == o["summary"]["allocated"]
