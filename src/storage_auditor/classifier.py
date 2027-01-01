"""Decide how safe a file is to remove, from its location and metadata alone.

Order: protected, then known disposable locations, then recognised types in the
user's own folders. Everything else is unknown, which is treated as protected.
An extension by itself never makes a file disposable.
"""
import os
import re
from functools import lru_cache
from typing import NamedTuple

from . import winfs
from .kinds import KINDS
from .policy import Policy, is_within, norm

HIGH, REVIEW, PROTECTED, UNKNOWN = "high", "review", "protected", "unknown"
DAY = 86400 * 10**9
TEMP_DAYS, CACHE_DAYS, DUMP_DAYS, INSTALLER_DAYS, ARCHIVE_DAYS = 7, 7, 30, 30, 90


class Rule(NamedTuple):
    classification: str
    category: str
    confidence: int
    reason: str
    consequence: str
    owner: str = ""
    suggested: bool = False


_BREAKS = "Could break the program that owns it or lose its data."
_REBUILT = "The program recreates it. Close the program first; its next start may be slower."
RULES = {
    # protected
    "windows": Rule(PROTECTED, "Windows", 100, "Part of Windows or managed by it.",
                    "Could stop Windows from starting, updating or recovering.", "Windows"),
    "programs": Rule(PROTECTED, "Installed programs", 100, "Inside an installed program's folder.",
                     "Could break the program. Uninstall it from Windows Settings instead."),
    "programdata": Rule(PROTECTED, "Shared program data", 95,
                        "Data shared by installed programs and their installers.", _BREAKS),
    "store-app": Rule(PROTECTED, "Microsoft Store apps", 95, "Data of a Microsoft Store app.",
                      _BREAKS),
    "app-settings": Rule(PROTECTED, "Program settings", 90,
                         "In a folder where programs keep settings and data.", _BREAKS),
    "tool-managed": Rule(PROTECTED, "Developer tool storage", 90,
                         "Managed as a whole by a developer tool. Removing single files can leave "
                         "broken installs.", "Use the tool's own clean-up command instead."),
    "browser-profile": Rule(PROTECTED, "Browser profile", 95,
                            "Browser profile data, outside its cache folders.",
                            "Could lose bookmarks, passwords, history or extensions.", "Browser"),
    "game": Rule(PROTECTED, "Games", 95, "Inside a game library.",
                 "Could break the game. Uninstall it from its launcher instead."),
    "saves": Rule(PROTECTED, "Game saves", 95, "Looks like game saves or game settings.",
                  "Could lose game progress."),
    "project-history": Rule(PROTECTED, "Project history", 95, "Part of a Git repository.",
                            "Could corrupt the project's history."),
    "credentials": Rule(PROTECTED, "Keys and credentials", 95,
                        "Looks like a key, certificate or password store.",
                        "Could lock you out of accounts or encrypted data."),
    "database": Rule(PROTECTED, "Databases and mail", 90, "A database or mailbox file.",
                     "Could lose program data or email."),
    "virtual-disk": Rule(PROTECTED, "Virtual machine disks", 90, "A virtual machine's disk.",
                         "Would destroy the virtual machine and everything in it."),
    "program-component": Rule(PROTECTED, "Program components", 85,
                              "A library, driver or settings file that a program may need.",
                              _BREAKS),
    "system-attribute": Rule(PROTECTED, "System files", 90, "Windows marks it as a system file.",
                             "Could affect Windows or how folders are shown.", "Windows"),
    "redirect": Rule(PROTECTED, "Links", 100, "A link to something stored elsewhere.",
                     "Frees no space and may break whatever uses the link."),
    "cloud-only": Rule(PROTECTED, "Online-only files", 100,
                       "Stored in the cloud and using almost no space on this PC.",
                       "Would delete the cloud copy and free almost nothing."),
    "inventory-only": Rule(PROTECTED, "Inventory-only drive", 100,
                           "On a drive you set to inventory only.",
                           "Personal files and games live here. Enable a folder to review it."),
    "temp-recent": Rule(PROTECTED, "Recent temporary files", 80,
                        "Temporary, but it or its folder changed in the last 7 days.",
                        "A program may still be using it."),
    "cache-recent": Rule(PROTECTED, "Caches in use", 80, "Cache data from the last 7 days.",
                         "Still useful to the program, which would have to rebuild it."),
    # high confidence
    "temp-old": Rule(HIGH, "Temporary files", 90,
                     "In a Windows temporary folder, and nothing alongside it has changed for "
                     "7 days.", "Normally none. Close open programs first.", "", True),
    "browser-cache": Rule(HIGH, "Browser cache", 85,
                          "Cached web content in a known browser cache folder.",
                          "Sites load slower once. Close the browser first.", "Browser", True),
    "app-cache": Rule(HIGH, "Application cache", 80,
                      "In a cache folder with the standard layout used by Chromium-based apps.",
                      _REBUILT, "", True),
    "shader-cache": Rule(HIGH, "Graphics shader cache", 85,
                         "Compiled graphics shaders, rebuilt by the driver.",
                         "Games may stutter or load slower the next time they run.",
                         "Graphics driver", True),
    "package-cache": Rule(HIGH, "Package download cache", 85,
                          "Downloads kept by pip or npm to speed up later installs.",
                          "Later installs download it again.", "pip or npm", True),
    "crash-dump": Rule(HIGH, "Crash dumps", 90,
                       "A program crash record more than 30 days old.",
                       "You can no longer use it to diagnose that crash.", "", True),
    "error-report": Rule(HIGH, "Error reports", 85,
                         "A Windows error report more than 30 days old.",
                         "You can no longer use it to diagnose that error.", "Windows", True),
    # review
    "crash-dump-recent": Rule(REVIEW, "Recent crash dumps", 60, "A recent program crash record.",
                              "Useful if you are still diagnosing the crash.", "", True),
    "temp-personal": Rule(REVIEW, "Documents in temporary folders", 40,
                          "In a temporary folder, but looks like a document, picture or archive.",
                          "Could be the only copy of something opened from an email or archive.",
                          "", True),
    "installer-old": Rule(REVIEW, "Old installers", 60,
                          "Looks like an installer, and is more than 30 days old.",
                          "You would need to download it again to reinstall.", "", True),
    "archive-old": Rule(REVIEW, "Old archives", 40, "An archive more than 90 days old.",
                        "May hold the only copy of its contents. Look inside first.", "", True),
    "disk-image-old": Rule(REVIEW, "Old disk images", 50, "A disc image more than 30 days old.",
                           "You would need to download it again.", "", True),
    "model-cache": Rule(REVIEW, "AI model downloads", 50,
                        "A model downloaded by Hugging Face or PyTorch.",
                        "Programs using it download it again, which can be many gigabytes.",
                        "Hugging Face or PyTorch", True),
    "downloaded-program": Rule(REVIEW, "Downloaded programs", 30,
                               "A program file that may be a portable app you still use.",
                               "The app would stop working."),
    "recent-download": Rule(REVIEW, "Recent installers and archives", 30,
                            "An installer, archive or disc image you got recently.",
                            "You may still need it."),
    "personal": Rule(REVIEW, "Personal files", 20, "Your own document, picture, video or audio.",
                     "Only you can judge. It may be the only copy."),
    # unknown
    "app-unknown": Rule(UNKNOWN, "Unrecognised program data", 0,
                        "Program data that no rule recognises.", _BREAKS),
    "unknown": Rule(UNKNOWN, "Unrecognised", 0, "No rule recognises this file.",
                    "Unknown, so it is treated as protected."),
}


def is_game_folder(name: str) -> bool:
    return name.lower() in _GAME_DIRS


class Places(NamedTuple):
    windows: str
    programs: tuple
    programdata: str
    profile: str
    local: str
    roaming: str
    temps: tuple
    user_folders: tuple
    onedrive: tuple

    @classmethod
    def detect(cls) -> "Places":
        kf = winfs.known_folder
        profile, windows, local = kf("Profile"), kf("Windows"), kf("LocalAppData")
        env = os.environ
        one = {env.get(k) for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")}
        users = [kf(n) for n in ("Downloads", "Desktop", "Documents", "Pictures", "Videos")]
        users += [os.path.join(profile, n) for n in ("Desktop", "Documents", "Pictures", "Music")]
        return cls(windows,
                   tuple(filter(None, (env.get("ProgramFiles"), env.get("ProgramFiles(x86)"),
                                       env.get("ProgramW6432")))),
                   env.get("ProgramData", "C:\\ProgramData"), profile, local,
                   os.path.join(profile, "AppData", "Roaming"),
                   (os.path.join(local, "Temp"), os.path.join(windows, "Temp")),
                   tuple(dict.fromkeys(filter(None, users))), tuple(filter(None, one)))


class Verdict(NamedTuple):
    rule: str
    classification: str
    suggested: bool
    synced: bool


def _exts(*kinds):
    return frozenset(e for k in kinds for e in KINDS[k].split())


_PERSONAL = _exts("Video", "Pictures", "Audio", "Documents")
_ARCHIVES = _exts("Archives")
_IMAGES = frozenset({".iso", ".img"})
_PACKAGES = _exts("Installers") | {".apk", ".xapk"}
_DUMPS = frozenset({".dmp", ".mdmp", ".hdmp"})
_CREDENTIALS = frozenset({".pem", ".key", ".pfx", ".p12", ".kdbx", ".ppk", ".jks", ".gpg", ".asc",
                          ".wallet"})
_DATABASES = _exts("Databases") | {".pst", ".ost", ".sqlite-wal", ".sqlite-shm", ".db-wal",
                                   ".db-shm", ".mdf", ".ldf"}
_VM_DISKS = frozenset({".vhd", ".vhdx", ".avhdx", ".vmdk", ".vdi", ".qcow2"})
_COMPONENTS = frozenset({".dll", ".sys", ".drv", ".ocx", ".ini", ".cfg", ".conf", ".config",
                         ".reg", ".env", ".inf", ".cat", ".manifest"})
_ROOT_FILES = frozenset({"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "bootnxt",
                         "bootsect.bak", "dumpstack.log", "dumpstack.log.tmp"})
_SYSTEM_TOP = frozenset({"$recycle.bin", "system volume information", "recovery", "$winreagent",
                         "$sysreset", "$windows.~bt", "$windows.~ws", "windows.old", "boot", "efi",
                         "config.msi", "msocache", "perflogs", "drivers", "oem", "$getcurrent",
                         "documents and settings"})
_GAME_DIRS = frozenset({"steamapps", "steamlibrary", "epic games", "xboxgames", "gog games",
                        "gog galaxy", "riot games", "rockstar games", "ea games", "battle.net",
                        "ubisoft game launcher", "vortex mods", "games"})
_SAVE_DIRS = frozenset({"saves", "savegames", "gamesaves", "saved games", "savedgames",
                        "save games", "savedata", "my games"})
_KEY_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube"})
_CHROMIUM_CACHES = frozenset({"gpucache", "code cache", "dawncache", "dawngraphitecache",
                              "dawnwebgpucache", "grshadercache", "shadercache",
                              "graphitedawncache"})
_INSTALLER_NAME = re.compile(
    r"setup|install|[-_.](x64|x86|win32|win64|amd64|windows)|(win|windows)[-_]?(x?64|32)", re.I)
_FIREFOX_PROFILE = re.compile(r".+\.default(-release|-esr|-nightly)?(-\d+)?$")


class Classifier:
    def __init__(self, places: Places, policy: Policy, now_ns: int):
        self.policy, self.now = policy, now_ns
        join = os.path.join
        p = self.places = Places(*(tuple(norm(x) for x in v) if isinstance(v, tuple) else norm(v)
                                   for v in places))
        cache = join(p.profile, ".cache")
        self._known = [(norm(a), rule) for a, rule in (
            (join(cache, "huggingface"), "model-cache"), (join(cache, "torch"), "model-cache"),
            (join(p.local, "crashdumps"), "dump-folder"),
            (join(p.local, r"microsoft\windows\wer\reportarchive"), "report-folder"),
            (join(p.local, r"microsoft\windows\wer\reportqueue"), "report-folder"),
            (join(p.local, r"microsoft\windows\inetcache"), "browser-cache"),
            (join(p.local, r"nvidia\dxcache"), "shader-cache"),
            (join(p.local, r"nvidia\glcache"), "shader-cache"),
            (join(p.local, r"amd\dxcache"), "shader-cache"),
            (join(p.local, "d3dscache"), "shader-cache"),
            (join(p.local, r"pip\cache"), "package-cache"),
            (join(p.local, r"npm-cache\_cacache"), "package-cache"),
            (join(p.local, r"uv\cache"), "tool-managed"), (join(p.local, "uv"), "tool-managed"),
            (join(p.local, r"pnpm"), "tool-managed"), (join(p.local, r"yarn"), "tool-managed"),
            (join(p.local, r"docker"), "tool-managed"), (join(p.local, r"wsl"), "tool-managed"),
            (join(p.local, r"android\sdk"), "tool-managed"),
            (join(p.local, r"ms-playwright"), "tool-managed"),
            (join(p.profile, ".ollama"), "tool-managed"),
            (join(p.profile, ".gradle"), "tool-managed"), (join(p.profile, ".m2"), "tool-managed"),
            (join(p.profile, ".nuget"), "tool-managed"), (join(p.profile, ".cargo"), "tool-managed"),
            (join(p.profile, ".rustup"), "tool-managed"),
            (join(p.profile, ".android"), "tool-managed"), (join(p.profile, ".bun"), "tool-managed"),
        )]
        self._zone = lru_cache(maxsize=4096)(self._find_zone)
        self._synced = lru_cache(maxsize=4096)(self._is_synced)

    @staticmethod
    def explain(verdict: "Verdict") -> str:
        return RULES[verdict.rule].reason

    def temp_root(self, folder: str) -> str | None:
        """The temporary folder that contains this folder, if any."""
        return next((t for t in self.places.temps if is_within(folder, t)), None)

    def _is_synced(self, folder: str) -> bool:
        """In OneDrive, as Windows reports it or by the folder names OneDrive always uses."""
        if any(is_within(folder, o) for o in self.places.onedrive):
            return True
        home = self.places.profile
        top = folder[len(home):] if is_within(folder, home) else os.path.splitdrive(folder)[1]
        name = (top.split("\\") + ["", ""])[1]
        return name == "onedrive" or name.startswith("onedrive - ")

    def _find_zone(self, folder: str) -> str:
        """A protected rule name, or the name of a kind of place that file checks refine."""
        p = self.places
        if not self.policy.recommendations_allowed(folder):
            return "inventory-only"
        parts = folder.split("\\")[1:]
        names = set(parts)
        if ".git" in names:
            return "project-history"
        if names & _KEY_DIRS:
            return "credentials"
        if parts and parts[0] in _SYSTEM_TOP:
            return "windows"
        if self.temp_root(folder):
            return "temp"
        if is_within(folder, p.windows):
            return "windows"
        if any(is_within(folder, x) for x in p.programs):
            return "programs"
        if is_within(folder, p.programdata):
            return "programdata"
        if names & _GAME_DIRS:
            return "game" if self.policy.drives.get(folder[:2].upper()) == "analyze" \
                else "inventory-only"
        if names & _SAVE_DIRS:
            return "saves"
        in_local, in_roaming = is_within(folder, p.local), is_within(folder, p.roaming)
        if in_local and is_within(folder, p.local + "\\programs"):
            return "programs"
        if in_local and is_within(folder, p.local + "\\packages"):
            return "store-app"
        for prefix, zone in self._known:
            if is_within(folder, prefix):
                return zone
        chromium = bool(names & _CHROMIUM_CACHES) or any(
            pair == ("cache", "cache_data") for pair in zip(parts, parts[1:]))
        if "user data" in names and in_local:
            return "browser-cache" if chromium else "browser-profile"
        if "old firefox data" in names or any(_FIREFOX_PROFILE.match(n) for n in parts):
            if in_local and names & {"cache2", "startupcache", "jumplistcache"}:
                return "browser-cache"
            return "browser-profile"
        if in_local or in_roaming:
            if chromium:
                return "app-cache"
            if in_roaming or is_within(folder, p.local + "\\microsoft"):
                return "app-settings"
            return "app-unknown"
        if is_within(folder, p.profile + "\\appdata"):
            return "app-unknown"
        if any(is_within(folder, u) for u in p.user_folders):
            return "user"
        if is_within(folder, p.profile):
            inside = parts[len(p.profile.split("\\")) - 1:]
            if inside and inside[0].startswith("."):
                return "app-settings"
        if any(is_within(folder, f) for f in self.policy.cleanup_folders):
            return "user"
        return "unknown"

    def classify(self, path: str, *, mtime_ns: int, ctime_ns: int, attrs: int = 0,
                 reparse_tag: int = 0, cloud_only: bool = False, group_newest_ns: int = 0,
                 folder_has_libraries: bool = False) -> Verdict:
        """group_newest_ns: newest change anywhere in the file's top-level temporary folder."""
        full = norm(path)
        folder, name = os.path.split(full)
        synced = self._synced(folder)
        rule = self._rule(folder, name, max(mtime_ns, ctime_ns, group_newest_ns), attrs,
                          reparse_tag, cloud_only, folder_has_libraries)
        if synced and RULES[rule].classification == HIGH:
            rule = "temp-personal"  # removing a synced file reaches other devices
        r = RULES[rule]
        return Verdict(rule, r.classification, r.suggested, synced)

    def _rule(self, folder, name, newest, attrs, tag, cloud_only, has_libraries) -> str:
        if tag and not winfs.is_cloud_tag(tag):
            return "redirect"
        if cloud_only:
            return "cloud-only"
        zone = self._zone(folder)
        if zone == "inventory-only":
            return zone
        if name in _ROOT_FILES and len(folder) <= 3:
            return "windows"
        if zone in RULES and RULES[zone].classification == PROTECTED:
            return zone
        ext = os.path.splitext(name)[1]
        if ext in _CREDENTIALS or name.startswith(("id_rsa", "id_ed25519")):
            return "credentials"
        if ext in _DATABASES:
            return "database"
        if ext in _VM_DISKS:
            return "virtual-disk"
        if ext == ".sav":
            return "saves"
        if attrs & 0x4:
            return "system-attribute"
        days = (self.now - newest) / DAY
        if zone == "temp":
            if days < TEMP_DAYS:
                return "temp-recent"
            return "temp-personal" if ext in _PERSONAL | _ARCHIVES | _IMAGES else "temp-old"
        if r"\inetcache\content." in folder and ext in _PERSONAL | _ARCHIVES:
            return "temp-personal"  # attachments opened from Outlook or Word
        if zone in ("browser-cache", "app-cache", "shader-cache", "package-cache"):
            return zone if days >= CACHE_DAYS else "cache-recent"
        if zone == "dump-folder":
            if ext not in _DUMPS:
                return "app-unknown"
            return "crash-dump" if days >= DUMP_DAYS else "crash-dump-recent"
        if zone == "report-folder":
            return "error-report" if days >= DUMP_DAYS else "app-settings"
        if zone != "user":
            return zone
        if ext in _COMPONENTS:
            return "program-component"
        if ext in _PACKAGES or (ext == ".exe" and not has_libraries
                                and _INSTALLER_NAME.search(name)):
            return "installer-old" if days >= INSTALLER_DAYS else "recent-download"
        if ext == ".exe":
            return "downloaded-program"
        if ext in _ARCHIVES:
            return "archive-old" if days >= ARCHIVE_DAYS else "recent-download"
        if ext in _IMAGES:
            return "disk-image-old" if days >= INSTALLER_DAYS else "recent-download"
        return "personal" if ext in _PERSONAL else "unknown"
