"""DEVICES page: device tile rail, device header and Synapse-style sub tabs."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QLabel, QScrollArea, QStackedWidget, QWidget

from . import art, theme
from .audio_tab import AudioTab
from .camera_tab import CameraTab
from .context import AppContext
from .customize_tab import CustomizeTab
from .lighting_tab import LightingTab
from .performance_tab import PerformanceTab
from .state import (
    TAB_AUDIO,
    TAB_CAMERA,
    TAB_CUSTOMIZE,
    TAB_INFO,
    TAB_LIGHTING,
    TAB_PERFORMANCE,
    TAB_POWER,
    DevicePageState,
    _format_battery,
    _format_dpi_pair,
)
from .widgets import Chip, DeviceTile, TabStrip, UnavailableState, button, hbox, panel, transparent, vbox


def _scroll(widget: QWidget, parent: QWidget) -> QScrollArea:
    area = QScrollArea(parent)
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    return area


class _BatteryGauge(QWidget):
    def __init__(self, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self.setFixedSize(260, 110)

    def paintEvent(self, _event: QPaintEvent) -> None:
        battery = self._state.battery
        if battery is None:
            return
        painter = QPainter(self)
        art.draw_battery(painter, QRectF(0, 20, 200, 70), battery.percent, battery.is_charging)


class PowerTab(QWidget):
    def __init__(self, state: DevicePageState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = vbox(self, spacing=16)
        box = panel(self)
        box_layout = vbox(box, margins=(24, 20, 24, 24), spacing=14)
        box_layout.addWidget(theme.label("Battery", "section", box))
        row = hbox(spacing=32)
        row.addWidget(_BatteryGauge(state, box))
        details = vbox(spacing=6)
        assert state.battery is not None
        percent = "—" if state.battery.percent is None else f"{round(state.battery.percent)}%"
        value = theme.label(percent, "display", box)
        value.setObjectName("batteryPercent")
        details.addWidget(value)
        status = theme.label(_format_battery(state.battery).split(" · ")[-1] if " · " in _format_battery(state.battery) else "Status unavailable", "accent", box)
        details.addWidget(status)
        details.addStretch()
        row.addLayout(details)
        row.addStretch()
        box_layout.addLayout(row)
        note = theme.label(
            "Battery level is read from the device through OpenRazer. Low-power and sleep timers stay as "
            "configured on the device.",
            "muted",
            box,
            upper=False,
        )
        note.setWordWrap(True)
        box_layout.addWidget(note)
        layout.addWidget(box)
        layout.addStretch()


class InfoTab(QWidget):
    def __init__(self, state: DevicePageState, on_import: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = vbox(self, spacing=16)
        box = panel(self)
        box_layout = vbox(box, margins=(24, 20, 24, 24), spacing=14)
        box_layout.addWidget(theme.label("Device information", "section", box))
        grid = QGridLayout()
        grid.setHorizontalSpacing(32)
        grid.setVerticalSpacing(10)
        for row, detail in enumerate(state.identity):
            grid.addWidget(theme.label(detail.label, "small", box), row, 0)
            value = theme.label(detail.value, "body", box, upper=False)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(value, row, 1)
        grid.setColumnStretch(1, 1)
        box_layout.addLayout(grid)
        layout.addWidget(box)

        features = panel(self)
        features_layout = vbox(features, margins=(24, 20, 24, 24), spacing=12)
        features_layout.addWidget(theme.label("Supported features", "section", features))
        chips = hbox(spacing=8)
        names = [section.title for section in state.sections]
        if state.performance is not None and state.performance.dpi is not None:
            names.append("DPI")
        if state.performance is not None and state.performance.polling_rate is not None:
            names.append("Polling rate")
        if state.battery is not None:
            names.append("Battery")
        for name in names or ["No configurable hardware features"]:
            chips.addWidget(Chip(name, features, color=theme.GREEN if names else theme.MUTED))
        chips.addStretch()
        features_layout.addLayout(chips)
        layout.addWidget(features)

        importer = panel(self)
        importer_layout = hbox(importer, margins=(24, 18, 24, 18), spacing=16)
        text = vbox(spacing=4)
        text.addWidget(theme.label("Import from Razer Synapse", "section", importer))
        hint = theme.label("Queue Synapse export files or a local-data folder for a read-only review.", "muted", importer, upper=False)
        hint.setWordWrap(True)
        text.addWidget(hint)
        importer_layout.addLayout(text, 1)
        importer_layout.addWidget(button("Import settings…", importer, name="importSettings", on_click=on_import))
        layout.addWidget(importer)
        layout.addStretch()


class DeviceDetail(QWidget):
    """Header + tab strip + tab pages for one device."""

    def __init__(self, ctx: AppContext, state: DevicePageState, on_import: Callable[[], None], initial_tab: str | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.state = state
        self._on_import = on_import
        layout = vbox(self, margins=(32, 24, 32, 0), spacing=0)
        header = hbox(spacing=16)
        titles = vbox(spacing=4)
        name = theme.label(state.name.upper(), "display", self, upper=False)
        name.setObjectName("deviceName")
        titles.addWidget(name)
        identity = theme.label(
            f"FIRMWARE {state.firmware}     SERIAL {state.serial}     USB {state.usb_id or '—'}",
            "small",
            self,
            upper=False,
        )
        identity.setObjectName("deviceIdentity")
        titles.addWidget(identity)
        header.addLayout(titles, 1)
        if state.battery is not None:
            battery = Chip(_format_battery(state.battery), self)
            battery.setObjectName("batteryStatus")
            header.addWidget(battery, 0, Qt.AlignmentFlag.AlignVCenter)
        if state.performance is not None and state.performance.dpi is not None:
            dpi = state.performance.dpi
            header.addWidget(Chip(_format_dpi_pair(dpi.dpi_x, dpi.dpi_y), self, color=theme.MUTED), 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        layout.addSpacing(16)
        self.tabs = TabStrip(self, size=14, spacing=40, height=40)
        self.tabs.setObjectName("deviceTabs")
        self.tabs.setTabs(state.tabs)
        layout.addWidget(self.tabs)
        rule = QWidget(self)
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"background: {theme.BORDER};")
        layout.addWidget(rule)
        layout.addSpacing(20)
        self.pages = QStackedWidget(self)
        self._built: dict[str, QWidget] = {}
        for tab in state.tabs:
            placeholder = transparent(self.pages)
            self.pages.addWidget(placeholder)
        layout.addWidget(self.pages, 1)
        self.tabs.currentChanged.connect(self._show_tab)
        if initial_tab is not None and initial_tab in state.tabs:
            self.tabs.setCurrentIndex(state.tabs.index(initial_tab))
        self._show_tab(self.tabs.currentIndex())

    def tab_widget(self, tab: str) -> QWidget | None:
        """The built content widget of ``tab`` (building it if needed)."""

        if tab not in self.state.tabs:
            return None
        self._ensure(tab)
        return self._built[tab]

    def _ensure(self, tab: str) -> None:
        if tab in self._built:
            return
        index = self.state.tabs.index(tab)
        content = self._create(tab)
        self._built[tab] = content
        holder = self.pages.widget(index)
        holder_layout = holder.layout() or vbox(holder)
        if tab in (TAB_CUSTOMIZE,):
            holder_layout.addWidget(content)
            holder_layout.setContentsMargins(0, 0, 0, 24)
        else:
            area = _scroll(content, holder)
            content.setContentsMargins(0, 0, 12, 24)
            holder_layout.addWidget(area)

    def _create(self, tab: str) -> QWidget:
        if tab == TAB_CUSTOMIZE:
            return CustomizeTab(self._ctx, self.state, self)
        if tab == TAB_AUDIO:
            return AudioTab(self._ctx, self.state, self)
        if tab == TAB_CAMERA:
            return CameraTab(self._ctx, self.state, self)
        if tab == TAB_LIGHTING:
            return LightingTab(self._ctx, self.state, self)
        if tab == TAB_PERFORMANCE:
            return PerformanceTab(self._ctx, self.state, self)
        if tab == TAB_POWER:
            return PowerTab(self.state, self)
        return InfoTab(self.state, self._on_import, self)

    def _show_tab(self, index: int) -> None:
        if index < 0:
            return
        previous = self.pages.currentIndex()
        if previous != index and 0 <= previous < len(self.state.tabs):
            lighting = self._built.get(self.state.tabs[previous])
            if isinstance(lighting, LightingTab):
                lighting.flush()
        self._ensure(self.state.tabs[index])
        self.pages.setCurrentIndex(index)

    def update_state(self, state: DevicePageState) -> None:
        """Refresh snapshot-driven tabs after a device refresh, keeping editors alive."""

        self.state = state
        for tab in (TAB_PERFORMANCE, TAB_POWER, TAB_INFO):
            if tab in self._built and tab in state.tabs:
                index = state.tabs.index(tab)
                holder = self.pages.widget(index)
                layout = holder.layout()
                while layout.count():
                    item = layout.takeAt(0)
                    if item.widget() is not None:
                        item.widget().deleteLater()
                del self._built[tab]
                if self.pages.currentIndex() == index:
                    self._ensure(tab)

    def flush(self) -> None:
        for widget in self._built.values():
            if isinstance(widget, LightingTab):
                widget.flush()


class DevicesPage(QWidget):
    def __init__(self, ctx: AppContext, on_import: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_import = on_import
        self._tiles: dict[str, DeviceTile] = {}
        self._selected: str | None = None
        self._selected_tabs: dict[str, str] = {}
        self.detail: DeviceDetail | None = None
        layout = hbox(self, spacing=0)

        rail = QWidget(self)
        rail.setObjectName("deviceRail")
        rail.setFixedWidth(260)
        rail_layout = vbox(rail, margins=(16, 24, 16, 16), spacing=12)
        header = hbox(spacing=8)
        header.addWidget(theme.label("Devices", "section", rail))
        header.addStretch()
        self._count = theme.label("", "small", rail)
        header.addWidget(self._count)
        rail_layout.addLayout(header)
        tiles_host = transparent(rail)
        self._tiles_layout = vbox(tiles_host, spacing=10)
        self._tiles_layout.addStretch()
        rail_layout.addWidget(_scroll(tiles_host, rail), 1)
        self._refresh = button("Refresh devices", rail, name="refreshDevices", on_click=lambda: ctx.refresh_devices(force=True))
        rail_layout.addWidget(self._refresh)
        layout.addWidget(rail)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        self._stack = QStackedWidget(self)
        self._message = UnavailableState("Looking for devices", "Connecting to the open-synapse daemon…", self._stack)
        self._stack.addWidget(self._message)
        layout.addWidget(self._stack, 1)
        ctx.devicesChanged.connect(self._devices_changed)
        ctx.devicesFailed.connect(self._devices_failed)

    def _show_message(self, title: str, text: str) -> None:
        replacement = UnavailableState(title, text, self._stack, action=("Refresh", lambda: self._ctx.refresh_devices(force=True)))
        replacement.setObjectName("devicesMessage")
        self._stack.removeWidget(self._message)
        self._message.deleteLater()
        self._message = replacement
        self._stack.insertWidget(0, replacement)
        self._stack.setCurrentWidget(replacement)

    def message_text(self) -> str:
        labels = [child.text() for child in self._message.findChildren(QLabel)]
        return " ".join(labels)

    def _devices_failed(self, message: str) -> None:
        if self.detail is None:
            self._show_message("Daemon unavailable", message)
        else:
            self._ctx.toast(message, "error")

    def _devices_changed(self) -> None:
        devices = self._ctx.devices
        self._count.setText(f"{len(devices)}")
        paths = [state.path for state, _raw in devices]
        for path in list(self._tiles):
            if path not in paths:
                tile = self._tiles.pop(path)
                self._group.removeButton(tile)
                tile.deleteLater()
        for index, (state, _raw) in enumerate(devices):
            tile = self._tiles.get(state.path)
            if tile is None:
                tile = DeviceTile(state.name, state.kind)
                tile.setObjectName(f"tile:{state.path}")
                tile.clicked.connect(lambda _checked=False, path=state.path: self.select_device(path))
                self._group.addButton(tile)
                self._tiles[state.path] = tile
                self._tiles_layout.insertWidget(index, tile)
            tile.name = state.name
            tile.kind = state.kind
            tile.battery = (state.battery.percent, state.battery.is_charging) if state.battery else None
            tile.subtitle = state.kind if state.kind != "generic" else "connected"
            tile.update()
        if not devices:
            if self.detail is not None:
                self._stack.removeWidget(self.detail)
                self.detail.deleteLater()
                self.detail = None
            self._selected = None
            self._show_message("No devices found", "Connect a supported Razer device and refresh. Devices appear here once the daemon detects them.")
            return
        if self._selected in paths:
            entry = self._ctx.device(self._selected)  # type: ignore[arg-type]
            if entry is not None and self.detail is not None:
                if entry[0].tabs != self.detail.state.tabs:
                    self.select_device(self._selected)
                    return
                self.detail.update_state(entry[0])
            return
        self.select_device(paths[0])

    def select_device(self, path: str) -> None:
        entry = self._ctx.device(path)
        if entry is None:
            return
        state, _raw = entry
        if self.detail is not None:
            if self.detail.tabs.currentIndex() >= 0:
                self._selected_tabs[self.detail.state.path] = self.detail.tabs.currentText()
            self.detail.flush()
            self._stack.removeWidget(self.detail)
            self.detail.deleteLater()
        self._selected = path
        self._tiles[path].setChecked(True)
        self.detail = DeviceDetail(self._ctx, state, self._on_import, self._selected_tabs.get(path), self._stack)
        self._stack.addWidget(self.detail)
        self._stack.setCurrentWidget(self.detail)

    def select_tab(self, tab: str) -> QWidget | None:
        if self.detail is None or tab not in self.detail.state.tabs:
            return None
        self.detail.tabs.setCurrentText(tab)
        return self.detail.tab_widget(tab)

    @property
    def tiles(self) -> Mapping[str, DeviceTile]:
        return self._tiles


__all__ = ["DeviceDetail", "DevicesPage", "InfoTab", "PowerTab"]
