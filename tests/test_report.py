from storage_auditor import report
from storage_auditor.kinds import by_kind
from storage_auditor.scanner import create_scan, run_scan


def test_report_lists_files_and_makes_no_recommendation(store, policy, tree):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    run_scan(store, policy, scan_id, intensity="high")
    text = report.build(store, scan_id)
    assert str(tree / "b" / "four") in text
    assert "status: completed" in text
    assert "NOT COMPLETE" not in text
    assert "safe to delete" not in text.lower()


def test_unfinished_scan_is_labelled(store, policy, tree):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    assert "NOT COMPLETE" in report.build(store, scan_id)


def test_kinds_group_by_extension(store, policy, tree):
    scan_id = create_scan(store, policy, 1, [str(tree)])
    run_scan(store, policy, scan_id, intensity="high")
    assert {(k, n) for k, n, _ in by_kind(store.extensions(scan_id))} == {
        ("Documents", 1), ("Archives", 1), ("Logs and dumps", 1), ("Other", 1)}
