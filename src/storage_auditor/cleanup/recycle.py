"""The only code in this app that can take a file from its place, one file at a time.

Windows decides by itself to delete for good when a file does not fit the Recycle Bin, and can
report beforehand that it will recycle it. So its word is never enough: the file is held open
during the move, and afterwards must be seen inside the Recycle Bin through that same handle.
"""
import contextlib
import os

import pythoncom
import pywintypes
import win32gui
from win32com.server.policy import DesignatedWrapPolicy
from win32com.shell import shell, shellcon

from .. import winfs

# Silent, undoable, never "connected" files (page.htm with page_files), stop at the first error,
# ask for recycling, and make Windows ask you rather than delete for good.
_FLAGS = (0x0004 | 0x0010 | 0x0040 | 0x0200 | 0x0400 | 0x2000 | 0x4000 | 0x00080000 | 0x00100000)
_WILL_RECYCLE = 0x80
_ABORT = 0x80004004 - 2**32


class NotRecycled(Exception):
    """The file was not moved and is still in its place."""


class Uncertain(Exception):
    """The file is not where it was, and was not seen arriving in the Recycle Bin."""


@contextlib.contextmanager
def apartment():
    """Windows shell calls need this once around them, on the thread that makes them."""
    pythoncom.CoInitialize()
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


class Sink(DesignatedWrapPolicy):
    """Receives Windows' notices about the operation."""
    _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
    _public_methods_ = ["StartOperations", "FinishOperations", "PreRenameItem", "PostRenameItem",
                        "PreMoveItem", "PostMoveItem", "PreCopyItem", "PostCopyItem",
                        "PreDeleteItem", "PostDeleteItem", "PreNewItem", "PostNewItem",
                        "UpdateProgress", "ResetTimer", "PauseTimer", "ResumeTimer"]

    def __init__(self):
        self._wrap_(self)
        self.where = None

    def __getattr__(self, name):
        if name in self._public_methods_:
            return lambda *_: None
        raise AttributeError(name)

    def PreDeleteItem(self, flags, item):
        return 0 if flags & _WILL_RECYCLE else _ABORT

    def PostDeleteItem(self, flags, item, result, new_item):
        if new_item is not None:
            self.where = new_item.GetDisplayName(shellcon.SHGDN_FORPARSING)


def _ask_windows(path: str) -> str | None:
    """Ask for one file to be recycled. Returns where Windows says it went, if anywhere."""
    operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL,
                                           shell.IID_IFileOperation)
    operation.SetOperationFlags(_FLAGS)
    sink = Sink()
    cookie = operation.Advise(pythoncom.WrapObject(sink, shell.IID_IFileOperationProgressSink))
    try:
        operation.DeleteItem(shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem))
        operation.PerformOperations()
    except pywintypes.com_error:
        pass  # what really happened is judged from the file itself
    finally:
        operation.Unadvise(cookie)
    return sink.where


def recycle(path: str, expected: dict | None = None) -> str:
    """Move one file to the Recycle Bin and return its place there.

    expected: volume, file_id, size and mtime_ns the file must still have.
    """
    try:
        held = winfs.Held(path)
    except OSError as e:
        raise NotRecycled("It is in use by a program." if e.winerror == 32
                          else f"Windows would not open it: {e.strerror}.") from e
    with held:
        # Nothing can write to the file while it is held, so this is still true during the move.
        if expected and held.facts() != {k: expected[k] for k in held.facts()}:
            raise NotRecycled("It changed at the last moment.")
        if os.path.normcase(held.path()) != os.path.normcase(path):
            raise NotRecycled("Windows now finds it under another path.")
        where = _ask_windows(path)
        now = held.path()
    if where and in_bin(now) and os.path.normcase(now) == os.path.normcase(where):
        return where
    # If Windows did recycle something, but not the held file, that is no ordinary refusal.
    if not where and os.path.normcase(now) == os.path.normcase(path) and os.path.lexists(path):
        raise NotRecycled("Windows did not move it to the Recycle Bin.")
    raise Uncertain(f"{path} left its folder but was not seen arriving in the Recycle Bin. "
                    "Look in the Recycle Bin now, before emptying it.")


def in_bin(path: str) -> bool:
    return os.path.splitdrive(path)[1].lower().startswith("\\$recycle.bin\\")


def restore(where: str, original: str):
    """Undo one recycling the way Explorer's Restore does. Used for the trial file and in tests."""
    if os.path.lexists(original):
        raise FileExistsError(f"{original} already exists")
    place = shell.SHGetSpecialFolderLocation(0, shellcon.CSIDL_BITBUCKET)
    folder = shell.SHGetDesktopFolder().BindToObject(place, None, shell.IID_IShellFolder)
    for item in folder.EnumObjects(0, shellcon.SHCONTF_FOLDERS | shellcon.SHCONTF_NONFOLDERS
                                   | shellcon.SHCONTF_INCLUDEHIDDEN):
        raw = folder.GetDisplayNameOf(item, shellcon.SHGDN_FORPARSING)
        if os.path.normcase(raw) != os.path.normcase(where):
            continue
        _, menu = folder.GetUIObjectOf(0, [item], shell.IID_IContextMenu, 0)
        handle = win32gui.CreatePopupMenu()
        try:
            menu.QueryContextMenu(handle, 0, 1, 0x7FFF, 0)
            menu.InvokeCommand((0x400, 0, "undelete", None, None, 0, 0, None))
        finally:
            win32gui.DestroyMenu(handle)
        if not os.path.lexists(original):
            raise OSError(f"Windows did not restore {original}")
        return
    raise FileNotFoundError(f"{where} is not in the Recycle Bin")
