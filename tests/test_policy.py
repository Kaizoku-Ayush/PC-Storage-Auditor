import pytest

from storage_auditor.policy import Policy, PolicyError, phase_one_roots


def test_unlisted_drive_is_refused():
    with pytest.raises(PolicyError, match="not permitted"):
        Policy().check_root("Q:\\anything")


def test_network_path_is_refused():
    with pytest.raises(PolicyError):
        Policy().check_root(r"\\server\share")


def test_z_is_inventory_only_until_a_folder_is_enabled():
    p = Policy(cleanup_folders=(r"Z:\Others\old",))
    assert p.recommendations_allowed(r"C:\Users\me\Downloads\x.zip")
    assert not p.recommendations_allowed(r"Z:\Games\x.zip")
    assert p.recommendations_allowed(r"Z:\others\OLD\x.zip")
    assert not p.recommendations_allowed(r"Z:\Others\older\x.zip")
    assert not p.recommendations_allowed(r"Z:\Others\old\..\x.zip")


def test_phase_one_covers_only_c_and_existing_folders():
    roots = phase_one_roots()
    assert roots and all(r.upper().startswith("C:\\") for r in roots)
    assert any(r.lower().endswith("\\downloads") for r in roots)
