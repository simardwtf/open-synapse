"""Colours, fonts and the Qt style sheet of the Synapse-style look."""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QLabel, QWidget

BG = "#0d0d0d"
PANEL = "#1a1a1a"
RAISED = "#222222"
RAISED_HOVER = "#2a2a2a"
BORDER = "#2c2c2c"
BORDER_STRONG = "#3a3a3a"
GREEN = "#44d62c"
GREEN_DIM = "#2c8f1c"
GREEN_DARK = "#173d11"
TEXT = "#e6e6e6"
MUTED = "#8a8a8a"
FAINT = "#5c5c5c"
DANGER = "#e04040"
WARNING = "#e0a030"

_FAMILY_PREFERENCE = (
    "Rajdhani",
    "Titillium Web",
    "Fira Sans Condensed",
    "Roboto Condensed",
    "Noto Sans",
    "DejaVu Sans",
)


@cache
def ui_family() -> str:
    """The first installed family of the preferred condensed sans stack."""

    families = set(QFontDatabase.families())
    for family in _FAMILY_PREFERENCE:
        if family in families:
            return family
    return QFont().defaultFamily()


def qcolor(value: str, alpha: int | None = None) -> QColor:
    color = QColor(value)
    if alpha is not None:
        color.setAlpha(alpha)
    return color


def font(size: float, weight: QFont.Weight = QFont.Weight.Normal, spacing: float = 0.0) -> QFont:
    result = QFont(ui_family())
    result.setPixelSize(round(size))
    result.setWeight(weight)
    if spacing:
        result.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return result


_ROLES: dict[str, tuple[float, QFont.Weight, float, str]] = {
    "display": (30, QFont.Weight.DemiBold, 1.0, TEXT),
    "title": (20, QFont.Weight.DemiBold, 1.5, TEXT),
    "section": (12, QFont.Weight.DemiBold, 2.0, MUTED),
    "label": (13, QFont.Weight.Medium, 1.0, TEXT),
    "body": (14, QFont.Weight.Normal, 0.2, TEXT),
    "muted": (13, QFont.Weight.Normal, 0.3, MUTED),
    "small": (11, QFont.Weight.Medium, 1.5, MUTED),
    "value": (22, QFont.Weight.DemiBold, 0.5, TEXT),
    "accent": (13, QFont.Weight.DemiBold, 1.5, GREEN),
}


def label(text: str, role: str = "body", parent: QWidget | None = None, *, upper: bool | None = None) -> QLabel:
    """A label styled by role (fonts carry letter spacing, which QSS cannot)."""

    size, weight, spacing, color = _ROLES[role]
    if upper is None:
        upper = role in ("section", "small", "accent", "title")
    widget = QLabel(text.upper() if upper else text, parent)
    widget.setFont(font(size, weight, spacing))
    widget.setStyleSheet(f"color: {color}; background: transparent;")
    widget.setProperty("role", role)
    return widget


@cache
def _chevron_file() -> str:
    """Paint the combo-box chevron once into the user's cache (QSS needs a file URL)."""

    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QPainter, QPen, QPixmap

    directory = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "open-synapse"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "chevron-v1.png"
    if not path.exists():
        pixmap = QPixmap(24, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(GREEN), 3.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawPolyline([QPointF(4, 4), QPointF(12, 12), QPointF(20, 4)])
        painter.end()
        pixmap.save(str(path))
    return path.as_posix()


def style_sheet() -> str:
    arrow = _chevron_file()
    return f"""
* {{
    outline: 0;
}}
QWidget {{
    color: {TEXT};
}}
QMainWindow, QWidget#windowRoot, QDialog {{
    background: {BG};
}}
QWidget#topBar {{
    background: #050505;
    border-bottom: 1px solid {BORDER};
}}
QWidget#deviceRail {{
    background: #111111;
    border-right: 1px solid {BORDER};
}}
QWidget#panel, QFrame#panel {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 4px;
}}
QWidget#raised, QFrame#raised {{
    background: {RAISED};
    border: 1px solid {BORDER};
    border-radius: 4px;
}}
QWidget#transparent, QScrollArea, QScrollArea > QWidget > QWidget#transparent {{
    background: transparent;
    border: 0;
}}
QScrollArea > QWidget#qt_scrollarea_viewport {{
    background: transparent;
}}
QToolTip {{
    background: {RAISED};
    color: {TEXT};
    border: 1px solid {GREEN_DIM};
    padding: 6px 8px;
}}
QPushButton {{
    background: {RAISED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 2px;
    color: {TEXT};
    min-height: 32px;
    padding: 0 16px;
}}
QPushButton:hover {{
    border-color: {GREEN};
    color: #ffffff;
}}
QPushButton:pressed {{
    background: {GREEN_DARK};
}}
QPushButton:checked {{
    border-color: {GREEN};
    color: {GREEN};
}}
QPushButton:disabled {{
    background: #161616;
    border-color: #242424;
    color: {FAINT};
}}
QPushButton[accent="true"] {{
    background: {GREEN};
    border: 1px solid {GREEN};
    color: #050505;
}}
QPushButton[accent="true"]:hover {{
    background: #5ff046;
    border-color: #5ff046;
}}
QPushButton[accent="true"]:disabled {{
    background: {GREEN_DARK};
    border-color: {GREEN_DARK};
    color: #3f6b37;
}}
QPushButton[danger="true"]:hover {{
    border-color: {DANGER};
    color: {DANGER};
}}
QPushButton[flat="true"] {{
    background: transparent;
    border: 1px solid transparent;
    color: {MUTED};
    padding: 0 8px;
}}
QPushButton[flat="true"]:hover {{
    color: {GREEN};
    border-color: transparent;
}}
QPushButton[chip="true"] {{
    background: {RAISED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 2px;
    min-height: 30px;
    padding: 0 12px;
}}
QPushButton[chip="true"]:checked {{
    background: {GREEN_DARK};
    border-color: {GREEN};
    color: #ffffff;
}}
QPushButton[segment="true"] {{
    background: transparent;
    border: 1px solid {BORDER_STRONG};
    border-radius: 0;
    min-height: 30px;
    padding: 0 16px;
    color: {MUTED};
}}
QPushButton[segment="true"]:checked {{
    background: {GREEN};
    border-color: {GREEN};
    color: #050505;
}}
QComboBox, QLineEdit, QSpinBox, QPlainTextEdit {{
    background: #121212;
    border: 1px solid {BORDER_STRONG};
    border-radius: 2px;
    color: {TEXT};
    min-height: 32px;
    padding: 0 10px;
    selection-background-color: {GREEN_DIM};
    selection-color: #ffffff;
}}
QPlainTextEdit {{
    padding: 6px 10px;
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover {{
    border-color: #555555;
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus {{
    border-color: {GREEN};
}}
QComboBox::drop-down {{
    border: 0;
    width: 26px;
}}
QComboBox::down-arrow {{
    image: url("{arrow}");
    width: 12px;
    height: 8px;
    margin-right: 10px;
}}
QComboBox QAbstractItemView {{
    background: {RAISED};
    border: 1px solid {GREEN_DIM};
    color: {TEXT};
    padding: 4px 0;
    selection-background-color: {GREEN_DARK};
    selection-color: #ffffff;
}}
QComboBox QAbstractItemView::item {{
    min-height: 30px;
    padding: 0 10px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    width: 0;
    border: 0;
}}
QCheckBox {{
    spacing: 8px;
    color: {TEXT};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {BORDER_STRONG};
    border-radius: 2px;
    background: #121212;
}}
QCheckBox::indicator:checked {{
    background: {GREEN};
    border-color: {GREEN};
}}
QListWidget, QTableWidget {{
    background: transparent;
    border: 0;
    color: {TEXT};
    gridline-color: {BORDER};
}}
QListWidget::item {{
    border-left: 3px solid transparent;
    padding: 10px 12px;
}}
QListWidget::item:hover {{
    background: #1d1d1d;
}}
QListWidget::item:selected {{
    background: #1f2a1d;
    border-left: 3px solid {GREEN};
    color: #ffffff;
}}
QTableWidget::item {{
    padding: 4px 8px;
    border-bottom: 1px solid {BORDER};
}}
QTableWidget::item:selected {{
    background: #1f2a1d;
    color: #ffffff;
}}
QHeaderView::section {{
    background: {PANEL};
    border: 0;
    border-bottom: 1px solid {BORDER_STRONG};
    color: {MUTED};
    padding: 8px;
}}
QTableCornerButton::section {{
    background: {PANEL};
    border: 0;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #3a3a3a;
    border-radius: 2px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{
    background: {GREEN};
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: #3a3a3a;
    border-radius: 2px;
    min-width: 32px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {GREEN};
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0;
    height: 0;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
}}
QMenu {{
    background: {RAISED};
    border: 1px solid {GREEN_DIM};
    padding: 6px 0;
}}
QMenu::item {{
    padding: 8px 28px 8px 18px;
    color: {TEXT};
}}
QMenu::item:selected {{
    background: {GREEN_DARK};
    color: #ffffff;
}}
QMenu::item:disabled {{
    color: {FAINT};
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER_STRONG};
    margin: 4px 10px;
}}
QInputDialog QLabel, QMessageBox QLabel {{
    color: {TEXT};
}}
"""


__all__ = [
    "BG",
    "BORDER",
    "BORDER_STRONG",
    "DANGER",
    "FAINT",
    "GREEN",
    "GREEN_DARK",
    "GREEN_DIM",
    "MUTED",
    "PANEL",
    "RAISED",
    "RAISED_HOVER",
    "TEXT",
    "WARNING",
    "font",
    "label",
    "qcolor",
    "style_sheet",
    "ui_family",
]
