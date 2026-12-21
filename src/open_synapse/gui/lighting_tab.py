"""LIGHTING tab: quick effects, brightness and the per-key (ADVANCED) editor."""

from __future__ import annotations

import colorsys
import math
import time

from PySide6.QtCore import QPointF, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QButtonGroup, QStackedWidget, QWidget

from ..client import BACKEND_LIGHTING, EffectInfo, LightingInfo
from . import art, theme
from .context import AppContext
from .layouts import KeySpec
from .lighting_model import (
    GREEN,
    RGB,
    EffectCard,
    available_cards,
    card_for_effect,
    hardware_effect,
    per_key_cells,
    per_key_effect,
    rgb_from_json,
    slider_to_speed,
    speed_maximum,
    speed_to_slider,
)
from .state import KIND_KEYBOARD, DevicePageState, is_laptop
from .views import MODE_LIGHTING, MODE_PREVIEW, KeyboardView
from .widgets import (
    ColorSwatch,
    EffectCard as EffectCardButton,
    FlowLayout,
    NeonSlider,
    Segmented,
    UnavailableState,
    button,
    hbox,
    panel,
    transparent,
    vbox,
)

DEBOUNCE_MS = 150
_ECHO_WINDOW = 1.5


def _hsv(hue: float, value: float = 1.0) -> QColor:
    red, green, blue = colorsys.hsv_to_rgb(hue % 1.0, 1.0, max(0.0, min(1.0, value)))
    return QColor(round(red * 255), round(green * 255), round(blue * 255))


def _scaled(rgb: RGB, factor: float) -> QColor:
    factor = max(0.0, min(1.0, factor))
    return QColor(round(rgb[0] * factor), round(rgb[1] * factor), round(rgb[2] * factor))


def preview_function(effect_id: str, primary: RGB, secondary: RGB, direction: str):  # noqa: ANN201
    """Return ``(key, x, y, t) -> QColor`` approximating the hardware effect."""

    sign = -1.0 if direction == "left" else 1.0

    def color(key: KeySpec, x: float, y: float, t: float) -> QColor:
        seed = (hash((key.x, key.y)) & 0xFFFF) / 0xFFFF
        if effect_id == "static":
            return QColor(*primary)
        if effect_id == "spectrum":
            return _hsv(t * 0.08)
        if effect_id == "wave":
            return _hsv(x * 0.9 - sign * t * 0.25)
        if effect_id.startswith("breathing"):
            phase = 0.5 + 0.5 * math.sin(t * 2.2)
            cycle = int(t * 2.2 / math.tau)
            if effect_id == "breathing_dual":
                return _scaled(primary if cycle % 2 == 0 else secondary, phase)
            if effect_id == "breathing_random":
                hue = (cycle * 0.37) % 1.0
                return _hsv(hue, phase)
            return _scaled(primary, phase)
        if effect_id.startswith("starlight"):
            twinkle = max(0.0, math.sin(t * 2.0 + seed * 40.0)) ** 6
            if effect_id == "starlight_random":
                return _hsv(seed, twinkle)
            base = secondary if effect_id == "starlight_dual" and seed > 0.5 else primary
            return _scaled(base, twinkle)
        if effect_id == "reactive":
            lit = max(0.0, 1.0 - ((t * 0.7 + seed * 5.0) % 3.0))
            return _scaled(primary, lit)
        if effect_id.startswith("ripple"):
            distance = math.hypot((x - 0.45) * 2.4, (y - 0.5) * 1.0)
            ring = max(0.0, 1.0 - abs(distance - (t * 0.8) % 2.0) * 3.0)
            if effect_id == "ripple_random":
                return _hsv(distance * 0.5 + t * 0.1, ring)
            return _scaled(primary, ring)
        return QColor("#141414")

    return color


class DeviceGlowPreview(QWidget):
    """Large device illustration tinted by the current effect (non-matrix devices)."""

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._function = None
        self._time = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self.setMinimumHeight(220)

    def setPreview(self, function, animated: bool) -> None:  # noqa: ANN001
        self._function = function
        if animated:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        if self.isVisible():
            self._time += 0.05
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        probe = KeySpec("", None, 0.0, 0.0)
        color = self._function(probe, 0.5, 0.5, self._time) if self._function else QColor(theme.FAINT)
        if color.value() < 25:
            color = QColor("#333333")
        rect = QRectF(self.rect()).adjusted(24, 16, -24, -16)
        art.glow(painter, QPointF(rect.center().x(), rect.bottom() - rect.height() * 0.2), rect.height() * 0.7, color, 70)
        art.draw_device(painter, rect, self._kind, color)


class LightingTab(QWidget):
    def __init__(self, ctx: AppContext, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._state = state
        self._info: LightingInfo | None = None
        self._built = False
        self._last_sent = 0.0
        self._syncing = False
        self._primary: RGB = GREEN
        self._secondary: RGB = (0, 140, 255)
        self._direction = "right"
        self._speed_position = 2
        self._card_key: str | None = None
        self._effect_id: str | None = None
        self._mode = "quick"
        self._cards: dict[str, EffectCardButton] = {}
        self._available_cards: dict[str, EffectCard] = {}
        self._effect_timer = QTimer(self)
        self._effect_timer.setSingleShot(True)
        self._effect_timer.setInterval(DEBOUNCE_MS)
        self._effect_timer.timeout.connect(self._send_effect)
        self._brightness_timer = QTimer(self)
        self._brightness_timer.setSingleShot(True)
        self._brightness_timer.setInterval(DEBOUNCE_MS)
        self._brightness_timer.timeout.connect(self._send_brightness)
        self._root = vbox(self, spacing=16)
        if not ctx.has(BACKEND_LIGHTING):
            self._root.addWidget(
                UnavailableState(
                    "Lighting backend not available",
                    "The running open-synapse daemon does not provide lighting control yet. "
                    "Update and restart open-synapse.service to change colours and effects.",
                    self,
                )
            )
            return
        self._loading = theme.label("Loading lighting…", "muted", self)
        self._root.addWidget(self._loading)
        self._root.addStretch()
        ctx.lightingChanged.connect(self._remote_change)
        self.reload()

    # -- loading -------------------------------------------------------------

    def reload(self) -> None:
        self._ctx.call(
            self._ctx.client.get_lighting(self._state.path),  # type: ignore[attr-defined]
            self._loaded,
            owner=self,
            on_error=self._failed,
        )

    def _failed(self, error: Exception) -> None:
        if not self._built:
            self._loading.setText(f"Lighting is unavailable for this device: {error}")
            self._loading.setWordWrap(True)
        else:
            self._ctx.toast(str(error), "error")

    def _remote_change(self, path: str) -> None:
        if path != self._state.path or not self._built:
            return
        if self._effect_timer.isActive() or self._brightness_timer.isActive():
            return
        if time.monotonic() - self._last_sent < _ECHO_WINDOW:
            return
        self.reload()

    def _loaded(self, result: object) -> None:
        info = result
        assert isinstance(info, LightingInfo)
        self._info = info
        if not self._built:
            self._build(info)
            self._built = True
        self._sync_from(info)

    # -- construction --------------------------------------------------------

    def _build(self, info: LightingInfo) -> None:
        self._loading.hide()
        while self._root.count():
            item = self._root.takeAt(0)
            if item.widget() is not None and item.widget() is not self._loading:
                item.widget().deleteLater()
        top = hbox(spacing=16)
        has_advanced = (
            info.per_key
            and info.matrix is not None
            and self._state.kind == KIND_KEYBOARD
            and not is_laptop(self._state.name)
        )
        if has_advanced:
            self._mode_switch = Segmented((("quick", "Quick effects"), ("advanced", "Advanced")), self)
            self._mode_switch.setObjectName("lightingMode")
            self._mode_switch.changed.connect(self.set_mode)
            top.addWidget(self._mode_switch)
        else:
            top.addWidget(theme.label("Quick effects", "section", self))
        top.addStretch()
        if info.brightness is not None:
            top.addWidget(theme.label("Brightness", "section", self))
            self._brightness = NeonSlider(0, 100, info.brightness, self, suffix="%")
            self._brightness.setObjectName("brightness")
            self._brightness.setFixedWidth(280)
            self._brightness.valueChanged.connect(lambda _value: self._schedule_brightness())
            top.addWidget(self._brightness)
        else:
            self._brightness = None
        self._root.addLayout(top)

        self._stack = QStackedWidget(self)
        self._stack.addWidget(self._build_quick(info))
        if has_advanced:
            self._stack.addWidget(self._build_advanced(info))
        self._root.addWidget(self._stack, 1)

    def _build_quick(self, info: LightingInfo) -> QWidget:
        page = transparent(self)
        layout = vbox(page, spacing=16)
        preview_panel = panel(page)
        preview_layout = vbox(preview_panel, margins=(16, 16, 16, 16))
        if self._state.kind == KIND_KEYBOARD:
            self._preview = KeyboardView(MODE_PREVIEW, preview_panel)
            self._preview.setMatrix(info.matrix)
            self._preview.setMinimumHeight(190)
            self._preview.setMaximumHeight(210)
        else:
            self._preview = DeviceGlowPreview(self._state.kind, preview_panel)
        preview_layout.addWidget(self._preview)
        layout.addWidget(preview_panel)

        cards_panel = panel(page)
        cards_layout = vbox(cards_panel, margins=(20, 16, 20, 20), spacing=12)
        cards_layout.addWidget(theme.label("Effect", "section", cards_panel))
        flow_host = transparent(cards_panel)
        flow = FlowLayout(flow_host, spacing=10)
        group = QButtonGroup(self)
        group.setExclusive(True)
        for card in available_cards(info.effects):
            self._available_cards[card.key] = card
            card_button = EffectCardButton(card.key, card.title, flow_host)
            card_button.clicked.connect(lambda _checked=False, key=card.key: self.select_card(key))
            group.addButton(card_button)
            flow.addWidget(card_button)
            self._cards[card.key] = card_button
        cards_layout.addWidget(flow_host)

        self._options = transparent(cards_panel)
        self._options_layout = hbox(self._options, spacing=28)
        cards_layout.addWidget(self._options)
        layout.addWidget(cards_panel)
        layout.addStretch()
        return page

    def _build_advanced(self, info: LightingInfo) -> QWidget:
        page = transparent(self)
        layout = vbox(page, spacing=12)
        box = panel(page)
        box_layout = vbox(box, margins=(20, 16, 20, 20), spacing=14)
        tools = hbox(spacing=12)
        tools.addWidget(theme.label("Brush", "small", box))
        self._brush = ColorSwatch(GREEN, box, caption="Brush colour")
        self._brush.setObjectName("brushColor")
        self._brush.colorChanged.connect(self._set_brush)
        tools.addWidget(self._brush)
        tools.addSpacing(8)
        tools.addWidget(theme.label("Background", "small", box))
        self._background = ColorSwatch((0, 0, 0), box, caption="Background colour")
        self._background.setObjectName("backgroundColor")
        self._background.colorChanged.connect(self._set_background)
        tools.addWidget(self._background)
        tools.addSpacing(16)
        tools.addWidget(button("Select all", box, name="selectAllKeys", on_click=lambda: self._editor.select_all()))
        tools.addWidget(button("Fill", box, name="fillKeys", on_click=lambda: self._editor.fill_selection()))
        tools.addWidget(button("Clear", box, danger=True, name="clearKeys", on_click=lambda: self._editor.clear_cells()))
        tools.addStretch()
        box_layout.addLayout(tools)
        self._editor = KeyboardView(MODE_LIGHTING, box)
        self._editor.setObjectName("perKeyEditor")
        self._editor.setMatrix(info.matrix)
        self._editor.setMinimumHeight(300)
        self._editor.cellsPainted.connect(self._schedule_effect)
        box_layout.addWidget(self._editor, 1)
        hint = theme.label(
            "Click or drag to paint · Shift-click paints a range · Ctrl-click selects · "
            "FILL paints the selection (or every key) · crossed keys have no LED",
            "muted",
            box,
            upper=False,
        )
        hint.setWordWrap(True)
        box_layout.addWidget(hint)
        layout.addWidget(box, 1)
        return page

    # -- syncing from daemon state -------------------------------------------

    def _sync_from(self, info: LightingInfo) -> None:
        self._syncing = True
        if self._brightness is not None and info.brightness is not None:
            self._brightness.setValue(info.brightness)
        effect = info.effect or {}
        if effect.get("type") == "per_key" and hasattr(self, "_editor"):
            cells, background = per_key_cells(effect)
            self._editor.colors = cells
            self._editor.background = background or (0, 0, 0)
            self._background.setColor(self._editor.background)
            self._editor.update()
            self._mode_switch.setCurrent("advanced")
            self._mode = "advanced"
            self._stack.setCurrentIndex(1)
            if self._card_key is None and self._available_cards:
                self._card_key = "static" if "static" in self._available_cards else next(iter(self._available_cards))
                self._effect_id = self._available_cards[self._card_key].variants[0][0]
        elif effect.get("type") == "hardware":
            effect_id = str(effect.get("effect"))
            self._effect_id = effect_id
            self._card_key = card_for_effect(effect_id)
            self._primary = rgb_from_json(effect.get("color"), self._primary)
            self._secondary = rgb_from_json(effect.get("secondary_color"), self._secondary)
            direction = effect.get("direction")
            if direction in ("left", "right"):
                self._direction = str(direction)
            speed = effect.get("speed")
            self._speed_position = speed_to_slider(effect_id, speed if isinstance(speed, int) else None)
            if hasattr(self, "_mode_switch"):
                self._mode_switch.setCurrent("quick")
                self._mode = "quick"
                self._stack.setCurrentIndex(0)
        elif self._available_cards and self._card_key is None:
            self._card_key = next(iter(self._available_cards))
            self._effect_id = self._available_cards[self._card_key].variants[0][0]
        if self._card_key in self._cards:
            self._cards[self._card_key].setChecked(True)
        self._rebuild_options()
        self._update_preview()
        self._syncing = False

    # -- quick effect controls -----------------------------------------------

    def effect_info(self) -> EffectInfo | None:
        if self._info is None or self._effect_id is None:
            return None
        return self._info.effect_info(self._effect_id)

    def select_card(self, key: str) -> None:
        card = self._available_cards.get(key)
        if card is None:
            return
        if key != self._card_key:
            self._card_key = key
            self._effect_id = card.variants[0][0]
            self._speed_position = speed_to_slider(self._effect_id, None)
        self._cards[key].setChecked(True)
        self._rebuild_options()
        self._update_preview()
        self._schedule_effect()

    def select_variant(self, effect_id: str) -> None:
        self._effect_id = effect_id
        self._speed_position = min(self._speed_position, speed_maximum(effect_id))
        self._rebuild_options()
        self._update_preview()
        self._schedule_effect()

    def _rebuild_options(self) -> None:
        while self._options_layout.count():
            item = self._options_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        card = self._available_cards.get(self._card_key or "")
        info = self.effect_info()
        if card is None or info is None:
            return

        def column(title: str) -> tuple[QWidget, object]:
            holder = transparent(self._options)
            holder_layout = vbox(holder, spacing=8)
            holder_layout.addWidget(theme.label(title, "section", holder))
            return holder, holder_layout

        if len(card.variants) > 1:
            holder, holder_layout = column("Type")
            variants = Segmented(card.variants, holder)
            variants.setObjectName("effectVariant")
            variants.setCurrent(info.id)
            variants.changed.connect(self.select_variant)
            holder_layout.addWidget(variants)  # type: ignore[attr-defined]
            self._options_layout.addWidget(holder)
        if info.colors >= 1:
            holder, holder_layout = column("Colour" if info.colors == 1 else "Colours")
            row = hbox(spacing=10)
            primary = ColorSwatch(self._primary, holder, size=36, caption="Primary colour")
            primary.setObjectName("primaryColor")
            primary.colorChanged.connect(self._set_primary)
            row.addWidget(primary)
            if info.colors == 2:
                secondary = ColorSwatch(self._secondary, holder, size=36, caption="Secondary colour")
                secondary.setObjectName("secondaryColor")
                secondary.colorChanged.connect(self._set_secondary)
                row.addWidget(secondary)
            row.addStretch()
            holder_layout.addLayout(row)  # type: ignore[attr-defined]
            self._options_layout.addWidget(holder)
        if info.speed:
            holder, holder_layout = column("Speed")
            maximum = speed_maximum(info.id)
            labels = {1: "SLOW", maximum: "FAST"}
            if maximum == 3:
                labels[2] = "MEDIUM"
            elif maximum == 4:
                labels.update({2: "MEDIUM", 3: "QUICK"})
            speed = NeonSlider(1, maximum, self._speed_position, holder, formatter=lambda value: labels.get(value, str(value)))
            speed.setObjectName("effectSpeed")
            speed.setFixedWidth(240)
            speed.valueChanged.connect(self._set_speed)
            holder_layout.addWidget(speed)  # type: ignore[attr-defined]
            self._options_layout.addWidget(holder)
        if info.direction:
            holder, holder_layout = column("Direction")
            direction = Segmented((("left", "◀  Left"), ("right", "Right  ▶")), holder)
            direction.setObjectName("waveDirection")
            direction.setCurrent(self._direction)
            direction.changed.connect(self._set_direction)
            holder_layout.addWidget(direction)  # type: ignore[attr-defined]
            self._options_layout.addWidget(holder)
        if info.colors == 0 and not info.speed and not info.direction and len(card.variants) == 1:
            note = theme.label(
                "This effect has no options." if info.id != "none" else "Lighting is switched off.",
                "muted",
                self._options,
                upper=False,
            )
            self._options_layout.addWidget(note)
        self._options_layout.addStretch()

    def _set_primary(self, color: RGB) -> None:
        self._primary = color
        self._update_preview()
        self._schedule_effect()

    def _set_secondary(self, color: RGB) -> None:
        self._secondary = color
        self._update_preview()
        self._schedule_effect()

    def _set_speed(self, position: int) -> None:
        self._speed_position = position
        self._schedule_effect()

    def _set_direction(self, direction: str) -> None:
        self._direction = direction
        self._update_preview()
        self._schedule_effect()

    def _update_preview(self) -> None:
        if self._effect_id is None:
            return
        function = preview_function(self._effect_id, self._primary, self._secondary, self._direction)
        self._preview.setPreview(function, self._effect_id not in ("static", "none"))

    # -- per-key ---------------------------------------------------------------

    def _set_brush(self, color: RGB) -> None:
        self._editor.brush = color

    def _set_background(self, color: RGB) -> None:
        self._editor.background = color
        self._editor.update()
        self._schedule_effect()

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self._stack.setCurrentIndex(1 if mode == "advanced" else 0)
        if not self._syncing:
            self._schedule_effect()

    # -- applying ---------------------------------------------------------------

    def current_effect(self) -> dict[str, object] | None:
        if self._mode == "advanced":
            return per_key_effect(self._editor.colors, self._editor.background)
        info = self.effect_info()
        if info is None:
            return None
        speed = slider_to_speed(info.id, self._speed_position) if info.speed else None
        return hardware_effect(info, primary=self._primary, secondary=self._secondary, speed=speed, direction=self._direction)

    def _schedule_effect(self) -> None:
        if not self._syncing:
            self._effect_timer.start()

    def _schedule_brightness(self) -> None:
        if not self._syncing:
            self._brightness_timer.start()

    def _send_effect(self) -> None:
        effect = self.current_effect()
        if effect is None:
            return
        self._last_sent = time.monotonic()
        self._ctx.call(
            self._ctx.client.set_effect(self._state.path, effect),  # type: ignore[attr-defined]
            owner=self,
        )

    def _send_brightness(self) -> None:
        if self._brightness is None:
            return
        self._last_sent = time.monotonic()
        self._ctx.call(
            self._ctx.client.set_brightness(self._state.path, self._brightness.value()),  # type: ignore[attr-defined]
            owner=self,
        )

    def flush(self) -> None:
        """Send pending debounced changes now (used when leaving the tab)."""

        if self._effect_timer.isActive():
            self._effect_timer.stop()
            self._send_effect()
        if self._brightness_timer.isActive():
            self._brightness_timer.stop()
            self._send_brightness()


__all__ = ["DeviceGlowPreview", "LightingTab", "preview_function"]
