"""Start the desktop window."""
import sqlite3
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from ..lock import hold
from ..policy import PolicyError, load_policy
from .window import MainWindow


def _report_errors(data: Path):
    """The launcher has no console, so write unexpected errors down and say so once."""
    told = []

    def hook(kind, error, trace):
        with open(data / "errors.log", "a", encoding="utf-8", errors="replace") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S\n")
                    + "".join(traceback.format_exception(kind, error, trace)) + "\n")
        if not told:
            told.append(True)
            box = QMessageBox(QMessageBox.Icon.Warning, "PC Storage Auditor",
                              f"Something went wrong: {error}\n\nDetails are in "
                              f"{data / 'errors.log'}. Close the app and open it again.")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.exec()

    sys.excepthook = hook


def run(data: Path) -> int:
    app = QApplication(sys.argv[:1])
    app.setApplicationName("PC Storage Auditor")
    app.setStyle("Fusion")
    lock = hold(data)  # kept until the window closes
    if lock is None:
        QMessageBox.information(None, "PC Storage Auditor", "The app is already open, or one of its commands is "
                                "running.")
        return 1
    _report_errors(data)
    try:
        policy = load_policy(data / "settings.json")
    except (PolicyError, ValueError) as e:
        QMessageBox.critical(None, "PC Storage Auditor", f"The settings file can't be used.\n\n{e}")
        return 2
    try:
        window = MainWindow(str(data / "audit.db"), policy)
    except sqlite3.DatabaseError as e:
        QMessageBox.critical(None, "PC Storage Auditor",
                             f"The app's own database can't be used ({e}). Your files are not "
                             f"affected.\n\nRename {data / 'audit.db'} and start again. You would "
                             "then need to scan again and repeat your decisions.")
        return 2
    window.show()
    return app.exec()
