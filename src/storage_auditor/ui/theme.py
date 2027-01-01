"""Colours and styling, in matching light and dark sets."""
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPen, QPixmap


@dataclass(frozen=True)
class Theme:
    dark: bool
    ground: str
    surface: str
    ink: str
    muted: str
    line: str
    accent: str
    on_accent: str
    selected: str
    track: str
    unseen: str
    bar: str
    series: tuple
    levels: dict


_LIGHT = Theme(
    False, "#e9eef0", "#ffffff", "#172226", "#54646b", "#cfd9dd", "#17566b", "#ffffff", "#d5e6ec",
    "#e4eaed", "#aab8be", "#257de0",
    ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"),
    {"high": "#00713f", "review": "#9a5a00", "protected": "#3d5a80", "unknown": "#5f6b70"})
_DARK = Theme(
    True, "#13181b", "#1d2327", "#e6ecee", "#9dabb1", "#343e44", "#7cc0d4", "#0d2129", "#274350",
    "#2b3338", "#5c6a71", "#338ced",
    ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23"),
    {"high": "#4cc38a", "review": "#f0b04f", "protected": "#8fb3dd", "unknown": "#9dabb1"})

GROUP_ORDER = ("Windows", "Programs", "Program data", "Games", "Your files",
               "Caches and temporary")
LEVEL_NAMES = {"high": "High confidence", "review": "Review required", "protected": "Protected",
               "unknown": "Unknown"}


def current() -> Theme:
    scheme = QGuiApplication.styleHints().colorScheme()
    return _DARK if scheme == Qt.ColorScheme.Dark else _LIGHT


def font(size: float, weight=QFont.Weight.Normal, display=False) -> QFont:
    f = QFont()
    f.setFamilies(["Segoe UI Variable Display" if display else "Segoe UI Variable Text",
                   "Segoe UI"])
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


def level_icon(level: str) -> QIcon:
    """Each safety level has its own shape as well as its own colour."""
    t = current()
    pix = QPixmap(32, 32)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    colour = QColor(t.levels[level])
    p.setPen(QPen(colour, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    if level == "high":
        p.drawPolyline([QPointF(3, 8.5), QPointF(6.5, 12), QPointF(13, 4.5)])
    elif level == "review":
        p.drawEllipse(QPointF(7, 7), 4, 4)
        p.drawLine(QPointF(10, 10), QPointF(13.5, 13.5))
    elif level == "protected":
        p.drawArc(QRectF(5, 2.5, 6, 8), 0, 180 * 16)
        p.fillRect(QRectF(3.5, 7, 9, 6.5), colour)
    else:
        p.setFont(font(9, QFont.Weight.Bold))
        p.drawText(QRectF(0, 0, 16, 16), Qt.AlignmentFlag.AlignCenter, "?")
    p.end()
    return QIcon(pix)


def stylesheet(t: Theme) -> str:
    return f"""
    QWidget {{ color: {t.ink}; }}
    QMainWindow, #page, QStackedWidget, QScrollArea, #scrolled {{ background: {t.ground};
        border: none; }}
    #sidebar {{ background: {t.surface}; border-right: 1px solid {t.line}; }}
    #panel {{ background: {t.surface}; border: 1px solid {t.line}; border-radius: 6px; }}
    #muted {{ color: {t.muted}; }}
    QDialog, QMessageBox {{ background: {t.ground}; }}
    QListWidget {{ background: {t.surface}; border: 1px solid {t.line}; border-radius: 4px; }}
    #queue {{ background: {t.surface}; border: 2px solid {t.accent}; border-radius: 6px; }}
    #queue[dropping="true"] {{ background: {t.selected}; border: 2px dashed {t.accent}; }}
    #notice {{ background: {t.selected}; border-radius: 4px; padding: 10px 12px; }}
    #nav {{ text-align: left; padding: 9px 14px; border: none; border-radius: 4px;
        background: transparent; }}
    #nav:hover {{ background: {t.ground}; }}
    #nav:checked {{ background: {t.selected}; font-weight: 600; }}
    QPushButton {{ background: {t.surface}; border: 1px solid {t.line}; border-radius: 4px;
        padding: 6px 14px; }}
    QPushButton:hover {{ border-color: {t.accent}; }}
    QPushButton:disabled {{ color: {t.muted}; background: {t.ground}; }}
    QPushButton:checked {{ background: {t.selected}; border-color: {t.accent}; }}
    QPushButton#primary {{ background: {t.accent}; color: {t.on_accent};
        border-color: {t.accent}; }}
    QPushButton#primary:disabled {{ background: {t.ground}; color: {t.muted};
        border-color: {t.line}; }}
    QPushButton:focus, QLineEdit:focus, QComboBox:focus, QTableView:focus, QTreeView:focus {{
        border: 2px solid {t.accent}; }}
    QLineEdit, QComboBox {{ background: {t.surface}; border: 1px solid {t.line};
        border-radius: 4px; padding: 6px 8px; min-height: 18px; }}
    QComboBox QAbstractItemView {{ background: {t.surface}; color: {t.ink};
        selection-background-color: {t.selected}; selection-color: {t.ink}; }}
    QTableView, QTreeView {{ background: {t.surface}; alternate-background-color: {t.surface};
        border: 1px solid {t.line}; border-radius: 4px; gridline-color: {t.line};
        selection-background-color: {t.selected}; selection-color: {t.ink}; outline: none; }}
    QTableView::item, QTreeView::item {{ padding: 4px 6px; }}
    QTreeView::item:selected, QTableView::item:selected {{ background: {t.selected};
        color: {t.ink}; }}
    QHeaderView {{ background: {t.surface}; }}
    QHeaderView::section {{ background: {t.surface}; color: {t.muted}; border: none;
        border-bottom: 1px solid {t.line}; padding: 6px 20px 6px 6px; }}
    QTreeView QHeaderView::section {{ padding-right: 6px; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox::down-arrow {{ image: none; }}
    QTableCornerButton::section {{ background: {t.surface}; border: none; }}
    QTabWidget::pane {{ border: none; }}
    QTabBar::tab {{ background: transparent; color: {t.muted}; padding: 8px 14px;
        border-bottom: 2px solid transparent; }}
    QTabBar::tab:selected {{ color: {t.ink}; border-bottom: 2px solid {t.accent}; }}
    QTabBar::tab:focus {{ background: {t.selected}; }}
    QProgressBar {{ background: {t.track}; border: none; border-radius: 3px; max-height: 6px; }}
    QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}
    QSplitter::handle {{ background: {t.ground}; }}
    QToolTip {{ background: {t.surface}; color: {t.ink}; border: 1px solid {t.line};
        padding: 6px; }}
    """
