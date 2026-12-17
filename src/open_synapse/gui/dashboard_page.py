"""DASHBOARD page: overview of daemon, profile, engine and devices."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

from ..client import ALL_BACKENDS, BACKEND_INPUT, BACKEND_PROFILES, backend_label
from . import art, theme
from .context import AppContext
from .state import DevicePageState, _format_dpi_pair
from .widgets import FlowLayout, button, hbox, panel, transparent, vbox


class _Art(QWidget):
    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(150, 84)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        art.draw_device(painter, QRectF(self.rect()).adjusted(4, 4, -4, -4), self._kind)


class _Battery(QWidget):
    def __init__(self, percent: float | None, charging: bool | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._percent = percent
        self._charging = charging
        self.setFixedSize(40, 16)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        art.draw_battery(painter, QRectF(0, 1, 38, 14), self._percent, self._charging)


def _stat_card(parent: QWidget, title: str, value: str, detail: str, color: str = theme.TEXT, name: str = "") -> QWidget:
    card = panel(parent)
    card.setMinimumWidth(220)
    card.setFixedHeight(124)
    if name:
        card.setObjectName("panel")
        card.setProperty("statName", name)
    layout = vbox(card, margins=(20, 16, 20, 16), spacing=6)
    layout.addWidget(theme.label(title, "section", card))
    value_label = theme.label(value, "value", card, upper=True)
    value_label.setStyleSheet(f"color: {color}; background: transparent;")
    value_label.setObjectName(f"stat_{name}" if name else "")
    layout.addWidget(value_label)
    detail_label = theme.label(detail, "muted", card, upper=False)
    detail_label.setWordWrap(True)
    layout.addWidget(detail_label)
    layout.addStretch()
    return card


class DashboardPage(QWidget):
    def __init__(self, ctx: AppContext, open_device: Callable[[str], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._open_device = open_device
        self._root = vbox(self, margins=(32, 24, 32, 24), spacing=16)
        for signal in (ctx.devicesChanged, ctx.profileStateChanged, ctx.inputChanged, ctx.backendsChanged):
            signal.connect(self.rebuild)
        self.rebuild()

    def rebuild(self) -> None:
        while self._root.count():
            item = self._root.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                self._drop(item.layout())
        self._root.addWidget(theme.label("Dashboard", "title", self))
        stats_host = transparent(self)
        stats = hbox(stats_host, spacing=16)
        ctx = self._ctx
        available = ctx.available
        if not ctx.connected:
            daemon = ("Connecting", theme.MUTED, "Contacting the open-synapse daemon…")
        elif not available:
            daemon = ("Offline", theme.DANGER, ctx.connection_error or "Daemon unreachable.")
        elif available == ALL_BACKENDS:
            daemon = ("Online", theme.GREEN, "Lighting, profiles and input services are running.")
        else:
            missing = ", ".join(backend_label(name) for name in sorted(ALL_BACKENDS - available))
            daemon = ("Partial", theme.WARNING, f"Missing: {missing}.")
        stats.addWidget(_stat_card(stats_host, "Daemon", daemon[0], daemon[2], daemon[1], "daemon"), 1)
        state = ctx.profile_state
        if state is not None and state.active_profile is not None:
            profile = (state.active_profile.name, f"{len(state.bindings)} assignments · {len(state.macros)} macros · {len(state.profiles)} profiles")
        else:
            profile = ("—", "Profiles backend not available." if BACKEND_PROFILES not in available else "Loading…")
        stats.addWidget(_stat_card(stats_host, "Active profile", profile[0], profile[1], name="profile"), 1)
        engine = ctx.engine
        if engine is None:
            engine_card = ("—", theme.MUTED, "Input backend not available." if BACKEND_INPUT not in available else "Loading…")
        elif engine.error:
            engine_card = ("Error", theme.DANGER, engine.error)
        elif engine.enabled:
            engine_card = ("Active", theme.GREEN, f"Remapping {len(engine.grabbed)} input device(s).")
        else:
            engine_card = ("Disabled", theme.MUTED, "Keys and buttons behave normally.")
        stats.addWidget(_stat_card(stats_host, "Input engine", engine_card[0], engine_card[2], engine_card[1], "engine"), 1)
        count = len(ctx.devices)
        stats.addWidget(_stat_card(stats_host, "Devices", str(count), "Connected OpenRazer devices.", name="devices"), 1)
        self._root.addWidget(stats_host)
        self._root.addWidget(theme.label("Connected devices", "section", self))
        grid_host = transparent(self)
        grid = FlowLayout(grid_host, spacing=16)
        for device_state, _raw in ctx.devices:
            grid.addWidget(self._device_card(grid_host, device_state))
        self._root.addWidget(grid_host)
        self._root.addStretch()

    def _drop(self, layout: object) -> None:
        while layout.count():  # type: ignore[attr-defined]
            item = layout.takeAt(0)  # type: ignore[attr-defined]
            if item.widget() is not None:
                item.widget().deleteLater()

    def _device_card(self, parent: QWidget, state: DevicePageState) -> QWidget:
        card = panel(parent)
        card.setFixedSize(360, 176)
        layout = hbox(card, margins=(16, 16, 20, 16), spacing=16)
        layout.addWidget(_Art(state.kind, card), 0, Qt.AlignmentFlag.AlignVCenter)
        info = vbox(spacing=6)
        name = theme.label(state.name, "label", card, upper=True)
        name.setWordWrap(True)
        info.addWidget(name)
        info.addWidget(theme.label(state.kind, "small", card))
        if state.battery is not None:
            row = hbox(spacing=8)
            row.addWidget(_Battery(state.battery.percent, state.battery.is_charging, card))
            percent = "—" if state.battery.percent is None else f"{round(state.battery.percent)}%"
            row.addWidget(theme.label(percent + (" · charging" if state.battery.is_charging else ""), "muted", card, upper=False))
            row.addStretch()
            info.addLayout(row)
        if state.performance is not None:
            parts = []
            if state.performance.dpi is not None:
                parts.append(_format_dpi_pair(state.performance.dpi.dpi_x, state.performance.dpi.dpi_y))
            if state.performance.polling_rate is not None and state.performance.polling_rate.poll_rate:
                parts.append(f"{state.performance.polling_rate.poll_rate:,} Hz")
            if parts:
                info.addWidget(theme.label("  ·  ".join(parts), "muted", card, upper=False))
        info.addStretch()
        info.addWidget(button("Configure", card, on_click=lambda path=state.path: self._open_device(path)), 0, Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(info, 1)
        return card


__all__ = ["DashboardPage"]
