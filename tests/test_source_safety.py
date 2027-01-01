"""Only one small module may recycle a file, and nothing may delete, move or upload one."""
import ast
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "storage_auditor"
FORBIDDEN_CALLS = {
    "remove", "unlink", "rmdir", "removedirs", "rmtree", "rename", "renames", "replace_file",
    "move", "truncate", "system", "popen", "startfile", "chmod", "link", "symlink",
    "DeleteFileW", "RemoveDirectoryW", "MoveFileW", "MoveFileExW", "SHFileOperationW",
    "ShellExecuteW", "send2trash", "SHFileOperation", "SHEmptyRecycleBin", "SHEmptyRecycleBinW",
    "MoveItem", "MoveItems", "DeleteItems", "RenameItem", "SetFileInformationByHandle",
    "SetFileAttributesW", "CreateKey", "CreateKeyEx", "SetValue", "SetValueEx", "DeleteKey",
    "DeleteKeyEx", "DeleteValue",
}
# Allowed in one file each, and nowhere else.
ONLY_IN = {
    "DeleteItem": "recycle.py", "PerformOperations": "recycle.py", "InvokeCommand": "recycle.py",
    "CLSID_FileOperation": "recycle.py", "IID_IFileOperation": "recycle.py", "undelete": "recycle.py",
    "winreg": "bin.py", "win32com.shell": "recycle.py",
    "win32com.server.policy": "recycle.py", "pythoncom": "recycle.py",
}
FORBIDDEN_IMPORTS = {
    "shutil", "subprocess", "socket", "urllib", "http", "requests", "httpx", "ftplib",
    "smtplib", "send2trash",
}


def test_no_deletion_network_registry_or_shell_code():
    problems = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            where = f"{path.name}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_CALLS:
                problems.append(f"{where} {node.attr}")
            if isinstance(node, ast.Constant) and node.value in FORBIDDEN_CALLS:
                problems.append(f"{where} string {node.value}")
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
                problems += [f"{where} {a.name}" for a in node.names if a.name in FORBIDDEN_CALLS]
            problems += [f"{where} import {m}" for m in mods if m.split(".")[0] in FORBIDDEN_IMPORTS]
            names = mods + [getattr(node, "attr", None), getattr(node, "value", None)]
            problems += [f"{where} {n}" for n in names
                         if isinstance(n, str) and ONLY_IN.get(n, path.name) != path.name]
    assert not problems


def _importers(name):
    found = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (
                    f"cleanup.{name}" in (node.module or "")
                    or (node.module in (None, "cleanup") or node.module.endswith(".cleanup"))
                    and any(a.name == name for a in node.names)):
                found.add(path.relative_to(SRC).as_posix())
    return found


def test_cleanup_has_a_single_way_in():
    assert _importers("recycle") == {"cleanup/gate.py", "cleanup/run.py"}
    assert _importers("run") == {"ui/runner.py", "ui/desk.py"}
