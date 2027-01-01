"""What may be scanned, and where recommendations may ever be made."""
import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import winfs


class PolicyError(Exception):
    pass


ANALYZE = "analyze"      # inventory and, later, recommendations
INVENTORY = "inventory"  # sizes only, unless a folder is explicitly enabled


@lru_cache(maxsize=16384)  # the same few folders are compared for every file in a scan
def norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(winfs.strip_prefix(path)))


def is_within(path: str, parent: str) -> bool:
    child, parent = norm(path), norm(parent)
    return child == parent or child.startswith(parent.rstrip("\\") + "\\")


@dataclass(frozen=True)
class Policy:
    drives: dict = field(default_factory=lambda: {"C:": ANALYZE, "Z:": INVENTORY})
    exclusions: tuple = ()
    cleanup_folders: tuple = ()  # folders on inventory drives the user has enabled

    def check_root(self, path: str) -> str:
        """Return the true path of a scan root, or refuse it."""
        full = os.path.abspath(winfs.strip_prefix(path))
        drive = os.path.splitdrive(full)[0].upper()
        if drive not in self.drives:
            raise PolicyError(f"Drive {drive or full} is not permitted by the scan settings")
        if not winfs.volume_available(full):
            raise PolicyError(f"Drive {drive} is not available")
        if not winfs.is_fixed_drive(full):
            raise PolicyError(f"Drive {drive} is not a local fixed drive")
        try:
            link = winfs.first_link_in(full)
        except OSError as e:
            raise PolicyError(f"Cannot check {full}: {e.strerror}") from e
        if link:
            raise PolicyError(f"{full} passes through a link at {link}")
        if not os.path.isdir(winfs.extended(full)):
            raise PolicyError(f"{full} is not a folder")
        return winfs.strip_prefix(os.path.realpath(full))  # expands 8.3 short names

    def is_excluded(self, path: str) -> bool:
        return any(is_within(path, e) for e in self.exclusions)

    def recommendations_allowed(self, path: str) -> bool:
        mode = self.drives.get(os.path.splitdrive(norm(path))[0].upper())
        return mode == ANALYZE or (
            mode == INVENTORY and any(is_within(path, f) for f in self.cleanup_folders))


def load_policy(settings: Path) -> Policy:
    if not settings.exists():
        return Policy()
    raw = json.loads(settings.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise PolicyError(f"{settings} must hold one {{...}} block")
    unknown = set(raw) - {"drives", "exclusions", "cleanup_folders"}
    if unknown:
        raise PolicyError(f"Unknown settings in {settings}: {', '.join(sorted(unknown))}")
    for key in ("exclusions", "cleanup_folders"):
        paths = raw.get(key, [])
        if not isinstance(paths, list) or not all(
                isinstance(p, str) and os.path.splitdrive(p)[0][1:] == ":"
                and os.path.isabs(p) for p in paths):
            raise PolicyError(f'"{key}" in {settings} must be a list of full paths, such as '
                              '["C:\\\\Folder"]')
    drives = raw.get("drives", Policy().drives)
    if not isinstance(drives, dict) or not all(
            len(k) == 2 and k[0].isalpha() and k[1] == ":" for k in drives):
        raise PolicyError(f'"drives" in {settings} must look like {{"C:": "analyze"}}')
    drives = {k.upper(): v for k, v in drives.items()}
    if bad := [v for v in drives.values() if v not in (ANALYZE, INVENTORY)]:
        raise PolicyError(f"Unknown drive mode in {settings}: {bad[0]}")
    return Policy(drives, tuple(raw.get("exclusions", ())), tuple(raw.get("cleanup_folders", ())))


def phase_one_roots() -> list[str]:
    """User folders and temporary storage on C:. Only folders that exist are returned."""
    kf = winfs.known_folder
    profile, windows = kf("Profile"), kf("Windows")
    candidates = [kf(n) for n in ("Downloads", "Desktop", "Documents", "Videos", "Pictures")]
    # Folders left behind in the profile when OneDrive took over the real ones.
    candidates += [os.path.join(profile, n) for n in ("Desktop", "Documents", "Pictures")]
    candidates += [os.path.join(windows, "Temp"), os.path.join(kf("LocalAppData"), "Temp"),
                   os.environ.get("TEMP"), os.environ.get("TMP"),
                   "C:\\Temp", "C:\\tmp", os.path.join(profile, "tmp")]
    roots = {}
    for path in candidates:
        if path and path.upper().startswith("C:\\") and os.path.isdir(path):
            roots.setdefault(norm(path), path)
    return list(roots.values())


def phase_roots(phase: int, policy: Policy) -> list[str]:
    if phase == 1:
        return phase_one_roots()
    mode = ANALYZE if phase == 2 else INVENTORY
    return [d + "\\" for d, m in policy.drives.items() if m == mode]


def check_phase_order(store, phase: int):
    if phase > 1 and store.latest_completed(phase - 1) is None:
        raise PolicyError(f"Phase {phase - 1} must be completed before Phase {phase}")
