"""Reusable custom-painted widgets for the Synapse-style look."""

from __future__ import annotations

import colorsys
from collections.abc import Callable, Sequence

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import art, theme
from .layouts import chord_text
from .lighting_model import RGB, hex_color, parse_hex


def button(
    text: str,
    parent: QWidget | None = None,
    *,
    accent: bool = False,
    danger: bool = False,
    flat: bool = False,
    name: str | None = None,
    on_click: Callable[[], None] | None = None,
) -> QPushButton:
    widget = QPushButton(text.upper(), parent)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if accent:
        widget.setProperty("accent", True)
    if danger:
        widget.setProperty("danger", True)
    if flat:
        widget.setProperty("flat", True)
    if name:
        widget.setObjectName(name)
    if on_click is not None:
        widget.clicked.connect(lambda _checked=False: on_click())
    widget.setFont(theme.font(13, QFont.Weight.DemiBold, 1.2))
    return widget


def panel(parent: QWidget | None = None, name: str = "panel") -> QFrame:
    frame = QFrame(parent)
    frame.setObjectName(name)
    return frame


def hbox(parent: QWidget | None = None, *, margins: tuple[int, int, int, int] = (0, 0, 0, 0), spacing: int = 8) -> QHBoxLayout:
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def vbox(parent: QWidget | None = None, *, margins: tuple[int, int, int, int] = (0, 0, 0, 0), spacing: int = 8) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def transparent(parent: QWidget | None = None) -> QWidget:
    widget = QWidget(parent)
    widget.setObjectName("transparent")
    return widget


# --------------------------------------------------------------------------
# Slider with value bubble
# --------------------------------------------------------------------------


class NeonSlider(QWidget):
    """Flat green slider; optional value bubble above the handle."""

    valueChanged = Signal(int)
    sliderReleased = Signal()

    def __init__(
        self,
        minimum: int,
        maximum: int,
        value: int,
        parent: QWidget | None = None,
        *,
        suffix: str = "",
        step: int = 1,
        bubble: bool = True,
        formatter: Callable[[int], str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._minimum = minimum
        self._maximum = max(minimum, maximum)
        self._value = max(minimum, min(self._maximum, value))
        self._step = max(1, step)
        self._suffix = suffix
        self._bubble = bubble
        self._formatter = formatter
        self._dragging = False
        self._hover = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(48 if bubble else 26)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(240, 48 if self._bubble else 26)

    def value(self) -> int:
        return self._value

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def setRange(self, minimum: int, maximum: int) -> None:
        self._minimum, self._maximum = minimum, max(minimum, maximum)
        self.setValue(self._value)
        self.update()

    def setValue(self, value: int) -> None:
        value = max(self._minimum, min(self._maximum, int(value)))
        if self._step > 1 and value not in (self._minimum, self._maximum):
            value = self._minimum + round((value - self._minimum) / self._step) * self._step
            value = max(self._minimum, min(self._maximum, value))
        if value == self._value:
            return
        self._value = value
        self.update()
        self.valueChanged.emit(value)

    def text(self) -> str:
        if self._formatter is not None:
            return self._formatter(self._value)
        return f"{self._value:,}{self._suffix}"

    def _track(self) -> QRectF:
        top = self.height() - 14 if self._bubble else self.height() / 2 - 2
        return QRectF(10, top, max(1.0, self.width() - 20), 4)

    def _x_for(self, value: int) -> float:
        track = self._track()
        span = self._maximum - self._minimum
        ratio = 0.0 if span == 0 else (value - self._minimum) / span
        return track.left() + ratio * track.width()

    def _value_at(self, x: float) -> int:
        track = self._track()
        ratio = (x - track.left()) / track.width()
        ratio = max(0.0, min(1.0, ratio))
        return round(self._minimum + ratio * (self._maximum - self._minimum))

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self._track()
        enabled = self.isEnabled()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2e2e2e"))
        painter.drawRoundedRect(track, 2, 2)
        x = self._x_for(self._value)
        filled = QRectF(track.left(), track.top(), x - track.left(), track.height())
        green = QColor(theme.GREEN if enabled else theme.FAINT)
        painter.setBrush(green)
        painter.drawRoundedRect(filled, 2, 2)
        center = QPointF(x, track.center().y())
        if enabled and (self._hover or self._dragging or self.hasFocus()):
            art.glow(painter, center, 16, green, 120)
        painter.setBrush(QColor("#f2f2f2"))
        painter.setPen(QPen(green, 2.5))
        painter.drawEllipse(center, 7, 7)
        if self._bubble:
            text = self.text()
            metrics = QFontMetricsF(theme.font(12, QFont.Weight.DemiBold))
            width = metrics.horizontalAdvance(text) + 14
            bubble = QRectF(x - width / 2, 2, width, 20)
            if bubble.left() < 0:
                bubble.moveLeft(0)
            if bubble.right() > self.width():
                bubble.moveRight(self.width())
            painter.setPen(QPen(QColor(theme.GREEN_DIM if enabled else theme.BORDER), 1))
            painter.setBrush(QColor("#161616"))
            painter.drawRoundedRect(bubble, 2, 2)
            pointer = QPainterPath()
            pointer.moveTo(x - 4, bubble.bottom())
            pointer.lineTo(x + 4, bubble.bottom())
            pointer.lineTo(x, bubble.bottom() + 4)
            pointer.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.GREEN_DIM if enabled else theme.BORDER))
            painter.drawPath(pointer)
            painter.setPen(QColor(theme.TEXT if enabled else theme.FAINT))
            painter.setFont(theme.font(12, QFont.Weight.DemiBold))
            painter.drawText(bubble, Qt.AlignmentFlag.AlignCenter, text)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.setValue(self._value_at(event.position().x()))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self.setValue(self._value_at(event.position().x()))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.update()
            self.sliderReleased.emit()

    def enterEvent(self, _event: object) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event: object) -> None:
        self._hover = False
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        big = max(self._step, (self._maximum - self._minimum) // 10)
        moves = {
            Qt.Key.Key_Left: -self._step,
            Qt.Key.Key_Down: -self._step,
            Qt.Key.Key_Right: self._step,
            Qt.Key.Key_Up: self._step,
            Qt.Key.Key_PageDown: -big,
            Qt.Key.Key_PageUp: big,
        }
        key = Qt.Key(event.key())
        if key in moves:
            self.setValue(self._value + moves[key])
            self.sliderReleased.emit()
        elif key == Qt.Key.Key_Home:
            self.setValue(self._minimum)
            self.sliderReleased.emit()
        elif key == Qt.Key.Key_End:
            self.setValue(self._maximum)
            self.sliderReleased.emit()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event: object) -> None:
        delta = event.angleDelta().y()  # type: ignore[attr-defined]
        if delta:
            self.setValue(self._value + (self._step if delta > 0 else -self._step))
            self.sliderReleased.emit()


# --------------------------------------------------------------------------
# Toggle switch
# --------------------------------------------------------------------------


class ToggleSwitch(QAbstractButton):
    """Neon-green pill switch."""

    def __init__(self, parent: QWidget | None = None, checked: bool = False) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(44, 22)
        self._position = 1.0 if checked else 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(140)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._set_position)
        self.toggled.connect(self._animate)

    def _set_position(self, value: float) -> None:
        self._position = float(value)
        self.update()

    def _animate(self, checked: bool) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._position)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        on = QColor(theme.GREEN if self.isEnabled() else theme.GREEN_DARK)
        off = QColor("#333333")
        mix = QColor(
            round(off.red() + (on.red() - off.red()) * self._position),
            round(off.green() + (on.green() - off.green()) * self._position),
            round(off.blue() + (on.blue() - off.blue()) * self._position),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(mix)
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        radius = rect.height() / 2 - 3
        x = rect.left() + 3 + radius + (rect.width() - 6 - 2 * radius) * self._position
        painter.setBrush(QColor("#0d0d0d") if self._position > 0.5 else QColor("#bdbdbd"))
        painter.drawEllipse(QPointF(x, rect.center().y()), radius, radius)

    def sizeHint(self) -> QSize:
        return QSize(44, 22)


# --------------------------------------------------------------------------
# Tab strip with animated underline
# --------------------------------------------------------------------------


class TabStrip(QWidget):
    """Uppercase text tabs with a sliding green underline."""

    currentChanged = Signal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        size: int = 14,
        spacing: int = 36,
        height: int = 44,
        separators: bool = False,
    ) -> None:
        super().__init__(parent)
        self._tabs: list[str] = []
        self._current = -1
        self._hover = -1
        self._font = theme.font(size, QFont.Weight.DemiBold, 2.0)
        self._spacing = spacing
        self._separators = separators
        self._underline = QRectF()
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(220)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._set_underline)
        self.setMouseTracking(True)
        self.setFixedHeight(height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def setTabs(self, tabs: Sequence[str]) -> None:
        self._tabs = [tab.upper() for tab in tabs]
        self._current = 0 if self._tabs else -1
        self._underline = self._tab_rect(self._current) if self._tabs else QRectF()
        self.updateGeometry()
        self.update()

    def count(self) -> int:
        return len(self._tabs)

    def tabText(self, index: int) -> str:
        return self._tabs[index]

    def currentIndex(self) -> int:
        return self._current

    def currentText(self) -> str:
        return self._tabs[self._current] if 0 <= self._current < len(self._tabs) else ""

    def setCurrentText(self, text: str) -> None:
        if text.upper() in self._tabs:
            self.setCurrentIndex(self._tabs.index(text.upper()))

    def setCurrentIndex(self, index: int) -> None:
        if not 0 <= index < len(self._tabs) or index == self._current:
            return
        self._current = index
        self._animation.stop()
        self._animation.setStartValue(self._underline)
        self._animation.setEndValue(self._tab_rect(index))
        self._animation.start()
        self.update()
        self.currentChanged.emit(index)

    def _set_underline(self, value: QRectF) -> None:
        self._underline = value
        self.update()

    def _tab_rect(self, index: int) -> QRectF:
        metrics = QFontMetricsF(self._font)
        x = 0.0
        for position, tab in enumerate(self._tabs):
            width = metrics.horizontalAdvance(tab)
            if position == index:
                return QRectF(x, self.height() - 3, width, 3)
            x += width + self._spacing
        return QRectF()

    def sizeHint(self) -> QSize:
        metrics = QFontMetricsF(self._font)
        width = sum(metrics.horizontalAdvance(tab) for tab in self._tabs) + self._spacing * max(0, len(self._tabs) - 1)
        return QSize(int(width) + 4, self.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _index_at(self, x: float) -> int:
        metrics = QFontMetricsF(self._font)
        position = 0.0
        for index, tab in enumerate(self._tabs):
            width = metrics.horizontalAdvance(tab)
            if position - self._spacing / 2 <= x <= position + width + self._spacing / 2:
                return index
            position += width + self._spacing
        return -1

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        if self._animation.state() != QVariantAnimation.State.Running:
            self._underline = self._tab_rect(self._current)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self._font)
        metrics = QFontMetricsF(self._font)
        x = 0.0
        for index, tab in enumerate(self._tabs):
            width = metrics.horizontalAdvance(tab)
            if index == self._current:
                color = QColor("#ffffff")
            elif index == self._hover:
                color = QColor(theme.GREEN)
            else:
                color = QColor(theme.MUTED)
            painter.setPen(color)
            painter.drawText(QRectF(x, 0, width + 4, self.height() - 3), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, tab)
            if self._separators and index < len(self._tabs) - 1:
                painter.setPen(QColor("#3a3a3a"))
                sx = x + width + self._spacing / 2
                painter.drawLine(QPointF(sx, self.height() * 0.32), QPointF(sx, self.height() * 0.62))
            x += width + self._spacing
        if not self._underline.isNull():
            art.glow(painter, self._underline.center(), self._underline.width() * 0.6, QColor(theme.GREEN), 45)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.GREEN))
            painter.drawRect(self._underline)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._index_at(event.position().x())
        if index != self._hover:
            self._hover = index
            self.update()

    def leaveEvent(self, _event: object) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self._index_at(event.position().x())
        if index >= 0:
            self.setCurrentIndex(index)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Right:
            self.setCurrentIndex(min(len(self._tabs) - 1, self._current + 1))
        elif event.key() == Qt.Key.Key_Left:
            self.setCurrentIndex(max(0, self._current - 1))
        else:
            super().keyPressEvent(event)


# --------------------------------------------------------------------------
# Segmented control
# --------------------------------------------------------------------------


class Segmented(QWidget):
    """Exclusive row of segment buttons; emits the selected key."""

    changed = Signal(str)

    def __init__(self, items: Sequence[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        layout = hbox(self, spacing=0)
        for key, text in items:
            segment = QPushButton(text.upper(), self)
            segment.setCheckable(True)
            segment.setProperty("segment", True)
            segment.setCursor(Qt.CursorShape.PointingHandCursor)
            segment.setFont(theme.font(12, QFont.Weight.DemiBold, 1.5))
            segment.setObjectName(f"segment_{key}")
            self._group.addButton(segment)
            self._buttons[key] = segment
            segment.clicked.connect(lambda _checked=False, item=key: self.changed.emit(item))
            layout.addWidget(segment)
        if items:
            self._buttons[items[0][0]].setChecked(True)

    def current(self) -> str:
        for key, segment in self._buttons.items():
            if segment.isChecked():
                return key
        return ""

    def setCurrent(self, key: str) -> None:
        if key in self._buttons:
            self._buttons[key].setChecked(True)

    def button(self, key: str) -> QPushButton:
        return self._buttons[key]


# --------------------------------------------------------------------------
# Icon button / status LED
# --------------------------------------------------------------------------


class IconButton(QAbstractButton):
    def __init__(self, icon: str, parent: QWidget | None = None, *, size: int = 32, tooltip: str = "", danger_hover: bool = False) -> None:
        super().__init__(parent)
        self._icon = icon
        self._hover = False
        self._danger_hover = danger_hover
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip or icon)

    def enterEvent(self, _event: object) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event: object) -> None:
        self._hover = False
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._hover and self._danger_hover:
            painter.fillRect(self.rect(), QColor(theme.DANGER))
        color = QColor("#ffffff") if self._hover and self._danger_hover else QColor(theme.GREEN if self._hover else theme.MUTED)
        if self.isDown():
            color = QColor("#ffffff")
        inset = self.width() * 0.3
        art.draw_icon(painter, QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), self._icon, color)


class StatusLed(QWidget):
    """Small glowing LED with a caption."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(theme.FAINT)
        self._text = "CONNECTING"
        self.setFixedHeight(28)
        self.setMinimumWidth(110)

    def setState(self, color: str, text: str, tooltip: str) -> None:
        self._color = QColor(color)
        self._text = text.upper()
        self.setToolTip(tooltip)
        self.update()

    def text(self) -> str:
        return self._text

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(8, self.height() / 2)
        art.glow(painter, center, 9, self._color, 140)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(center, 3.5, 3.5)
        painter.setPen(QColor(theme.MUTED))
        painter.setFont(theme.font(11, QFont.Weight.DemiBold, 1.5))
        painter.drawText(QRectF(20, 0, self.width() - 20, self.height()), Qt.AlignmentFlag.AlignVCenter, self._text)


# --------------------------------------------------------------------------
# Colour swatch + HSV picker popup
# --------------------------------------------------------------------------


class _SVArea(QWidget):
    changed = Signal(float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hue = 0.33
        self.sat = 1.0
        self.val = 1.0
        self.setFixedSize(220, 160)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        horizontal = QLinearGradient(rect.topLeft(), rect.topRight())
        horizontal.setColorAt(0, QColor("#ffffff"))
        horizontal.setColorAt(1, QColor.fromHsvF(self.hue, 1.0, 1.0))
        painter.fillRect(rect, QBrush(horizontal))
        vertical = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        vertical.setColorAt(0, QColor(0, 0, 0, 0))
        vertical.setColorAt(1, QColor(0, 0, 0, 255))
        painter.fillRect(rect, QBrush(vertical))
        point = QPointF(self.sat * rect.width(), (1 - self.val) * rect.height())
        painter.setPen(QPen(QColor("#ffffff"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(point, 6, 6)
        painter.setPen(QPen(QColor("#000000"), 1))
        painter.drawEllipse(point, 7.5, 7.5)

    def _pick(self, event: QMouseEvent) -> None:
        x = max(0.0, min(1.0, event.position().x() / self.width()))
        y = max(0.0, min(1.0, event.position().y() / self.height()))
        self.sat, self.val = x, 1 - y
        self.update()
        self.changed.emit(self.sat, self.val)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._pick(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._pick(event)


class _HueBar(QWidget):
    changed = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hue = 0.33
        self.setFixedSize(18, 160)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        rect = QRectF(self.rect())
        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        for index in range(7):
            gradient.setColorAt(index / 6, QColor.fromHsvF((index / 6) % 1.0, 1.0, 1.0))
        painter.fillRect(rect, QBrush(gradient))
        y = self.hue * rect.height()
        painter.setPen(QPen(QColor("#ffffff"), 2))
        painter.drawRect(QRectF(1, y - 3, rect.width() - 2, 6))

    def _pick(self, event: QMouseEvent) -> None:
        self.hue = max(0.0, min(0.999, event.position().y() / self.height()))
        self.update()
        self.changed.emit(self.hue)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._pick(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._pick(event)


PRESET_COLORS: tuple[RGB, ...] = (
    (68, 214, 44),
    (255, 0, 0),
    (255, 120, 0),
    (255, 230, 0),
    (0, 255, 200),
    (0, 140, 255),
    (40, 40, 255),
    (170, 0, 255),
    (255, 0, 160),
    (255, 255, 255),
)


class ColorPicker(QFrame):
    """HSV picker with hex field and RGB sliders; emits colours live."""

    colorChanged = Signal(object)

    def __init__(self, color: RGB, parent: QWidget | None = None, *, popup: bool = True) -> None:
        super().__init__(parent)
        if popup:
            self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("colorPicker")
        self.setStyleSheet(
            f"QFrame#colorPicker {{ background: {theme.RAISED}; border: 1px solid {theme.GREEN_DIM}; }}"
        )
        self._color: RGB = color
        self._updating = False
        layout = vbox(self, margins=(16, 14, 16, 16), spacing=12)
        layout.addWidget(theme.label("Colour", "section", self))
        top = hbox(spacing=10)
        self._sv = _SVArea(self)
        self._hue = _HueBar(self)
        top.addWidget(self._sv)
        top.addWidget(self._hue)
        side = vbox(spacing=8)
        self._preview = QLabel(self)
        self._preview.setFixedSize(64, 40)
        side.addWidget(self._preview)
        side.addWidget(theme.label("Hex", "small", self))
        self._hex = QLineEdit(self)
        self._hex.setObjectName("hexField")
        self._hex.setFixedWidth(96)
        self._hex.setMaxLength(7)
        side.addWidget(self._hex)
        side.addStretch()
        top.addLayout(side)
        layout.addLayout(top)
        self._channels: list[tuple[NeonSlider, QSpinBox]] = []
        for name in ("R", "G", "B"):
            row = hbox(spacing=10)
            tag = theme.label(name, "small", self)
            tag.setFixedWidth(14)
            slider = NeonSlider(0, 255, 0, self, bubble=False)
            spin = QSpinBox(self)
            spin.setRange(0, 255)
            spin.setFixedWidth(64)
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(tag)
            row.addWidget(slider, 1)
            row.addWidget(spin)
            layout.addLayout(row)
            slider.valueChanged.connect(self._from_channels)
            spin.valueChanged.connect(lambda value, target=slider: target.setValue(value))
            self._channels.append((slider, spin))
        presets = hbox(spacing=6)
        for preset in PRESET_COLORS:
            swatch = ColorSwatch(preset, self, size=22, picker=False)
            swatch.clicked.connect(lambda _checked=False, value=preset: self.setColor(value, emit=True))
            presets.addWidget(swatch)
        presets.addStretch()
        layout.addLayout(presets)
        self._sv.changed.connect(lambda _s, _v: self._from_hsv())
        self._hue.changed.connect(lambda hue: self._from_hsv())
        self._hex.editingFinished.connect(self._from_hex)
        self.setColor(color, emit=False)

    def color(self) -> RGB:
        return self._color

    def setColor(self, color: RGB, *, emit: bool) -> None:
        self._color = (int(color[0]), int(color[1]), int(color[2]))
        hue, sat, val = colorsys.rgb_to_hsv(*(channel / 255 for channel in self._color))
        self._updating = True
        if sat > 0 and val > 0:
            self._sv.hue = self._hue.hue = hue
        self._sv.sat, self._sv.val = sat, val
        self._sv.update()
        self._hue.update()
        for (slider, spin), channel in zip(self._channels, self._color):
            slider.setValue(channel)
            spin.setValue(channel)
        self._hex.setText(hex_color(self._color))
        self._preview.setStyleSheet(
            f"background: {hex_color(self._color)}; border: 1px solid {theme.BORDER_STRONG}; border-radius: 2px;"
        )
        self._updating = False
        if emit:
            self.colorChanged.emit(self._color)

    def _from_hsv(self) -> None:
        if self._updating:
            return
        self._sv.hue = self._hue.hue
        red, green, blue = colorsys.hsv_to_rgb(self._hue.hue, self._sv.sat, self._sv.val)
        self.setColor((round(red * 255), round(green * 255), round(blue * 255)), emit=True)

    def _from_channels(self, _value: int) -> None:
        if self._updating:
            return
        self.setColor(tuple(slider.value() for slider, _ in self._channels), emit=True)  # type: ignore[arg-type]

    def _from_hex(self) -> None:
        parsed = parse_hex(self._hex.text())
        if parsed is None:
            self._hex.setText(hex_color(self._color))
        else:
            self.setColor(parsed, emit=True)


class ColorSwatch(QAbstractButton):
    """Colour chip; opens a :class:`ColorPicker` popup when clicked."""

    colorChanged = Signal(object)

    def __init__(self, color: RGB, parent: QWidget | None = None, *, size: int = 34, picker: bool = True, caption: str = "") -> None:
        super().__init__(parent)
        self._color: RGB = color
        self._hover = False
        self._picker_enabled = picker
        self._picker: ColorPicker | None = None
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(caption or hex_color(color))
        self.setAccessibleName(caption or "Colour")
        if picker:
            self.clicked.connect(self.open_picker)

    def color(self) -> RGB:
        return self._color

    def setColor(self, color: RGB, *, emit: bool = False) -> None:
        self._color = color
        self.setToolTip(hex_color(color))
        self.update()
        if emit:
            self.colorChanged.emit(color)

    def open_picker(self) -> ColorPicker:
        picker = ColorPicker(self._color, self)
        picker.colorChanged.connect(lambda value: self.setColor(value, emit=True))
        picker.adjustSize()
        anchor = self.mapToGlobal(QPoint(0, self.height() + 6))
        picker.move(anchor)
        picker.show()
        self._picker = picker
        return picker

    def enterEvent(self, _event: object) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event: object) -> None:
        self._hover = False
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        color = QColor(*self._color)
        if self._hover or self.isChecked():
            art.glow(painter, rect.center(), rect.width() * 0.9, color, 90)
        painter.setPen(QPen(QColor(theme.GREEN if (self._hover or self.isChecked()) else "#4a4a4a"), 1.5))
        painter.setBrush(color)
        painter.drawRoundedRect(rect, 3, 3)


# --------------------------------------------------------------------------
# Toasts
# --------------------------------------------------------------------------


class Toast(QFrame):
    def __init__(self, text: str, kind: str, parent: QWidget) -> None:
        super().__init__(parent)
        accent = {"error": theme.DANGER, "success": theme.GREEN, "info": "#5aa0ff"}.get(kind, theme.GREEN)
        self.setObjectName("toast")
        self.setFixedWidth(380)
        self.setStyleSheet(
            f"QFrame#toast {{ background: #1c1c1c; border: 1px solid {theme.BORDER_STRONG};"
            f" border-left: 3px solid {accent}; }}"
        )
        layout = hbox(self, margins=(14, 10, 16, 10), spacing=10)
        title = {"error": "ERROR", "success": "SUCCESS", "info": "INFO"}.get(kind, "")
        tag = theme.label(title, "small", self)
        tag.setStyleSheet(f"color: {accent}; background: transparent;")
        layout.addWidget(tag, 0, Qt.AlignmentFlag.AlignTop)
        message = theme.label(text, "body", self)
        message.setWordWrap(True)
        message.setFixedWidth(290)
        layout.addWidget(message, 1)
        self.kind = kind
        self.text = text
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 180))
        self.setGraphicsEffect(shadow)


class ToastHost:
    """Stacks toasts at the bottom-right of ``parent``."""

    def __init__(self, parent: QWidget) -> None:
        self._parent = parent
        self._toasts: list[Toast] = []

    @property
    def toasts(self) -> tuple[Toast, ...]:
        return tuple(self._toasts)

    def show(self, text: str, kind: str = "success", timeout_ms: int = 3500) -> Toast:
        toast = Toast(text, kind, self._parent)
        toast.adjustSize()
        toast.show()
        toast.raise_()
        self._toasts.append(toast)
        while len(self._toasts) > 4:
            self._remove(self._toasts[0])
        self.reposition()
        QTimer.singleShot(timeout_ms, lambda: self._fade(toast))
        return toast

    def _fade(self, toast: Toast) -> None:
        if toast not in self._toasts:
            return
        effect = QGraphicsOpacityEffect(toast)
        toast.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", toast)
        animation.setDuration(250)
        animation.setStartValue(1.0)
        animation.setEndValue(0.0)
        animation.finished.connect(lambda: self._remove(toast))
        animation.start()

    def _remove(self, toast: Toast) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)
            toast.deleteLater()
            self.reposition()

    def reposition(self) -> None:
        y = self._parent.height() - 24
        for toast in reversed(self._toasts):
            toast.adjustSize()
            y -= toast.height()
            toast.move(self._parent.width() - toast.width() - 24, y)
            y -= 8


# --------------------------------------------------------------------------
# Device tile / effect card / unavailable state
# --------------------------------------------------------------------------


class DeviceTile(QAbstractButton):
    """Large device tile for the DEVICES rail."""

    def __init__(self, name: str, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.kind = kind
        self.battery: tuple[float | None, bool | None] | None = None
        self.subtitle = ""
        self._hover = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(150)
        self.setMinimumWidth(180)
        self.setAccessibleName(name)
        self.setToolTip(name)

    def enterEvent(self, _event: object) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event: object) -> None:
        self._hover = False
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        selected = self.isChecked()
        background = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        background.setColorAt(0, QColor("#1f1f1f" if selected or self._hover else "#191919"))
        background.setColorAt(1, QColor("#141414"))
        painter.setBrush(QBrush(background))
        border = QColor(theme.GREEN if selected else ("#4a4a4a" if self._hover else theme.BORDER))
        painter.setPen(QPen(border, 1.2))
        painter.drawRoundedRect(rect, 3, 3)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.GREEN))
            painter.drawRect(QRectF(rect.left(), rect.top() + 12, 3, rect.height() - 24))
        accent = QColor(theme.GREEN if selected or self._hover else "#6f6f6f")
        art.draw_device(painter, QRectF(rect.left() + 18, rect.top() + 14, rect.width() - 36, 70), self.kind, accent)
        painter.setFont(theme.font(14, QFont.Weight.DemiBold, 0.5))
        painter.setPen(QColor("#ffffff" if selected else theme.TEXT))
        metrics = QFontMetricsF(painter.font())
        name = metrics.elidedText(self.name, Qt.TextElideMode.ElideRight, rect.width() - 28)
        painter.drawText(QRectF(rect.left() + 14, rect.top() + 92, rect.width() - 28, 20), Qt.AlignmentFlag.AlignLeft, name)
        # Connected dot + subtitle.
        dot = QPointF(rect.left() + 18, rect.top() + 126)
        art.glow(painter, dot, 7, QColor(theme.GREEN), 120)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.GREEN))
        painter.drawEllipse(dot, 3, 3)
        painter.setPen(QColor(theme.MUTED))
        painter.setFont(theme.font(11, QFont.Weight.DemiBold, 1.2))
        painter.drawText(QRectF(rect.left() + 28, rect.top() + 118, 120, 16), Qt.AlignmentFlag.AlignVCenter, self.subtitle.upper() or "CONNECTED")
        if self.battery is not None:
            percent, charging = self.battery
            text = "—" if percent is None else f"{round(percent)}%"
            painter.setPen(QColor(theme.TEXT))
            painter.drawText(QRectF(rect.right() - 92, rect.top() + 118, 40, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
            art.draw_battery(painter, QRectF(rect.right() - 46, rect.top() + 120, 30, 13), percent, charging)


class EffectCard(QAbstractButton):
    """Square effect card with a drawn icon and caption."""

    def __init__(self, key: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.title = title
        self._hover = False
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFixedSize(100, 96)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName(f"effect_{key}")
        self.setAccessibleName(title)

    def enterEvent(self, _event: object) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event: object) -> None:
        self._hover = False
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        selected = self.isChecked()
        painter.setBrush(QColor("#1c241a" if selected else ("#212121" if self._hover else "#191919")))
        painter.setPen(QPen(QColor(theme.GREEN if selected else ("#4a4a4a" if self._hover else theme.BORDER)), 1.2))
        painter.drawRoundedRect(rect, 3, 3)
        color = QColor(theme.GREEN if selected or self._hover else "#9a9a9a")
        art.draw_effect_icon(painter, QRectF(rect.center().x() - 22, rect.top() + 12, 44, 44), self.key, color)
        painter.setPen(QColor("#ffffff" if selected else theme.MUTED))
        painter.setFont(theme.font(11, QFont.Weight.DemiBold, 1.0))
        painter.drawText(QRectF(rect.left() + 4, rect.bottom() - 34, rect.width() - 8, 30), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self.title)


class UnavailableState(QWidget):
    """Centered 'backend not available' message with a drawn icon."""

    def __init__(self, title: str, message: str, parent: QWidget | None = None, *, action: tuple[str, Callable[[], None]] | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("unavailableState")
        layout = vbox(self, margins=(24, 48, 24, 48), spacing=12)
        layout.addStretch()
        icon = _IconLabel("unplugged", self, size=72)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        heading = theme.label(title, "title", self)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.setObjectName("unavailableTitle")
        layout.addWidget(heading)
        body = theme.label(message, "muted", self)
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setFixedWidth(480)
        body.setMinimumHeight(body.heightForWidth(480))
        body.setObjectName("unavailableMessage")
        layout.addWidget(body, 0, Qt.AlignmentFlag.AlignHCenter)
        if action is not None:
            retry = button(action[0], self, on_click=action[1])
            layout.addWidget(retry, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()


class _IconLabel(QWidget):
    def __init__(self, icon: str, parent: QWidget | None = None, size: int = 56) -> None:
        super().__init__(parent)
        self._icon = icon
        self.setFixedSize(size, size)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        art.draw_icon(painter, QRectF(self.rect()).adjusted(4, 4, -4, -4), self._icon, theme.MUTED)


class Chip(QLabel):
    """Small uppercase status chip."""

    def __init__(self, text: str, parent: QWidget | None = None, *, color: str = theme.GREEN) -> None:
        super().__init__(parent)
        self.setFont(theme.font(11, QFont.Weight.DemiBold, 1.5))
        self.setChip(text, color)

    def setChip(self, text: str, color: str) -> None:
        self.setText(text.upper())
        self.setStyleSheet(
            f"color: {color}; background: transparent; border: 1px solid {color}; border-radius: 2px; padding: 3px 8px;"
        )


# --------------------------------------------------------------------------
# Key chord capture
# --------------------------------------------------------------------------


def _qt_key_names() -> dict[int, str]:
    key = Qt.Key
    names: dict[int, str] = {}
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        names[int(getattr(key, f"Key_{letter}"))] = f"KEY_{letter}"
    for digit in "0123456789":
        names[int(getattr(key, f"Key_{digit}"))] = f"KEY_{digit}"
    for number in range(1, 25):
        names[int(getattr(key, f"Key_F{number}"))] = f"KEY_F{number}"
    specials = {
        key.Key_Escape: "KEY_ESC",
        key.Key_Tab: "KEY_TAB",
        key.Key_Backtab: "KEY_TAB",
        key.Key_Backspace: "KEY_BACKSPACE",
        key.Key_Return: "KEY_ENTER",
        key.Key_Enter: "KEY_KPENTER",
        key.Key_Insert: "KEY_INSERT",
        key.Key_Delete: "KEY_DELETE",
        key.Key_Pause: "KEY_PAUSE",
        key.Key_Print: "KEY_SYSRQ",
        key.Key_Home: "KEY_HOME",
        key.Key_End: "KEY_END",
        key.Key_Left: "KEY_LEFT",
        key.Key_Up: "KEY_UP",
        key.Key_Right: "KEY_RIGHT",
        key.Key_Down: "KEY_DOWN",
        key.Key_PageUp: "KEY_PAGEUP",
        key.Key_PageDown: "KEY_PAGEDOWN",
        key.Key_Shift: "KEY_LEFTSHIFT",
        key.Key_Control: "KEY_LEFTCTRL",
        key.Key_Meta: "KEY_LEFTMETA",
        key.Key_Super_L: "KEY_LEFTMETA",
        key.Key_Super_R: "KEY_RIGHTMETA",
        key.Key_Alt: "KEY_LEFTALT",
        key.Key_AltGr: "KEY_RIGHTALT",
        key.Key_CapsLock: "KEY_CAPSLOCK",
        key.Key_NumLock: "KEY_NUMLOCK",
        key.Key_ScrollLock: "KEY_SCROLLLOCK",
        key.Key_Space: "KEY_SPACE",
        key.Key_Minus: "KEY_MINUS",
        key.Key_Equal: "KEY_EQUAL",
        key.Key_BracketLeft: "KEY_LEFTBRACE",
        key.Key_BracketRight: "KEY_RIGHTBRACE",
        key.Key_Semicolon: "KEY_SEMICOLON",
        key.Key_Apostrophe: "KEY_APOSTROPHE",
        key.Key_QuoteLeft: "KEY_GRAVE",
        key.Key_Backslash: "KEY_BACKSLASH",
        key.Key_Comma: "KEY_COMMA",
        key.Key_Period: "KEY_DOT",
        key.Key_Slash: "KEY_SLASH",
        key.Key_Menu: "KEY_COMPOSE",
        key.Key_VolumeMute: "KEY_MUTE",
        key.Key_VolumeDown: "KEY_VOLUMEDOWN",
        key.Key_VolumeUp: "KEY_VOLUMEUP",
        key.Key_MediaPlay: "KEY_PLAYPAUSE",
        key.Key_MediaTogglePlayPause: "KEY_PLAYPAUSE",
        key.Key_MediaNext: "KEY_NEXTSONG",
        key.Key_MediaPrevious: "KEY_PREVIOUSSONG",
        key.Key_Asterisk: "KEY_KPASTERISK",
        key.Key_Plus: "KEY_KPPLUS",
    }
    names.update({int(qt_key): name for qt_key, name in specials.items()})
    return names


_QT_KEY_NAMES = _qt_key_names()
_KEYPAD_NAMES = {
    **{int(getattr(Qt.Key, f"Key_{digit}")): f"KEY_KP{digit}" for digit in "0123456789"},
    int(Qt.Key.Key_Period): "KEY_KPDOT",
    int(Qt.Key.Key_Slash): "KEY_KPSLASH",
    int(Qt.Key.Key_Asterisk): "KEY_KPASTERISK",
    int(Qt.Key.Key_Minus): "KEY_KPMINUS",
    int(Qt.Key.Key_Plus): "KEY_KPPLUS",
}


def _evdev_names() -> dict[int, str]:
    try:
        from evdev import ecodes
    except ModuleNotFoundError:
        return {}
    names: dict[int, str] = {}
    for code, name in ecodes.KEY.items():
        if isinstance(name, (list, tuple)):
            name = next((item for item in name if item.startswith("KEY_")), name[0])
        if isinstance(name, str) and name.startswith("KEY_"):
            names[int(code)] = name
    return names


_EVDEV_NAMES: dict[int, str] | None = None


def evdev_name_for_event(event: QKeyEvent) -> str | None:
    """Positional evdev key name for a Qt key event.

    On Wayland and X11 the native scan code is the XKB keycode (evdev + 8),
    which is layout independent; otherwise fall back to the Qt key.
    """

    global _EVDEV_NAMES
    platform = QGuiApplication.platformName()
    scancode = event.nativeScanCode()
    if platform in ("wayland", "xcb") and scancode > 8:
        if _EVDEV_NAMES is None:
            _EVDEV_NAMES = _evdev_names()
        name = _EVDEV_NAMES.get(scancode - 8)
        if name is not None:
            return name
    if event.modifiers() & Qt.KeyboardModifier.KeypadModifier and event.key() in _KEYPAD_NAMES:
        return _KEYPAD_NAMES[event.key()]
    return _QT_KEY_NAMES.get(event.key())


class KeyCaptureField(QWidget):
    """'PRESS TO CAPTURE' field recording a key chord in press order."""

    chordCaptured = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._keys: list[str] = []
        self._held: set[str] = set()
        self._capturing = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(40)
        self.setObjectName("keyCapture")
        self.setAccessibleName("Press to capture a key combination")

    def keys(self) -> list[str]:
        return list(self._keys)

    def setKeys(self, keys: Sequence[str]) -> None:
        self._keys = list(keys)
        self.update()

    def mousePressEvent(self, _event: QMouseEvent) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._capturing = True
        self._keys = []
        self._held = set()
        self.update()

    def focusOutEvent(self, event: object) -> None:
        self._capturing = False
        self.update()
        super().focusOutEvent(event)  # type: ignore[arg-type]

    def event(self, event: object) -> bool:
        # Capture Tab/Backtab too instead of moving focus while recording.
        if self._capturing and isinstance(event, QKeyEvent) and event.type() == QKeyEvent.Type.KeyPress:
            self.keyPressEvent(event)
            return True
        return super().event(event)  # type: ignore[arg-type]

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._capturing:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Space, Qt.Key.Key_Enter):
                self.mousePressEvent(None)  # type: ignore[arg-type]
            return
        if event.isAutoRepeat():
            return
        name = evdev_name_for_event(event)
        if name is None:
            return
        if name not in self._keys and len(self._keys) < 8:
            self._keys.append(name)
        self._held.add(name)
        self.update()

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if not self._capturing or event.isAutoRepeat():
            return
        name = evdev_name_for_event(event)
        if name is not None:
            self._held.discard(name)
        if not self._held and self._keys:
            self._capturing = False
            self.update()
            self.chordCaptured.emit(list(self._keys))

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(theme.GREEN if self._capturing else theme.BORDER_STRONG), 1))
        painter.setBrush(QColor("#121212"))
        painter.drawRect(rect)
        if self._keys:
            text = chord_text(self._keys).upper()
            painter.setPen(QColor("#ffffff"))
        else:
            text = "PRESS KEYS…" if self._capturing else "PRESS TO CAPTURE"
            painter.setPen(QColor(theme.GREEN if self._capturing else theme.MUTED))
        painter.setFont(theme.font(13, QFont.Weight.DemiBold, 1.2))
        painter.drawText(rect.adjusted(12, 0, -12, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


# --------------------------------------------------------------------------
# Flow layout
# --------------------------------------------------------------------------


class FlowLayout(QLayout):
    """Left-to-right layout that wraps items onto new rows."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        x, y, line_height = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_height > 0:
                x = rect.x()
                y += line_height + self._spacing
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y()


__all__ = [
    "Chip",
    "FlowLayout",
    "ColorPicker",
    "ColorSwatch",
    "DeviceTile",
    "EffectCard",
    "IconButton",
    "KeyCaptureField",
    "NeonSlider",
    "Segmented",
    "StatusLed",
    "TabStrip",
    "Toast",
    "ToastHost",
    "ToggleSwitch",
    "UnavailableState",
    "button",
    "evdev_name_for_event",
    "hbox",
    "panel",
    "transparent",
    "vbox",
]
