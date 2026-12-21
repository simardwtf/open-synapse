"""Drawn keyboard and mouse views used by the CUSTOMIZE and LIGHTING tabs."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QHelpEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import art, theme
from .layouts import (
    KEYBOARD_BOUNDS,
    KEYBOARD_KEYS,
    MOUSE_GRID,
    MOUSE_TOP_BUTTONS,
    KeySpec,
    extra_led_cells,
    key_name,
)
from .lighting_model import RGB

Cell = tuple[int, int]
PreviewFunction = Callable[[KeySpec, float, float, float], QColor]

MODE_CUSTOMIZE = "customize"
MODE_LIGHTING = "lighting"
MODE_PREVIEW = "preview"


def _luminance(color: QColor) -> float:
    return 0.299 * color.redF() + 0.587 * color.greenF() + 0.114 * color.blueF()


class KeyboardView(QWidget):
    """Full-size keyboard drawn from :data:`KEYBOARD_KEYS`."""

    keyClicked = Signal(str)
    cellsPainted = Signal()

    def __init__(self, mode: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode = mode
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(200)
        # Lighting state.
        self.matrix: tuple[int, int] | None = None
        self.colors: dict[Cell, RGB] = {}
        self.background: RGB = (0, 0, 0)
        self.brush: RGB = (68, 214, 44)
        self.selection: set[Cell] = set()
        self._anchor: KeySpec | None = None
        self._painting = False
        # Customize state.
        self.enabled_codes: frozenset[str] | None = None
        self.bindings: dict[str, tuple[str, str]] = {}
        self.selected_code: str | None = None
        # Preview state.
        self.preview: PreviewFunction | None = None
        self._time = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self._hover: KeySpec | None = None
        self._extras: tuple[KeySpec, ...] = ()
        self._keys: tuple[KeySpec, ...] = KEYBOARD_KEYS
        self._rects: list[tuple[KeySpec, QRectF]] = []
        self._layout_size = QSize()

    # -- configuration ----------------------------------------------------

    def setMatrix(self, matrix: tuple[int, int] | None) -> None:
        self.matrix = matrix
        self._extras = self._build_extras() if self.mode == MODE_LIGHTING else ()
        self._rects = []
        self.updateGeometry()
        self.update()

    def setPreview(self, function: PreviewFunction | None, animated: bool) -> None:
        self.preview = function
        if animated and function is not None:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        if self.isVisible():
            self._time += 0.05
            self.update()

    def _build_extras(self) -> tuple[KeySpec, ...]:
        if self.matrix is None:
            return ()
        rows, cols = self.matrix
        left, _top, right, bottom = KEYBOARD_BOUNDS
        extras: list[KeySpec] = []
        named = [(label, cell) for label, cell in extra_led_cells(rows, cols) if not label.startswith("R")]
        underglow = [(label, cell) for label, cell in extra_led_cells(rows, cols) if label.startswith("R")]
        y = bottom + 0.8
        x = left
        for label, cell in named:
            extras.append(KeySpec(label, None, x, y, 1.6, 0.5, cell, "led"))
            x += 1.8
        if named:
            y += 0.65
        width = (right - left) / max(1, cols)
        for label, cell in underglow:
            row, col = cell
            line = row - 6
            extras.append(KeySpec(label, None, left + col * width, y + line * 0.65, width, 0.5, cell, "led"))
        return tuple(extras)

    def setKeys(self, keys: tuple[KeySpec, ...]) -> None:
        """Draw a different set of keys (a keypad) instead of the full keyboard."""

        self._keys = keys
        self._rects = []
        self.updateGeometry()
        self.update()

    def _all_keys(self) -> tuple[KeySpec, ...]:
        return self._keys + self._extras

    def _bounds(self) -> tuple[float, float, float, float]:
        keys = self._all_keys()
        return (
            min(key.x for key in keys),
            min(key.y for key in keys),
            max(key.x + key.w for key in keys),
            max(key.y + key.h for key in keys),
        )

    def heightForWidth(self, width: int) -> int:
        left, top, right, bottom = self._bounds()
        return int((bottom - top) * (width - 16) / (right - left)) + 16

    def hasHeightForWidth(self) -> bool:
        return True

    def sizeHint(self) -> QSize:
        return QSize(900, self.heightForWidth(900))

    def _compute_rects(self) -> float:
        left, top, right, bottom = self._bounds()
        unit = min((self.width() - 16) / (right - left), (self.height() - 16) / (bottom - top))
        unit = max(8.0, unit)
        offset_x = (self.width() - (right - left) * unit) / 2 - left * unit
        offset_y = 8 - top * unit
        gap = max(1.5, unit * 0.07)
        self._rects = [
            (
                key,
                QRectF(
                    offset_x + key.x * unit + gap / 2,
                    offset_y + key.y * unit + gap / 2,
                    key.w * unit - gap,
                    key.h * unit - gap,
                ),
            )
            for key in self._all_keys()
        ]
        self._layout_size = self.size()
        self._unit = unit
        return unit

    def key_rect(self, code_or_cell: str | Cell) -> QRectF | None:
        """Widget rectangle of a key by evdev name or matrix cell (tests/hit checks)."""

        if not self._rects or self._layout_size != self.size():
            self._compute_rects()
        for key, rect in self._rects:
            if key.code == code_or_cell or key.matrix == code_or_cell:
                return rect
        return None

    def _key_at(self, point: QPointF) -> KeySpec | None:
        if not self._rects or self._layout_size != self.size():
            self._compute_rects()
        for key, rect in self._rects:
            if rect.contains(point):
                return key
        return None

    def lightable(self, key: KeySpec) -> bool:
        if key.matrix is None or self.matrix is None:
            return False
        return key.matrix[0] < self.matrix[0] and key.matrix[1] < self.matrix[1]

    # -- painting -----------------------------------------------------------

    def paintEvent(self, _event: QPaintEvent) -> None:
        unit = self._compute_rects()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        board = [rect for key, rect in self._rects if key.shape != "led"]
        if board:
            outline = board[0]
            for rect in board[1:]:
                outline = outline.united(rect)
            case = outline.adjusted(-unit * 0.25, -unit * 0.25, unit * 0.25, unit * 0.25)
            painter.setPen(QPen(QColor("#2a2a2a"), 1))
            painter.setBrush(QColor("#0f0f0f"))
            painter.drawRoundedRect(case, unit * 0.18, unit * 0.18)
        legend_size = max(7.0, min(13.0, unit * 0.27))
        legend_font = theme.font(legend_size, QFont.Weight.DemiBold, 0.3)
        summary_font = theme.font(max(7.0, min(10.5, unit * 0.21)), QFont.Weight.Medium)
        show_summary = unit >= 38
        if self._extras:
            first = next(rect for key, rect in self._rects if key.shape == "led")
            painter.setPen(QColor(theme.MUTED))
            painter.setFont(theme.font(11, QFont.Weight.DemiBold, 1.8))
            painter.drawText(QRectF(first.left(), first.top() - unit * 0.55, 400, unit * 0.45), Qt.AlignmentFlag.AlignVCenter, "UNDERGLOW / EXTRA LEDS")
        for key, rect in self._rects:
            if self.mode == MODE_CUSTOMIZE:
                self._paint_customize_key(painter, key, rect, unit, legend_font, summary_font, show_summary)
            else:
                self._paint_light_key(painter, key, rect, unit, legend_font)

    def _legend(self, painter: QPainter, key: KeySpec, rect: QRectF, color: QColor, font: QFont, *, top_only: bool = False) -> None:
        if not key.label or key.shape == "led" and key.label.startswith("R"):
            return
        painter.setPen(color)
        painter.setFont(font)
        flags = Qt.AlignmentFlag.AlignHCenter | (Qt.AlignmentFlag.AlignTop if top_only else Qt.AlignmentFlag.AlignVCenter)
        area = rect.adjusted(2, 3 if top_only else 0, -2, 0)
        text = key.label
        fitted = QFont(font)
        widest = max(text.split("\n"), key=len)
        while QFontMetricsF(fitted).horizontalAdvance(widest) > area.width() and fitted.pixelSize() > 6:
            fitted.setPixelSize(fitted.pixelSize() - 1)
        metrics = QFontMetricsF(fitted)
        if "\n" not in text and metrics.horizontalAdvance(text) > area.width():
            text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, area.width())
        painter.setFont(fitted)
        painter.drawText(area, flags, text)

    def _paint_light_key(self, painter: QPainter, key: KeySpec, rect: QRectF, unit: float, font: QFont) -> None:
        radius = max(2.0, unit * 0.1)
        if key.shape == "dial":
            self._paint_dial(painter, rect, QColor("#2a2a2a"), QColor(theme.MUTED))
            return
        if self.mode == MODE_PREVIEW:
            lit = self.lightable(key) or self.matrix is None and key.matrix is not None
            if self.preview is not None and lit:
                left, top, right, bottom = KEYBOARD_BOUNDS
                color = self.preview(key, (key.x - left) / (right - left), (key.y - top) / (bottom - top), self._time)
            else:
                color = QColor("#1a1a1a")
        elif self.lightable(key):
            color = QColor(*self.colors.get(key.matrix, self.background))  # type: ignore[arg-type]
        else:
            color = QColor("#161616")
        lit_key = color.value() > 30 and (self.mode == MODE_PREVIEW or self.lightable(key))
        if lit_key:
            glow = QColor(color)
            glow.setAlpha(60)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawRoundedRect(rect.adjusted(-unit * 0.06, -unit * 0.06, unit * 0.06, unit * 0.06), radius * 1.5, radius * 1.5)
        cap = QColor(color) if lit_key else QColor("#1b1b1b")
        if lit_key:
            cap.setAlpha(235)
        painter.setBrush(cap)
        border = QColor("#000000")
        selected = key.matrix is not None and key.matrix in self.selection and self.mode == MODE_LIGHTING and self.lightable(key)
        hover = self._hover is key and self.mode == MODE_LIGHTING and self.lightable(key)
        if selected:
            painter.setPen(QPen(QColor("#ffffff"), max(1.5, unit * 0.05), Qt.PenStyle.DashLine))
        elif hover:
            painter.setPen(QPen(QColor(theme.GREEN), 1.5))
        else:
            painter.setPen(QPen(border if lit_key else QColor("#2c2c2c"), 1))
        painter.drawRoundedRect(rect, radius, radius)
        if not lit_key and self.mode == MODE_LIGHTING and not self.lightable(key):
            # Not lightable: diagonal hatch mark.
            painter.setPen(QPen(QColor("#2e2e2e"), 1))
            painter.drawLine(rect.topLeft() + QPointF(radius, radius), rect.bottomRight() - QPointF(radius, radius))
        if key.shape != "led" or not key.label.startswith("R"):
            legend = QColor("#0a0a0a") if lit_key and _luminance(color) > 0.55 else QColor("#f0f0f0" if lit_key else "#5a5a5a")
            self._legend(painter, key, rect, legend, font)

    def _paint_dial(self, painter: QPainter, rect: QRectF, fill: QColor, ring: QColor) -> None:
        center = rect.center()
        radius = min(rect.width(), rect.height()) / 2
        painter.setPen(QPen(ring, 1.5))
        painter.setBrush(fill)
        painter.drawEllipse(center, radius, radius)
        painter.setPen(QPen(QColor("#555555"), 1))
        for index in range(12):
            painter.save()
            painter.translate(center)
            painter.rotate(index * 30)
            painter.drawLine(QPointF(0, -radius * 0.82), QPointF(0, -radius * 0.65))
            painter.restore()

    def _paint_customize_key(
        self,
        painter: QPainter,
        key: KeySpec,
        rect: QRectF,
        unit: float,
        legend_font: QFont,
        summary_font: QFont,
        show_summary: bool,
    ) -> None:
        radius = max(2.0, unit * 0.1)
        available = key.code is not None and (self.enabled_codes is None or key.code in self.enabled_codes)
        selected = available and key.code == self.selected_code
        hover = available and self._hover is key
        bound = key.code in self.bindings if key.code else False
        if selected:
            art.glow(painter, rect.center(), max(rect.width(), rect.height()) * 0.8, QColor(theme.GREEN), 70)
        if key.shape == "dial":
            self._paint_dial(painter, rect, QColor("#1f1f1f"), QColor(theme.GREEN if selected or hover else "#3a3a3a"))
        else:
            top = QColor("#242424" if hover or selected else "#1c1c1c")
            if not available:
                top = QColor("#121212")
            painter.setBrush(top)
            painter.setPen(QPen(QColor(theme.GREEN if selected else ("#5a5a5a" if hover else "#2f2f2f")), 2 if selected else 1))
            painter.drawRoundedRect(rect, radius, radius)
        legend_color = QColor("#ffffff" if selected else (theme.TEXT if available else "#444444"))
        summary = self.bindings.get(key.code, ("", ""))[0] if key.code else ""
        if bound and show_summary and summary and key.shape != "dial":
            self._legend(painter, key, rect, legend_color, legend_font, top_only=True)
            painter.setPen(QColor(theme.GREEN))
            painter.setFont(summary_font)
            metrics = QFontMetricsF(summary_font)
            text = metrics.elidedText(summary, Qt.TextElideMode.ElideRight, rect.width() - 4)
            painter.drawText(rect.adjusted(2, 0, -2, -3), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, text)
        else:
            self._legend(painter, key, rect, legend_color, legend_font)
        if bound:
            dot = QPointF(rect.right() - max(3.5, unit * 0.12), rect.top() + max(3.5, unit * 0.12))
            art.glow(painter, dot, max(5.0, unit * 0.2), QColor(theme.GREEN), 150)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.GREEN))
            painter.drawEllipse(dot, max(2.2, unit * 0.07), max(2.2, unit * 0.07))

    # -- interaction ------------------------------------------------------

    def event(self, event: object) -> bool:
        if isinstance(event, QHelpEvent) and event.type() == QHelpEvent.Type.ToolTip:
            key = self._key_at(QPointF(event.pos()))
            if key is not None:
                QToolTip.showText(event.globalPos(), self._tooltip(key), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)  # type: ignore[arg-type]

    def _tooltip(self, key: KeySpec) -> str:
        if self.mode == MODE_CUSTOMIZE:
            if key.code is None:
                return f"{key.label.replace(chr(10), ' ')} — not remappable"
            binding = self.bindings.get(key.code)
            return f"{key_name(key.code)}: {binding[1]}" if binding else f"{key_name(key.code)}: Default"
        if key.matrix is None or not self.lightable(key):
            return f"{key.label.replace(chr(10), ' ') or 'Space'} — not lightable"
        return f"{key.label.replace(chr(10), ' ') or 'Space'} · matrix row {key.matrix[0]}, col {key.matrix[1]}"

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        key = self._key_at(event.position())
        if key is not self._hover:
            self._hover = key
            self.update()
        if self._painting and key is not None and self.mode == MODE_LIGHTING:
            self.paint_keys([key])

    def leaveEvent(self, _event: object) -> None:
        self._hover = None
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        key = self._key_at(event.position())
        if key is None:
            return
        if self.mode == MODE_CUSTOMIZE:
            if key.code is not None and (self.enabled_codes is None or key.code in self.enabled_codes):
                self.keyClicked.emit(key.code)
            return
        if self.mode != MODE_LIGHTING or not self.lightable(key):
            return
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            assert key.matrix is not None
            self.selection ^= {key.matrix}
            self.update()
            return
        if modifiers & Qt.KeyboardModifier.ShiftModifier and self._anchor is not None:
            self.paint_keys(self.range_keys(self._anchor, key), replace_selection=True)
            return
        self._anchor = key
        self._painting = True
        self.selection = set()
        self.paint_keys([key])

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._painting = False

    def range_keys(self, start: KeySpec, end: KeySpec) -> list[KeySpec]:
        """Lightable keys whose centre lies in the rectangle spanned by two keys."""

        left = min(start.x, end.x)
        right = max(start.x + start.w, end.x + end.w)
        top = min(start.y, end.y)
        bottom = max(start.y + start.h, end.y + end.h)
        return [
            key
            for key in self._all_keys()
            if self.lightable(key)
            and left <= key.x + key.w / 2 <= right
            and top <= key.y + key.h / 2 <= bottom
        ]

    def paint_keys(self, keys: list[KeySpec], *, replace_selection: bool = False) -> None:
        cells = [key.matrix for key in keys if key.matrix is not None and self.lightable(key)]
        if not cells:
            return
        if replace_selection:
            self.selection = set(cells)
        else:
            self.selection.update(cells)
        changed = False
        for cell in cells:
            if self.colors.get(cell) != self.brush:
                self.colors[cell] = self.brush
                changed = True
        self.update()
        if changed:
            self.cellsPainted.emit()

    def select_all(self) -> None:
        self.selection = {key.matrix for key in self._all_keys() if key.matrix is not None and self.lightable(key)}
        self.update()

    def fill_selection(self) -> None:
        targets = self.selection or {key.matrix for key in self._all_keys() if key.matrix is not None and self.lightable(key)}
        for cell in targets:
            self.colors[cell] = self.brush
        self.update()
        self.cellsPainted.emit()

    def clear_cells(self) -> None:
        self.colors = {}
        self.selection = set()
        self.update()
        self.cellsPainted.emit()


class MouseView(QWidget):
    """Top view of an MMO mouse with callouts and a 12-button side plate."""

    keyClicked = Signal(str)

    _CANVAS = (-9.5, -0.6, 15.0, 13.6)  # left, top, right, bottom in units
    _BODY = QRectF(0, 0, 8, 13.3)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.enabled_codes: frozenset[str] | None = None
        self.bindings: dict[str, tuple[str, str]] = {}
        self.selected_code: str | None = None
        self._hover: str | None = None
        self._hotspots: list[tuple[KeySpec, QRectF]] = []
        self._callout_boxes: dict[str | None, QRectF] = {}

    def sizeHint(self) -> QSize:
        return QSize(820, 440)

    def _transform(self) -> tuple[float, float, float]:
        left, top, right, bottom = self._CANVAS
        unit = min((self.width() - 16) / (right - left), (self.height() - 16) / (bottom - top))
        offset_x = (self.width() - (right - left) * unit) / 2 - left * unit
        offset_y = (self.height() - (bottom - top) * unit) / 2 - top * unit
        return unit, offset_x, offset_y

    def _map(self, rect: QRectF) -> QRectF:
        unit, offset_x, offset_y = self._transform()
        return QRectF(offset_x + rect.x() * unit, offset_y + rect.y() * unit, rect.width() * unit, rect.height() * unit)

    def _grid_rect(self, key: KeySpec) -> QRectF:
        return QRectF(10.2 + key.x * 1.45, 2.2 + key.y * 1.45, 1.3, 1.3)

    def hotspot(self, code: str) -> QRectF | None:
        self._layout()
        for key, rect in self._hotspots:
            if key.code == code:
                return rect
        return None

    def _layout(self) -> None:
        spots: list[tuple[KeySpec, QRectF]] = []
        for key in MOUSE_TOP_BUTTONS:
            spots.append((key, self._map(QRectF(key.x, key.y, key.w, key.h))))
        for key in MOUSE_GRID:
            spots.append((key, self._map(self._grid_rect(key))))
        self._hotspots = spots

    def _available(self, code: str | None) -> bool:
        return code is not None and (self.enabled_codes is None or code in self.enabled_codes)

    def paintEvent(self, _event: QPaintEvent) -> None:
        self._layout()
        unit, _x, _y = self._transform()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = self._map(self._BODY)
        art.glow(painter, QPointF(body.center().x(), body.bottom()), body.width() * 0.8, QColor(theme.GREEN), 35)
        outline = art.mouse_outline(body)
        painter.setPen(QPen(QColor("#3c3c3c"), 1.2))
        painter.setBrush(QColor("#161616"))
        painter.drawPath(outline)
        # Button split and the seam between buttons and palm.
        painter.setPen(QPen(QColor("#2e2e2e"), 1.5))
        top_center = self._map(QRectF(4.0, 0.0, 0, 0)).topLeft()
        seam = self._map(QRectF(0.0, 5.7, 8.0, 0))
        painter.drawLine(top_center + QPointF(0, 2), QPointF(top_center.x(), seam.top()))
        painter.drawLine(QPointF(seam.left() + seam.width() * 0.06, seam.top()), QPointF(seam.right() - seam.width() * 0.03, seam.top()))
        # Palm mark.
        mark = self._map(QRectF(2.9, 8.6, 2.2, 2.2))
        art.glow(painter, mark.center(), mark.width(), QColor(theme.GREEN), 80)
        art.draw_mark(painter, mark, theme.GREEN)
        # Side plate panel.
        plate = self._map(QRectF(9.7, 0.6, 5.2, 8.0))
        painter.setPen(QPen(QColor("#2c2c2c"), 1))
        painter.setBrush(QColor("#121212"))
        painter.drawRoundedRect(plate, 6, 6)
        painter.setPen(QColor(theme.MUTED))
        painter.setFont(theme.font(11, QFont.Weight.DemiBold, 1.8))
        painter.drawText(QRectF(plate.left(), plate.top() + 6, plate.width(), 18), Qt.AlignmentFlag.AlignHCenter, "SIDE PLATE · 12")
        legend = theme.font(max(9.0, min(14.0, unit * 0.42)), QFont.Weight.DemiBold)
        small = theme.font(max(7.5, min(10.0, unit * 0.26)), QFont.Weight.Medium)
        for key, rect in self._hotspots:
            self._paint_hotspot(painter, key, rect, legend, small, unit)
        self._paint_callouts(painter, unit)

    def _paint_hotspot(self, painter: QPainter, key: KeySpec, rect: QRectF, legend: QFont, small: QFont, unit: float) -> None:
        available = self._available(key.code)
        selected = available and key.code == self.selected_code
        hover = available and key.code == self._hover
        bound = key.code in self.bindings if key.code else False
        accent = QColor(theme.GREEN)
        if key.shape in ("key",) and key in MOUSE_TOP_BUTTONS:
            # Left/right buttons: translucent overlay inside the shell.
            if selected or hover:
                overlay = QColor(theme.GREEN)
                overlay.setAlpha(60 if selected else 30)
                painter.setPen(QPen(accent if selected else QColor("#4a4a4a"), 1.5))
                painter.setBrush(overlay)
                painter.drawRoundedRect(rect, unit * 0.6, unit * 0.6)
            painter.setPen(QColor("#ffffff" if selected else theme.MUTED))
            painter.setFont(theme.font(11, QFont.Weight.DemiBold, 1.5))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, key.label)
        elif key.shape == "wheel":
            painter.setPen(QPen(accent if selected or hover else QColor("#4a4a4a"), 1.5))
            painter.setBrush(QColor(theme.GREEN if selected else "#2a2a2a"))
            painter.drawRoundedRect(rect, rect.width() / 2, rect.width() / 2)
        elif key.shape == "side":
            painter.setPen(QPen(accent if selected or hover else QColor("#4a4a4a"), 1.5))
            painter.setBrush(QColor("#1c241a" if selected else "#202020"))
            painter.drawRoundedRect(rect, rect.width() / 2, rect.width() / 2)
        else:
            if selected:
                art.glow(painter, rect.center(), rect.width(), accent, 80)
            painter.setPen(QPen(accent if selected else QColor("#5a5a5a" if hover else "#2f2f2f"), 2 if selected else 1))
            painter.setBrush(QColor("#242424" if hover or selected else "#1c1c1c"))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QColor("#ffffff" if selected else theme.TEXT))
            painter.setFont(legend)
            summary = self.bindings.get(key.code or "", ("", ""))[0]
            if bound and summary:
                painter.drawText(rect.adjusted(0, 3, 0, 0), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, key.label)
                painter.setPen(accent)
                painter.setFont(small)
                metrics = QFontMetricsF(small)
                painter.drawText(rect.adjusted(2, 0, -2, -3), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, metrics.elidedText(summary, Qt.TextElideMode.ElideRight, rect.width() - 4))
            else:
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, key.label)
        if bound:
            dot = QPointF(rect.right() - 5, rect.top() + 5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(dot, 2.6, 2.6)

    def _paint_callouts(self, painter: QPainter, unit: float) -> None:
        """Synapse-style label boxes on the left with leader lines."""

        box_left = self._map(QRectF(-9.3, 0, 0, 0)).left()
        box_width = 6.6 * unit
        for index, key in enumerate(MOUSE_TOP_BUTTONS):
            rect = next(spot for spot_key, spot in self._hotspots if spot_key is key)
            box = QRectF(box_left, self._map(QRectF(0, 0.6 + index * 2.3, 0, 0)).top(), box_width, max(40.0, 1.6 * unit))
            selected = key.code == self.selected_code
            painter.setPen(QPen(QColor(theme.GREEN if selected else "#3a3a3a"), 1))
            painter.drawLine(QPointF(box.right(), box.center().y()), QPointF(box.right() + unit * 0.8, box.center().y()))
            painter.drawLine(QPointF(box.right() + unit * 0.8, box.center().y()), rect.center())
            painter.setBrush(QColor("#1c241a" if selected else "#181818"))
            painter.drawRect(box)
            painter.setPen(QColor(theme.MUTED))
            painter.setFont(theme.font(10, QFont.Weight.DemiBold, 1.5))
            painter.drawText(box.adjusted(10, 4, -6, 0), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, key_name(key.code or "").upper())
            binding = self.bindings.get(key.code or "")
            painter.setPen(QColor(theme.GREEN if binding else theme.TEXT))
            painter.setFont(theme.font(13, QFont.Weight.DemiBold))
            text = binding[1] if binding else "Default"
            metrics = QFontMetricsF(painter.font())
            painter.drawText(box.adjusted(10, 0, -6, -5), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, metrics.elidedText(text, Qt.TextElideMode.ElideRight, box.width() - 16))
            self._callout_boxes[key.code] = box

    def _code_at(self, point: QPointF) -> str | None:
        self._layout()
        for key, rect in reversed(self._hotspots):
            if rect.contains(point) and self._available(key.code):
                return key.code
        for code, box in self._callout_boxes.items():
            if box.contains(point) and self._available(code):
                return code
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        code = self._code_at(event.position())
        if code != self._hover:
            self._hover = code
            self.setCursor(Qt.CursorShape.PointingHandCursor if code else Qt.CursorShape.ArrowCursor)
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        code = self._code_at(event.position())
        if code is not None and event.button() == Qt.MouseButton.LeftButton:
            self.keyClicked.emit(code)

    def event(self, event: object) -> bool:
        if isinstance(event, QHelpEvent) and event.type() == QHelpEvent.Type.ToolTip:
            code = self._code_at(QPointF(event.pos()))
            if code is not None:
                binding = self.bindings.get(code)
                QToolTip.showText(event.globalPos(), f"{key_name(code)}: {binding[1] if binding else 'Default'}", self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)  # type: ignore[arg-type]


__all__ = ["KeyboardView", "MODE_CUSTOMIZE", "MODE_LIGHTING", "MODE_PREVIEW", "MouseView"]
