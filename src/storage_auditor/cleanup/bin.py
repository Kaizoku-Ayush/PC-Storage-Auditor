"""What the Recycle Bin of a drive can hold. Reads Windows' settings; never changes them."""
import ctypes
import os
import time
import winreg
from ctypes import wintypes

from .. import winfs

_BIN = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket"
_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_MAX_PATH = 259


class _Info(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_int64),
                ("i64NumItems", ctypes.c_int64)]


def _read(root, key, name):
    try:
        with winreg.OpenKey(root, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def settings(drive: str) -> dict | None:
    """{'limit': bytes, 'disabled': bool}, or None if Windows has no clear settings for it."""
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        if _read(root, _POLICY, "NoRecycleFiles"):
            return {"limit": 0, "disabled": True}
        if _read(root, _POLICY, "RecycleBinSize") is not None:
            return None  # a policy overrides the normal limit in ways not handled here
    name = ctypes.create_unicode_buffer(64)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(drive + "\\", name, 64):
        return None
    key = f"{_BIN}\\Volume\\{name.value[name.value.index('{'):].rstrip(chr(92))}"
    limit = _read(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
    off = _read(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete")
    if limit is None or off is None:
        return None
    return {"limit": limit * 1024 * 1024, "disabled": bool(off)}


def contents(drive: str) -> tuple[int, int]:
    """(bytes, items) in the drive's Recycle Bin."""
    info = _Info()
    info.cbSize = ctypes.sizeof(info)
    if ctypes.windll.shell32.SHQueryRecycleBinW(drive + "\\", ctypes.byref(info)):
        raise OSError(f"Windows would not describe the Recycle Bin of {drive}")
    return info.i64Size, info.i64NumItems


class Space:
    """Bytes in each Recycle Bin during a cleanup, without asking Windows before every file.

    Asking takes longer the fuller the bin is. So each answer is reused, plus everything since let
    through, until asking again costs little in comparison or the bin gets anywhere near full.
    """

    def __init__(self):
        self._known = {}  # drive -> (bytes, when asked, seconds the answer took)

    def used(self, drive: str, size: int, limit: int) -> int:
        """Bytes in the bin, before adding this file."""
        used, asked, cost = self._known.get(drive, (None, 0, 0))
        now = time.monotonic()
        if used is None or now - asked > max(1, 20 * cost) or used + size > limit * 0.8:
            used = contents(drive)[0]
            asked, cost = time.monotonic(), time.monotonic() - now
        self._known[drive] = (used + size, asked, cost)
        return used


def problem(path: str, size: int, space: Space | None = None) -> str | None:
    """Why this file can't safely go to the Recycle Bin, or None."""
    if len(path) > _MAX_PATH:
        return "Its path is too long for the Recycle Bin."
    drive = os.path.splitdrive(path)[0].upper()
    found = settings(drive)
    if found is None:
        return f"The Recycle Bin settings of {drive} could not be read."
    if found["disabled"]:
        return f"The Recycle Bin is turned off for {drive}."
    if size >= found["limit"]:
        return "It is too big for the Recycle Bin, so Windows would delete it for good."
    try:
        used = (space or Space()).used(drive, size, found["limit"])
    except OSError as e:
        return f"{e}."
    if used + size >= found["limit"]:
        return "The Recycle Bin is nearly full, and this would push older items out of it for good."
    return None


def find(drive: str, volume: str, file_id: str) -> str | None:
    """Look in the Recycle Bin for a file by its Windows identity."""
    try:
        owners = list(os.scandir(f"{drive}\\$Recycle.Bin"))
    except OSError:
        return None
    for owner in owners:
        try:
            names = [e.path for e in os.scandir(owner.path) if e.name.upper().startswith("$R")]
        except OSError:
            continue  # another user's
        for path in names:
            who = winfs.identity(path)
            if who and (who.volume, who.file_id) == (volume, file_id):
                return path
    return None
