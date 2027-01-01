import pytest

from storage_auditor.classifier import RULES, Classifier, Places
from storage_auditor.policy import Policy

DAY = 86400 * 10**9
NOW = 2000 * DAY
U = r"C:\Users\me"
L = U + r"\AppData\Local"
R = U + r"\AppData\Roaming"
PLACES = Places(
    windows=r"C:\Windows", programs=(r"C:\Program Files", r"C:\Program Files (x86)"),
    programdata=r"C:\ProgramData", profile=U, local=L, roaming=R,
    temps=(L + r"\Temp", r"C:\Windows\Temp"),
    user_folders=(U + r"\Downloads", U + r"\OneDrive\Desktop", U + r"\OneDrive\Documents",
                  U + r"\Videos"),
    onedrive=(U + r"\OneDrive",))


def verdict(path, age=400, created=None, policy=Policy(), **kw):
    created = age if created is None else created
    return Classifier(PLACES, policy, NOW).classify(
        path, mtime_ns=NOW - age * DAY, ctime_ns=NOW - created * DAY, **kw)


@pytest.mark.parametrize("path", [
    r"C:\Windows\System32\old.tmp",
    r"C:\Windows\Installer\1a2b.msi",
    r"C:\Windows\Minidump\x.dmp",
    r"C:\Windows.old\Users\x.zip",
    r"C:\pagefile.sys", r"C:\hiberfil.sys",
    r"C:\$Recycle.Bin\S-1-5\x.zip",
    r"C:\System Volume Information\x.tmp",
    r"C:\Program Files\App\cache\x.tmp",
    r"C:\ProgramData\Package Cache\x.msi",
    L + r"\Programs\App\Cache\Cache_Data\f_1",
    L + r"\Packages\App\TempState\x.tmp",
    L + r"\Google\Chrome\User Data\Default\Login Data",
    L + r"\Google\Chrome\User Data\Default\History",
    R + r"\Mozilla\Firefox\Profiles\x.default-release\logins.json",
    U + r"\OneDrive\Desktop\Old Firefox Data\x.default-release\storage\a.zip",
    R + r"\SomeApp\old.zip",
    U + r"\.ssh\id_rsa",
    U + r"\Downloads\keys.pem", U + r"\Downloads\vault.kdbx",
    U + r"\Downloads\app.sqlite", U + r"\Downloads\thing.dll",
    U + r"\OneDrive\Documents\My Games\FF7\a.zip",
    U + r"\OneDrive\Documents\Witcher 2\gamesaves\x.zip",
    r"C:\SteamLibrary\steamapps\common\G\intro.mp4",
    U + r"\Downloads\proj\.git\objects\pack\a.zip",
    L + r"\Temp\work\app.db",
    L + r"\Temp\clone\.git\HEAD",
    L + r"\uv\cache\archive-v0\x\lib.py",
    U + r"\.ollama\models\blobs\sha256-1",
])
def test_protected(path):
    assert verdict(path).classification == "protected", path


@pytest.mark.parametrize("path", [
    L + r"\Temp\abc.tmp", r"C:\Windows\Temp\abc.log",
    L + r"\Temp\extract\setup.dll",
    L + r"\CrashDumps\game.exe.123.dmp",
    L + r"\Google\Chrome\User Data\Profile 1\Cache\Cache_Data\f_0001",
    L + r"\Mozilla\Firefox\Profiles\x.default-release\cache2\entries\AB",
    R + r"\discord\GPUCache\data_1",
    L + r"\NVIDIA\DXCache\a.nvph",
    L + r"\pip\cache\http-v2\a\b",
])
def test_high_confidence_only_in_known_places(path):
    v = verdict(path)
    assert (v.classification, v.suggested) == ("high", True), path


@pytest.mark.parametrize("path", [
    r"C:\Stuff\x.tmp", r"C:\Stuff\cache\x", U + r"\Downloads\x.tmp", U + r"\Downloads\x.bak",
    L + r"\SomeApp\temp\x.tmp", L + r"\SomeApp\cache\x.bin", L + r"\SomeApp\logs\x.log",
    r"C:\mystery.bin", U + r"\Downloads\code\main.py",
])
def test_looking_temporary_is_not_enough(path):
    assert verdict(path).classification == "unknown", path


def test_lookalike_folder_names_do_not_match():
    assert verdict(L + r"\Temporary\x.tmp").classification == "unknown"
    assert verdict(L + r"\Temp\..\SomeApp\x.tmp").classification == "unknown"
    assert verdict(r"C:\Windows\Temp\..\System32\x.tmp").classification == "protected"


def test_recent_temp_is_left_alone():
    assert verdict(L + r"\Temp\x.tmp", age=2).classification == "protected"


def test_old_file_extracted_today_counts_as_recent():
    assert verdict(L + r"\Temp\x.tmp", age=900, created=0).classification == "protected"


def test_old_temp_file_beside_a_recent_one_is_left_alone():
    v = verdict(L + r"\Temp\session\old.tmp", group_newest_ns=NOW - DAY)
    assert v.classification == "protected"


def test_personal_looking_file_in_temp_needs_review():
    assert verdict(L + r"\Temp\thesis.docx").classification == "review"


def test_recent_crash_dump_needs_review():
    assert verdict(L + r"\CrashDumps\a.dmp", age=5).classification == "review"


def test_old_installer_and_archive_are_suggested_but_need_review():
    for name in ("OllamaSetup.exe", "LibreOffice.msi", "backup.zip", "linux.iso"):
        v = verdict(U + "\\Downloads\\" + name)
        assert (v.classification, v.suggested) == ("review", True), name


def test_personal_files_can_be_reviewed_but_are_never_suggested():
    for path in (U + r"\Videos\wedding.mp4", U + r"\Downloads\resume.pdf",
                 U + r"\Downloads\recent.zip"):
        v = verdict(path, age=10 if "recent" in path else 900)
        assert (v.classification, v.suggested) == ("review", False), path


def test_portable_program_is_not_called_an_installer():
    v = verdict(U + r"\Downloads\scrcpy\setup-x64.exe", folder_has_libraries=True)
    assert (v.rule, v.suggested) == ("downloaded-program", False)


def test_onedrive_is_marked_and_never_high_confidence():
    v = verdict(U + r"\OneDrive\Documents\old.zip")
    assert (v.classification, v.synced) == ("review", True)
    places = PLACES._replace(temps=(U + r"\OneDrive\Temp",))
    c = Classifier(places, Policy(), NOW)
    assert c.classify(U + r"\OneDrive\Temp\x.tmp", mtime_ns=0, ctime_ns=0).classification != "high"


def test_online_only_links_and_system_files_are_protected():
    p = U + r"\Downloads\a.zip"
    assert verdict(p, cloud_only=True).classification == "protected"
    assert verdict(p, reparse_tag=0xA000000C).classification == "protected"
    assert verdict(p, attrs=0x4).classification == "protected"


def test_z_gets_no_recommendation_until_folder_enabled():
    path = r"Z:\Others\old\setup.zip"
    assert verdict(path).rule == "inventory-only"
    enabled = Policy(cleanup_folders=(r"Z:\Others\old",))
    assert verdict(path, policy=enabled).classification == "review"
    assert verdict(r"Z:\Games\G\x.zip", policy=enabled).rule == "inventory-only"


def test_every_rule_explains_itself():
    for name, r in RULES.items():
        assert r.reason and r.consequence and 0 <= r.confidence <= 100, name
        assert r.classification in ("high", "review", "protected", "unknown")


def test_opened_email_attachments_in_web_cache_need_review():
    inet = L + r"\Microsoft\Windows\INetCache"
    assert verdict(inet + r"\Content.Outlook\AB12\contract.docx").classification == "review"
    assert verdict(inet + r"\IE\AB12\logo.png").classification == "high"


@pytest.mark.parametrize("name", ["game.rar1", "game.rar", "game.zip", "setup.exe"])
def test_unfinished_idm_downloads_are_protected(name):
    p = Places.detect()
    c = Classifier(p, Policy(), 10**19 // 5)
    v = c.classify(p.roaming + "\\IDM\\DwnlData\\me\\game_1\\" + name, mtime_ns=0, ctime_ns=0)
    assert v.classification == "protected"
