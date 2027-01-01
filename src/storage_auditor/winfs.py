"""Read-only Windows filesystem facts.

Files are only ever opened with FILE_READ_ATTRIBUTES, which cannot read or change
content and does not make OneDrive download anything.
"""
import contextlib
import ctypes
import msvcrt
import os
import uuid
from ctypes import wintypes
from typing import NamedTuple

ATTR_DIRECTORY = 0x10
ATTR_REPARSE = 0x400
ATTR_OFFLINE = 0x1000
ATTR_RECALL_ON_OPEN = 0x40000
ATTR_RECALL_ON_DATA = 0x400000
CLOUD_ATTRS = ATTR_OFFLINE | ATTR_RECALL_ON_OPEN | ATTR_RECALL_ON_DATA

_FILE_READ_ATTRIBUTES = 0x80
_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_OPEN_FLAGS = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
_INVALID_HANDLE = ctypes.c_void_p(-1).value

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = ctypes.c_void_p
_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
_k32.GetFileInformationByHandleEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                              wintypes.DWORD]
_k32.GetCurrentThread.restype = ctypes.c_void_p
_k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
_k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
_k32.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD,
                                           wintypes.DWORD]


class _StandardInfo(ctypes.Structure):
    _fields_ = [("AllocationSize", ctypes.c_int64), ("EndOfFile", ctypes.c_int64),
                ("NumberOfLinks", wintypes.DWORD), ("DeletePending", ctypes.c_ubyte),
                ("Directory", ctypes.c_ubyte)]


class _IdInfo(ctypes.Structure):
    _fields_ = [("Volume", ctypes.c_uint64), ("FileId", ctypes.c_ubyte * 16)]


class Identity(NamedTuple):
    volume: str
    file_id: str
    allocated: int
    links: int


def strip_prefix(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def extended(path: str) -> str:
    """\\\\?\\ form: supports long paths and stops Windows reinterpreting odd names."""
    return path if path.startswith("\\\\") else "\\\\?\\" + path


def identity(path: str) -> Identity | None:
    """Volume, file ID, size on disk and link count, or None if Windows won't say."""
    handle = _k32.CreateFileW(extended(path), _FILE_READ_ATTRIBUTES, _SHARE_ALL, None,
                              _OPEN_EXISTING, _OPEN_FLAGS, None)
    if handle == _INVALID_HANDLE:
        return None
    try:
        std, fid = _StandardInfo(), _IdInfo()
        if not _k32.GetFileInformationByHandleEx(handle, 1, ctypes.byref(std), ctypes.sizeof(std)):
            return None
        if not _k32.GetFileInformationByHandleEx(handle, 18, ctypes.byref(fid), ctypes.sizeof(fid)):
            return None
        return Identity(f"{fid.Volume:016x}", bytes(fid.FileId).hex(), std.AllocationSize,
                        std.NumberOfLinks)
    finally:
        _k32.CloseHandle(handle)


def is_cloud_tag(tag: int) -> bool:
    """IO_REPARSE_TAG_CLOUD and its CLOUD_1..CLOUD_F variants (OneDrive and similar)."""
    return tag & 0xFFFF0FFF == 0x9000001A


def is_link(attrs: int, tag: int) -> bool:
    """Any reparse point that isn't a cloud file: junction, symlink, mount point, unknown."""
    return bool(attrs & ATTR_REPARSE) and not is_cloud_tag(tag)


def is_cloud_only(attrs: int) -> bool:
    return bool(attrs & CLOUD_ATTRS)


def lstat(path: str) -> os.stat_result:
    return os.lstat(extended(path))


def first_link_in(path: str) -> str | None:
    """The first component of path (drive root downwards) that is a link, if any."""
    drive, rest = os.path.splitdrive(path)
    current = drive + "\\"
    for part in [p for p in rest.split("\\") if p]:
        current = os.path.join(current, part)
        st = lstat(current)
        if is_link(st.st_file_attributes, st.st_reparse_tag):
            return current
    return None


def is_fixed_drive(path: str) -> bool:
    return _k32.GetDriveTypeW(os.path.splitdrive(path)[0] + "\\") == 3


def volume_available(path: str) -> bool:
    return os.path.exists(os.path.splitdrive(path)[0] + "\\")


def in_use(path: str) -> bool | None:
    """Does a program hold this file open in a way that blocks moving it? None if unknown.

    Asks Windows for permission to delete, then to write, without doing either: a request alone
    changes nothing. The first is refused while another program objects; the second is also refused
    while the file is running as a program or loaded as a library.
    """
    for access in (0x00010000, 0x2):  # DELETE, FILE_WRITE_DATA
        handle = _k32.CreateFileW(extended(path), access, _SHARE_ALL, None, _OPEN_EXISTING,
                                  _OPEN_FLAGS | 0x00100000, None)  # OPEN_NO_RECALL
        if handle != _INVALID_HANDLE:
            _k32.CloseHandle(handle)
        elif ctypes.get_last_error() == 32:  # ERROR_SHARING_VIOLATION
            return True
        elif access == 0x00010000:
            return None
    return False


def show_in_windows_explorer(path: str):
    """Open the containing folder with the file selected. The file itself is not opened."""
    lstat(path)  # raises if it is gone
    _open_in_explorer(path)


def _open_in_explorer(path: str):
    shell = ctypes.windll.shell32
    shell.ILCreateFromPathW.restype = ctypes.c_void_p
    shell.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell.ILFree.argtypes = [ctypes.c_void_p]
    shell.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                                                 wintypes.DWORD]
    item = shell.ILCreateFromPathW(path)
    if not item:
        raise OSError("Windows could not find the folder to open")
    try:
        if shell.SHOpenFolderAndSelectItems(item, 0, None, 0):
            raise OSError("Windows could not open the folder")
    finally:
        shell.ILFree(item)


class _BasicInfo(ctypes.Structure):
    _fields_ = [("Creation", ctypes.c_int64), ("Access", ctypes.c_int64),
                ("Write", ctypes.c_int64), ("Change", ctypes.c_int64),
                ("Attributes", wintypes.DWORD)]


class Held:
    """A file kept open so that no program can write to it, while it can still be moved."""

    def __init__(self, path: str):
        # Read access; others may read or move it but not write. Links not followed, no download.
        self._handle = _k32.CreateFileW(extended(path), 0x80000000, 0x1 | 0x4, None,
                                        _OPEN_EXISTING, 0x00200000 | 0x00100000, None)
        if self._handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())

    def facts(self) -> dict:
        basic, std, fid = _BasicInfo(), _StandardInfo(), _IdInfo()
        for kind, info in ((0, basic), (1, std), (18, fid)):
            if not _k32.GetFileInformationByHandleEx(self._handle, kind, ctypes.byref(info),
                                                     ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
        return {"volume": f"{fid.Volume:016x}", "file_id": bytes(fid.FileId).hex(),
                "size": std.EndOfFile, "mtime_ns": (basic.Write - 116444736000000000) * 100}

    def path(self) -> str:
        """Where the file is now, even if it was moved since it was opened. '' if deleted."""
        name = ctypes.create_unicode_buffer(32768)
        ok = _k32.GetFinalPathNameByHandleW(self._handle, name, 32768, 0)
        return strip_prefix(name.value) if ok else ""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        _k32.CloseHandle(self._handle)


def is_elevated() -> bool:
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def open_recycle_bin():
    """Show the Recycle Bin window."""
    _open_in_explorer("::{645FF040-5081-101B-9F08-00AA002F954E}")


_FOLDERS = {
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "Windows": "F38BF404-1D43-42F2-9305-67DE0B28FC23",
    "Profile": "5E6C858F-0E22-4760-9AFE-EA3317B67173",
    "LocalAppData": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
}


def known_folder(name: str) -> str | None:
    """Ask Windows where a folder really is; it may have been moved into OneDrive."""
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(_FOLDERS[name]).bytes_le)
    out = ctypes.c_wchar_p()
    # KF_FLAG_DONT_VERIFY: report the location without touching it.
    hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0x4000, None,
                                                    ctypes.byref(out))
    try:
        return out.value if hr == 0 else None
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


@contextlib.contextmanager
def thread_intensity(level: str):
    """low = Windows background CPU and disk priority; normal = below normal; high = unchanged."""
    enter, leave = {"low": (0x10000, 0x20000), "normal": (-1, 0), "high": (None, None)}[level]
    thread = _k32.GetCurrentThread()
    if enter is not None:
        _k32.SetThreadPriority(thread, enter)
    try:
        yield
    finally:
        if leave is not None:
            _k32.SetThreadPriority(thread, leave)


def open_for_hashing(path: str):
    """Open for reading only. FILE_FLAG_OPEN_NO_RECALL forbids fetching cloud content."""
    flags = 0x00100000 | 0x08000000  # OPEN_NO_RECALL | SEQUENTIAL_SCAN
    handle = _k32.CreateFileW(extended(path), 0x80000000, _SHARE_ALL, None, _OPEN_EXISTING,
                              flags, None)
    if handle == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb", buffering=0)
