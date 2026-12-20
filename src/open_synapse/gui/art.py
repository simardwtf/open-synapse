"""Code-drawn vector artwork: brand mark, device illustrations and icons.

Everything here is original geometry painted with QPainter; no image files.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from . import theme


def _pen(color: QColor | str, width: float = 1.0) -> QPen:
    pen = QPen(QColor(color))
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def glow(painter: QPainter, center: QPointF, radius: float, color: QColor, strength: int = 110) -> None:
    gradient = QRadialGradient(center, radius)
    inner = QColor(color)
    inner.setAlpha(strength)
    outer = QColor(color)
    outer.setAlpha(0)
    gradient.setColorAt(0.0, inner)
    gradient.setColorAt(1.0, outer)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawEllipse(center, radius, radius)
    painter.restore()


# --------------------------------------------------------------------------
# Brand mark: three hooked blades around a ring (original geometry).
# --------------------------------------------------------------------------


def draw_mark(painter: QPainter, rect: QRectF, color: QColor | str = theme.GREEN) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    size = min(rect.width(), rect.height())
    painter.translate(rect.center())
    painter.scale(size / 100.0, size / 100.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    for index in range(3):
        painter.save()
        painter.rotate(index * 120.0 - 90.0)
        blade = QPainterPath()
        blade.moveTo(10, -6)
        blade.cubicTo(28, -24, 46, -20, 49, -2)
        blade.cubicTo(50, 6, 44, 14, 36, 13)
        blade.cubicTo(42, 6, 40, -4, 31, -6)
        blade.cubicTo(24, -7, 18, -1, 14, 6)
        blade.closeSubpath()
        painter.drawPath(blade)
        painter.restore()
    ring = QPainterPath()
    ring.addEllipse(QPointF(0, 0), 13, 13)
    ring.addEllipse(QPointF(0, 0), 7, 7)
    painter.drawPath(ring)
    painter.restore()


# --------------------------------------------------------------------------
# Device illustrations
# --------------------------------------------------------------------------


def draw_device(painter: QPainter, rect: QRectF, kind: str, accent: QColor | None = None) -> None:
    accent = accent or QColor(theme.GREEN)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if kind == "keyboard":
        _draw_keyboard(painter, rect, accent)
    elif kind == "mouse":
        _draw_mouse(painter, rect, accent)
    elif kind == "dock":
        _draw_dock(painter, rect, accent)
    elif kind == "speaker":
        _draw_speaker(painter, rect, accent)
    elif kind == "webcam":
        _draw_webcam(painter, rect, accent)
    else:
        _draw_generic(painter, rect, accent)
    painter.restore()


def _fit(rect: QRectF, aspect: float) -> QRectF:
    """Largest rect with ``width / height == aspect`` centred in ``rect``."""

    width = rect.width()
    height = width / aspect
    if height > rect.height():
        height = rect.height()
        width = height * aspect
    return QRectF(
        rect.center().x() - width / 2, rect.center().y() - height / 2, width, height
    )


def _draw_keyboard(painter: QPainter, rect: QRectF, accent: QColor) -> None:
    body = _fit(rect, 3.1)
    # Underglow.
    glow_rect = body.adjusted(-body.width() * 0.04, body.height() * 0.55, body.width() * 0.04, body.height() * 0.35)
    gradient = QRadialGradient(glow_rect.center(), glow_rect.width() / 2)
    soft = QColor(accent)
    soft.setAlpha(90)
    clear = QColor(accent)
    clear.setAlpha(0)
    gradient.setColorAt(0, soft)
    gradient.setColorAt(1, clear)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawEllipse(glow_rect)
    # Case with slight perspective (trapezoid).
    inset = body.width() * 0.025
    case = QPainterPath()
    case.moveTo(body.left() + inset, body.top())
    case.lineTo(body.right() - inset, body.top())
    case.lineTo(body.right(), body.bottom())
    case.lineTo(body.left(), body.bottom())
    case.closeSubpath()
    shade = QLinearGradient(body.topLeft(), body.bottomLeft())
    shade.setColorAt(0, QColor("#2a2a2a"))
    shade.setColorAt(1, QColor("#141414"))
    painter.setBrush(QBrush(shade))
    painter.setPen(_pen("#3c3c3c", 1.0))
    painter.drawPath(case)
    # Key grid.
    rows = [15, 15, 14, 13, 12, 8]
    margin = body.width() * 0.045
    key_area = QRectF(body.left() + margin, body.top() + body.height() * 0.12, body.width() - 2 * margin, body.height() * 0.78)
    row_h = key_area.height() / len(rows)
    for row_index, count in enumerate(rows):
        y = key_area.top() + row_index * row_h
        main_w = key_area.width() * 0.74
        unit = main_w / count
        for column in range(count):
            key = QRectF(key_area.left() + column * unit + 0.6, y + 0.6, unit - 1.2, row_h - 1.2)
            if row_index == 5 and column == 3:
                key.setWidth(unit * 5 - 1.2)
            if row_index == 5 and 3 < column < 8:
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            lit = QColor(accent)
            lit.setAlpha(55 + (column * 9 + row_index * 23) % 120)
            painter.setBrush(lit)
            painter.drawRoundedRect(key, 1.0, 1.0)
        # Numpad block.
        pad_left = key_area.left() + key_area.width() * 0.78
        pad_unit = key_area.width() * 0.22 / 4
        for column in range(4):
            key = QRectF(pad_left + column * pad_unit + 0.6, y + 0.6, pad_unit - 1.2, row_h - 1.2)
            lit = QColor(accent)
            lit.setAlpha(60 + (column * 31 + row_index * 17) % 110)
            painter.setBrush(lit)
            painter.drawRoundedRect(key, 1.0, 1.0)
    # Dial.
    dial = QPointF(body.left() + margin * 1.4, body.top() + body.height() * 0.06)
    painter.setBrush(QColor("#3a3a3a"))
    painter.drawEllipse(dial, body.height() * 0.05, body.height() * 0.05)


def mouse_outline(rect: QRectF) -> QPainterPath:
    """Top-view silhouette of an ergonomic MMO mouse inside ``rect``."""

    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    path = QPainterPath()
    path.moveTo(x + w * 0.50, y)
    path.cubicTo(x + w * 0.86, y, x + w * 0.98, y + h * 0.16, x + w * 0.98, y + h * 0.38)
    path.cubicTo(x + w * 0.99, y + h * 0.62, x + w * 0.93, y + h * 0.88, x + w * 0.62, y + h * 0.99)
    path.cubicTo(x + w * 0.52, y + h * 1.0, x + w * 0.40, y + h * 1.0, x + w * 0.30, y + h * 0.97)
    path.cubicTo(x + w * 0.10, y + h * 0.90, x + w * 0.02, y + h * 0.70, x + w * 0.03, y + h * 0.48)
    path.cubicTo(x + w * 0.04, y + h * 0.20, x + w * 0.14, y, x + w * 0.50, y)
    path.closeSubpath()
    return path


def _draw_mouse(painter: QPainter, rect: QRectF, accent: QColor) -> None:
    body = _fit(rect, 0.6)
    glow(painter, QPointF(body.center().x(), body.bottom() - body.height() * 0.05), body.width() * 0.75, accent, 60)
    outline = mouse_outline(body)
    shade = QLinearGradient(body.topLeft(), body.topRight())
    shade.setColorAt(0, QColor("#1c1c1c"))
    shade.setColorAt(0.5, QColor("#2e2e2e"))
    shade.setColorAt(1, QColor("#181818"))
    painter.setBrush(QBrush(shade))
    painter.setPen(_pen("#454545", 1.0))
    painter.drawPath(outline)
    # Button split and wheel.
    painter.setPen(_pen("#0a0a0a", max(1.0, body.width() * 0.02)))
    painter.drawLine(QPointF(body.center().x(), body.top() + 1), QPointF(body.center().x(), body.top() + body.height() * 0.36))
    painter.drawLine(
        QPointF(body.left() + body.width() * 0.06, body.top() + body.height() * 0.36),
        QPointF(body.right() - body.width() * 0.04, body.top() + body.height() * 0.36),
    )
    wheel = QRectF(body.center().x() - body.width() * 0.07, body.top() + body.height() * 0.08, body.width() * 0.14, body.height() * 0.18)
    painter.setPen(Qt.PenStyle.NoPen)
    lit = QColor(accent)
    painter.setBrush(lit)
    painter.drawRoundedRect(wheel, wheel.width() / 2, wheel.width() / 2)
    # Thumb grid hint on the left edge.
    painter.setBrush(QColor("#3a3a3a"))
    cell = body.width() * 0.07
    for row in range(4):
        for column in range(3):
            painter.drawRoundedRect(
                QRectF(body.left() + body.width() * 0.04 + column * cell * 1.15, body.top() + body.height() * 0.42 + row * cell * 1.15, cell, cell),
                1.0,
                1.0,
            )
    # Palm logo glow (abstract mark).
    mark_rect = QRectF(body.center().x() - body.width() * 0.15, body.top() + body.height() * 0.62, body.width() * 0.3, body.width() * 0.3)
    glow(painter, mark_rect.center(), mark_rect.width() * 0.9, accent, 90)
    draw_mark(painter, mark_rect, accent)


def _draw_dock(painter: QPainter, rect: QRectF, accent: QColor) -> None:
    body = _fit(rect, 1.9)
    top = QRectF(body.left(), body.top() + body.height() * 0.1, body.width(), body.height() * 0.62)
    base = top.translated(0, body.height() * 0.22)
    glow(painter, base.center(), base.width() * 0.62, accent, 70)
    painter.setPen(_pen("#3e3e3e", 1.0))
    painter.setBrush(QColor("#151515"))
    painter.drawEllipse(base)
    side = QPainterPath()
    side.moveTo(top.left(), top.center().y())
    side.lineTo(base.left(), base.center().y())
    side.arcTo(base, 180, 180)
    side.lineTo(top.right(), top.center().y())
    side.arcTo(top, 0, -180)
    side.closeSubpath()
    painter.setBrush(QColor("#1e1e1e"))
    painter.drawPath(side)
    # Light ring.
    ring = QPen(accent)
    ring.setWidthF(max(2.0, body.height() * 0.05))
    painter.setPen(ring)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(base.adjusted(2, 2, -2, -2), 180 * 16, 180 * 16)
    shade = QRadialGradient(top.center(), top.width() / 2)
    shade.setColorAt(0, QColor("#333333"))
    shade.setColorAt(1, QColor("#1a1a1a"))
    painter.setPen(_pen("#4a4a4a", 1.0))
    painter.setBrush(QBrush(shade))
    painter.drawEllipse(top)
    inner = top.adjusted(top.width() * 0.3, top.height() * 0.3, -top.width() * 0.3, -top.height() * 0.3)
    painter.setPen(_pen("#555555", 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(inner)


def _draw_speaker(painter: QPainter, rect: QRectF, accent: QColor) -> None:
    """Front view of a desktop soundbar: grille, two drivers and a light strip."""

    body = _fit(rect, 4.6)
    glow(painter, QPointF(body.center().x(), body.bottom()), body.width() * 0.5, accent, 80)
    shade = QLinearGradient(body.topLeft(), body.bottomLeft())
    shade.setColorAt(0, QColor("#2c2c2c"))
    shade.setColorAt(1, QColor("#151515"))
    painter.setBrush(QBrush(shade))
    painter.setPen(_pen("#454545", 1.0))
    radius = body.height() * 0.28
    painter.drawRoundedRect(body, radius, radius)
    # Perforated grille between the drivers.
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#3a3a3a"))
    driver = body.height() * 0.62
    left = body.left() + body.height() * 0.2
    right = body.right() - body.height() * 0.2 - driver
    columns = 22
    gap = (right - (left + driver)) / columns
    dot = max(1.0, body.height() * 0.045)
    for column in range(1, columns):
        for row in range(4):
            painter.drawEllipse(
                QPointF(left + driver + column * gap, body.top() + body.height() * (0.24 + row * 0.17)),
                dot,
                dot,
            )
    # Drivers.
    for x in (left, right):
        cone = QRectF(x, body.center().y() - driver / 2 - body.height() * 0.04, driver, driver)
        painter.setPen(_pen("#555555", 1.0))
        painter.setBrush(QColor("#101010"))
        painter.drawEllipse(cone)
        painter.setBrush(QColor("#232323"))
        painter.drawEllipse(cone.adjusted(driver * 0.2, driver * 0.2, -driver * 0.2, -driver * 0.2))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(cone.center(), driver * 0.07, driver * 0.07)
    # Light strip along the bottom edge.
    strip = QRectF(body.left() + body.height() * 0.45, body.bottom() - body.height() * 0.13, body.width() - body.height() * 0.9, max(2.0, body.height() * 0.05))
    painter.setBrush(accent)
    painter.drawRoundedRect(strip, strip.height() / 2, strip.height() / 2)


def _draw_webcam(painter: QPainter, rect: QRectF, accent: QColor) -> None:
    """Monitor-clip webcam: rounded housing, concentric lens and status LED."""

    body = _fit(rect, 1.7)
    glow(painter, QPointF(body.center().x(), body.bottom()), body.width() * 0.45, accent, 55)
    clip = QRectF(body.center().x() - body.width() * 0.16, body.bottom() - body.height() * 0.18, body.width() * 0.32, body.height() * 0.18)
    painter.setPen(_pen("#3e3e3e", 1.0))
    painter.setBrush(QColor("#161616"))
    painter.drawRoundedRect(clip, 2, 2)
    housing = QRectF(body.left(), body.top(), body.width(), body.height() * 0.84)
    shade = QLinearGradient(housing.topLeft(), housing.bottomLeft())
    shade.setColorAt(0, QColor("#2e2e2e"))
    shade.setColorAt(1, QColor("#171717"))
    painter.setBrush(QBrush(shade))
    painter.setPen(_pen("#454545", 1.0))
    painter.drawRoundedRect(housing, housing.height() * 0.3, housing.height() * 0.3)
    centre = housing.center()
    lens = housing.height() * 0.36
    for factor, fill in ((1.0, "#0b0b0b"), (0.74, "#1c1c1c"), (0.5, "#06090d"), (0.2, "#1a2b33")):
        painter.setPen(_pen("#505050", 1.0) if factor == 1.0 else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill))
        painter.drawEllipse(centre, lens * factor, lens * factor)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 70))
    painter.drawEllipse(QPointF(centre.x() - lens * 0.16, centre.y() - lens * 0.18), lens * 0.08, lens * 0.08)
    led = QPointF(housing.right() - housing.height() * 0.2, housing.top() + housing.height() * 0.22)
    glow(painter, led, housing.height() * 0.12, accent, 140)
    painter.setBrush(accent)
    painter.drawEllipse(led, housing.height() * 0.035, housing.height() * 0.035)


def _draw_generic(painter: QPainter, rect: QRectF, accent: QColor) -> None:
    body = _fit(rect, 1.4)
    painter.setPen(_pen("#454545", 1.2))
    painter.setBrush(QColor("#1d1d1d"))
    painter.drawRoundedRect(body, body.height() * 0.15, body.height() * 0.15)
    draw_mark(painter, body.adjusted(body.width() * 0.3, body.height() * 0.2, -body.width() * 0.3, -body.height() * 0.2), accent)


# --------------------------------------------------------------------------
# Effect icons
# --------------------------------------------------------------------------


def draw_effect_icon(painter: QPainter, rect: QRectF, effect: str, color: QColor) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    size = min(rect.width(), rect.height())
    r = QRectF(rect.center().x() - size / 2, rect.center().y() - size / 2, size, size)
    c = r.center()
    stroke = max(1.6, size * 0.06)
    if effect == "static":
        glow(painter, c, size * 0.5, color, 70)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(c, size * 0.24, size * 0.24)
        painter.setPen(_pen(color, stroke * 0.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(c, size * 0.38, size * 0.38)
    elif effect == "spectrum":
        gradient = QConicalGradient(c, 90)
        for index in range(7):
            gradient.setColorAt(index / 6, QColor.fromHsvF((index / 6) % 1.0, 0.85, 1.0))
        pen = QPen(QBrush(gradient), size * 0.14)
        painter.setPen(pen)
        painter.drawEllipse(c, size * 0.32, size * 0.32)
    elif effect == "wave":
        for index, offset in enumerate((-0.22, 0.0, 0.22)):
            path = QPainterPath()
            for step in range(41):
                t = step / 40
                x = r.left() + size * 0.1 + t * size * 0.8
                y = c.y() + offset * size + math.sin(t * math.tau * 1.2) * size * 0.08
                if step == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            wave_color = QColor.fromHsvF((0.33 + index * 0.18) % 1.0, 0.8, 1.0) if color == QColor(theme.MUTED) else color
            if index != 1:
                wave_color = QColor(wave_color)
                wave_color.setAlpha(150)
            painter.setPen(_pen(wave_color, stroke))
            painter.drawPath(path)
    elif effect == "breathing":
        for index, radius in enumerate((0.12, 0.24, 0.36)):
            ring = QColor(color)
            ring.setAlpha(255 - index * 80)
            painter.setPen(_pen(ring, stroke))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(c, size * radius, size * radius)
    elif effect == "reactive":
        key = QRectF(c.x() - size * 0.16, c.y() - size * 0.12, size * 0.32, size * 0.32)
        painter.setPen(_pen(color, stroke))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(key, size * 0.05, size * 0.05)
        for angle in (-150, -120, -90, -60, -30):
            radians = math.radians(angle)
            start = QPointF(c.x() + math.cos(radians) * size * 0.27, c.y() + math.sin(radians) * size * 0.27)
            end = QPointF(c.x() + math.cos(radians) * size * 0.40, c.y() + math.sin(radians) * size * 0.40)
            painter.drawLine(start, end)
    elif effect == "starlight":
        painter.setPen(Qt.PenStyle.NoPen)
        for (dx, dy, scale, alpha) in ((-0.15, -0.12, 0.2, 255), (0.2, 0.05, 0.13, 200), (-0.05, 0.22, 0.09, 150), (0.22, -0.25, 0.07, 120)):
            star_color = QColor(color)
            star_color.setAlpha(alpha)
            painter.setBrush(star_color)
            painter.drawPath(_star(QPointF(c.x() + dx * size, c.y() + dy * size), size * scale))
    elif effect == "ripple":
        origin = QPointF(r.left() + size * 0.25, r.bottom() - size * 0.25)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(origin, size * 0.06, size * 0.06)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for index, radius in enumerate((0.2, 0.36, 0.52)):
            ring = QColor(color)
            ring.setAlpha(255 - index * 70)
            painter.setPen(_pen(ring, stroke))
            box = QRectF(origin.x() - size * radius, origin.y() - size * radius, size * radius * 2, size * radius * 2)
            painter.drawArc(box, 0, 90 * 16)
    elif effect == "none":
        painter.setPen(_pen(color, stroke))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        box = QRectF(c.x() - size * 0.28, c.y() - size * 0.26, size * 0.56, size * 0.56)
        painter.drawArc(box, 120 * 16, 300 * 16)
        painter.drawLine(QPointF(c.x(), c.y() - size * 0.34), QPointF(c.x(), c.y() - size * 0.02))
    painter.restore()


def _star(center: QPointF, radius: float) -> QPainterPath:
    path = QPainterPath()
    for index in range(8):
        angle = math.radians(index * 45 - 90)
        length = radius if index % 2 == 0 else radius * 0.28
        point = QPointF(center.x() + math.cos(angle) * length, center.y() + math.sin(angle) * length)
        if index == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    path.closeSubpath()
    return path


# --------------------------------------------------------------------------
# UI icons
# --------------------------------------------------------------------------


def draw_icon(painter: QPainter, rect: QRectF, name: str, color: QColor | str) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(color)
    size = min(rect.width(), rect.height())
    c = rect.center()
    stroke = max(1.4, size * 0.09)
    painter.setPen(_pen(color, stroke))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if name == "gear":
        teeth = QPainterPath()
        for index in range(16):
            angle = math.radians(index * 22.5)
            radius = size * (0.44 if index % 2 == 0 else 0.33)
            point = QPointF(c.x() + math.cos(angle) * radius, c.y() + math.sin(angle) * radius)
            if index == 0:
                teeth.moveTo(point)
            else:
                teeth.lineTo(point)
        teeth.closeSubpath()
        painter.drawPath(teeth)
        painter.drawEllipse(c, size * 0.13, size * 0.13)
    elif name == "minimize":
        painter.drawLine(QPointF(c.x() - size * 0.3, c.y()), QPointF(c.x() + size * 0.3, c.y()))
    elif name == "maximize":
        painter.drawRect(QRectF(c.x() - size * 0.28, c.y() - size * 0.28, size * 0.56, size * 0.56))
    elif name == "close":
        painter.drawLine(QPointF(c.x() - size * 0.28, c.y() - size * 0.28), QPointF(c.x() + size * 0.28, c.y() + size * 0.28))
        painter.drawLine(QPointF(c.x() + size * 0.28, c.y() - size * 0.28), QPointF(c.x() - size * 0.28, c.y() + size * 0.28))
    elif name == "refresh":
        box = QRectF(c.x() - size * 0.32, c.y() - size * 0.32, size * 0.64, size * 0.64)
        painter.drawArc(box, 40 * 16, 280 * 16)
        tip = QPointF(c.x() + size * 0.25, c.y() - size * 0.2)
        painter.drawLine(tip, QPointF(tip.x() + size * 0.02, tip.y() - size * 0.2))
        painter.drawLine(tip, QPointF(tip.x() - size * 0.18, tip.y() - size * 0.04))
    elif name == "record":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(c, size * 0.3, size * 0.3)
    elif name == "stop":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRect(QRectF(c.x() - size * 0.25, c.y() - size * 0.25, size * 0.5, size * 0.5))
    elif name == "play":
        path = QPainterPath()
        path.moveTo(c.x() - size * 0.2, c.y() - size * 0.3)
        path.lineTo(c.x() + size * 0.3, c.y())
        path.lineTo(c.x() - size * 0.2, c.y() + size * 0.3)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)
    elif name == "plus":
        painter.drawLine(QPointF(c.x() - size * 0.3, c.y()), QPointF(c.x() + size * 0.3, c.y()))
        painter.drawLine(QPointF(c.x(), c.y() - size * 0.3), QPointF(c.x(), c.y() + size * 0.3))
    elif name == "unplugged":
        left = rect.left() + (rect.width() - size) / 2
        top = rect.top() + (rect.height() - size) / 2

        def p(x: float, y: float) -> QPointF:
            return QPointF(left + x * size, top + y * size)

        # Cable + plug on the left.
        painter.drawLine(p(0.02, 0.5), p(0.22, 0.5))
        painter.drawRoundedRect(QRectF(p(0.22, 0.34), p(0.44, 0.66)), size * 0.04, size * 0.04)
        painter.drawLine(p(0.44, 0.42), p(0.53, 0.42))
        painter.drawLine(p(0.44, 0.58), p(0.53, 0.58))
        # Socket + cable on the right.
        painter.drawRoundedRect(QRectF(p(0.66, 0.30), p(0.84, 0.70)), size * 0.04, size * 0.04)
        painter.drawLine(p(0.84, 0.5), p(0.98, 0.5))
        # Red break marks in the gap.
        painter.setPen(_pen(theme.DANGER, stroke * 0.8))
        painter.drawLine(p(0.57, 0.26), p(0.62, 0.36))
        painter.drawLine(p(0.57, 0.74), p(0.62, 0.64))
    elif name == "bolt":
        path = QPainterPath()
        path.moveTo(c.x() + size * 0.08, c.y() - size * 0.42)
        path.lineTo(c.x() - size * 0.22, c.y() + size * 0.06)
        path.lineTo(c.x() - size * 0.0, c.y() + size * 0.06)
        path.lineTo(c.x() - size * 0.08, c.y() + size * 0.42)
        path.lineTo(c.x() + size * 0.22, c.y() - size * 0.06)
        path.lineTo(c.x() + size * 0.0, c.y() - size * 0.06)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)
    elif name == "chevron":
        painter.drawLine(QPointF(c.x() - size * 0.25, c.y() - size * 0.12), QPointF(c.x(), c.y() + size * 0.14))
        painter.drawLine(QPointF(c.x() + size * 0.25, c.y() - size * 0.12), QPointF(c.x(), c.y() + size * 0.14))
    elif name == "keyboard":
        _draw_keyboard(painter, rect, color)
    painter.restore()


def draw_battery(painter: QPainter, rect: QRectF, percent: float | None, charging: bool | None) -> None:
    """Horizontal battery gauge; green above 20 %, red below."""

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = QRectF(rect.left(), rect.top(), rect.width() - rect.height() * 0.25, rect.height())
    painter.setPen(_pen("#5a5a5a", 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(body, 2, 2)
    nub = QRectF(body.right(), body.top() + body.height() * 0.3, rect.height() * 0.2, body.height() * 0.4)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#5a5a5a"))
    painter.drawRect(nub)
    if percent is not None:
        fill = body.adjusted(2, 2, -2, -2)
        fill.setWidth(fill.width() * max(0.0, min(100.0, float(percent))) / 100.0)
        painter.setBrush(QColor(theme.GREEN if percent > 20 else theme.DANGER))
        painter.drawRoundedRect(fill, 1, 1)
    if charging:
        draw_icon(painter, body, "bolt", "#ffffff")
    painter.restore()


__all__ = [
    "draw_battery",
    "draw_device",
    "draw_effect_icon",
    "draw_icon",
    "draw_mark",
    "glow",
    "mouse_outline",
]
