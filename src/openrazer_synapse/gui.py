
"""Read-only Qt device overview for OpenRazer devices.

The module deliberately has no Qt imports at module scope. This keeps the
non-GUI portions of the package usable where the optional GUI dependency is
not installed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
import sys
from threading import Thread
from typing import Protocol, runtime_checkable


CAPABILITY_BATTERY = "battery"
CAPABILITY_CHARGING = "charging"
CAPABILITY_DPI = "dpi"
CAPABILITY_POLLING_RATE = "polling_rate"
CAPABILITY_HARDWARE_LIGHTING = "hardware_lighting"
CAPABILITY_BRIGHTNESS = "brightness"
CAPABILITY_KEYBOARD_TOGGLES = "keyboard_toggles"
CAPABILITY_MACRO_DEVICE_CONTROLS = "macro_device_controls"
CAPABILITY_DEDICATED_MACRO_KEYS = "dedicated_macro_keys"


class GuiDependencyError(RuntimeError):
    """Raised when a caller launches the GUI without its Qt dependency."""


@runtime_checkable
class DeviceProvider(Protocol):
    """Read-only asynchronous source of device discovery snapshots."""

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Return the currently discovered device mappings."""


@dataclass(frozen=True, slots=True)
class Detail:
    """One diagnostic identity value shown in a device page."""

    label: str
    value: str


@dataclass(frozen=True, slots=True)
class BatteryState:
    """The available battery status for a device."""

    percent: int | float | None
    is_charging: bool | None


@dataclass(frozen=True, slots=True)
class CapabilitySection:
    """A read-only configuration area that a device supports."""

    title: str
    description: str


@dataclass(frozen=True, slots=True)
class DevicePageState:
    """Pure, display-ready representation of one device mapping."""

    path: str
    name: str
    identity: tuple[Detail, ...]
    capabilities: tuple[str, ...]
    battery: BatteryState | None
    sections: tuple[CapabilitySection, ...]


_SECTION_RULES: tuple[tuple[str, frozenset[str], str], ...] = (
    ("DPI", frozenset({CAPABILITY_DPI}), "DPI settings are supported by this device."),
    (
        "Polling rate",
        frozenset({CAPABILITY_POLLING_RATE}),
        "Polling-rate settings are supported by this device.",
    ),
    (
        "Lighting",
        frozenset({CAPABILITY_HARDWARE_LIGHTING, CAPABILITY_BRIGHTNESS}),
        "Hardware lighting settings are supported by this device.",
    ),
    (
        "Keyboard toggles",
        frozenset({CAPABILITY_KEYBOARD_TOGGLES}),
        "Keyboard toggle settings are supported by this device.",
    ),
    (
        "Macro-device controls",
        frozenset(
            {CAPABILITY_MACRO_DEVICE_CONTROLS, CAPABILITY_DEDICATED_MACRO_KEYS}
        ),
        "Macro-device controls are supported by this device.",
    ),
)


def device_page_state(device: Mapping[str, object]) -> DevicePageState:
    """Derive a page state solely from a discovery mapping.

    Capability-dependent areas are selected exclusively from ``capabilities``;
    model names and USB IDs never control which sections appear.
    """

    capabilities = _capabilities(device.get("capabilities"))
    name = _text(device.get("name"), "Unknown device")
    path = _text(device.get("path"), "Unknown path")
    vid = _usb_id(device.get("vid"))
    pid = _usb_id(device.get("pid"))

    return DevicePageState(
        path=path,
        name=name,
        identity=(
            Detail("Model", name),
            Detail("Vendor ID", _usb_id_text(vid)),
            Detail("PID", _usb_id_text(pid)),
            Detail("Firmware", _text(device.get("firmware"), "Unavailable")),
            Detail("Serial", _text(device.get("serial"), "Unavailable")),
            Detail("Device path", path),
        ),
        capabilities=capabilities,
        battery=_battery_state(device, capabilities),
        sections=tuple(
            CapabilitySection(title, description)
            for title, required_capabilities, description in _SECTION_RULES
            if any(capability in required_capabilities for capability in capabilities)
        ),
    )


def _capabilities(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()
    return tuple(sorted({item for item in value if isinstance(item, str)}))


def _text(value: object, fallback: str) -> str:
    return value if isinstance(value, str) and value else fallback


def _usb_id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 0xFFFF else None


def _usb_id_text(value: int | None) -> str:
    return "Unavailable" if value is None else f"0x{value:04X}"


def _battery_state(
    device: Mapping[str, object], capabilities: Sequence[str]
) -> BatteryState | None:
    if CAPABILITY_BATTERY not in capabilities:
        return None

    percent = device.get("battery_percent")
    if isinstance(percent, bool) or not isinstance(percent, (int, float)):
        percent = None
    charging = (
        device.get("is_charging") if CAPABILITY_CHARGING in capabilities else None
    )
    return BatteryState(percent, charging if isinstance(charging, bool) else None)


def _load_qt() -> tuple[object, ...]:
    """Import Qt only at the point that a GUI object is requested."""

    try:
        from PySide6.QtCore import QObject, Qt, QTimer, Signal
        from PySide6.QtWidgets import (
            QApplication,
            QComboBox,
            QFormLayout,
            QGroupBox,
            QHBoxLayout,
            QLabel,
            QListWidget,
            QListWidgetItem,
            QMainWindow,
            QPushButton,
            QScrollArea,
            QSpinBox,
            QStackedWidget,
            QVBoxLayout,
            QWidget,
        )
    except ModuleNotFoundError as error:
        if error.name == "PySide6" or error.name.startswith("PySide6."):
            raise GuiDependencyError(
                "OpenRazer GUI requires PySide6. Install it with 'pip install PySide6'."
            ) from error
        raise

    return (
        QApplication,
        QComboBox,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QObject,
        QPushButton,
        QScrollArea,
        QSpinBox,
        QStackedWidget,
        QTimer,
        QVBoxLayout,
        QWidget,
        Signal,
        Qt,
    )


@cache
def _window_type() -> type[object]:
    (
        _,
        QComboBox,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QObject,
        QPushButton,
        QScrollArea,
        QSpinBox,
        QStackedWidget,
        QTimer,
        QVBoxLayout,
        QWidget,
        Signal,
        Qt,
    ) = _load_qt()

    class RefreshBridge(QObject):
        completed = Signal(object, object)

    class QtOpenRazerWindow(QMainWindow):
        def __init__(self, provider: DeviceProvider) -> None:
            super().__init__()
            self._provider = provider
            self._states: tuple[DevicePageState, ...] = ()
            self._devices_by_path: dict[str, Mapping[str, object]] = {}
            self._refresh_in_progress = False
            self._refresh_queued = False
            self._bridge = RefreshBridge(self)
            self._bridge.completed.connect(self._finish_refresh)

            self.setWindowTitle("OpenRazer")
            self.resize(900, 560)

            root = QWidget(self)
            layout = QHBoxLayout(root)
            self._device_list = QListWidget(root)
            self._device_list.setMinimumWidth(240)
            self._device_list.currentRowChanged.connect(self._show_device)
            layout.addWidget(self._device_list, 1)

            details = QWidget(root)
            details_layout = QVBoxLayout(details)
            controls = QHBoxLayout()
            self._refresh_button = QPushButton("Refresh", details)
            self._refresh_button.clicked.connect(self.refresh_devices)
            controls.addWidget(self._refresh_button)
            controls.addStretch()
            details_layout.addLayout(controls)

            self._pages = QStackedWidget(details)
            self._message = QLabel(self._pages)
            self._message.setWordWrap(True)
            self._message.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._pages.addWidget(self._message)

            self._detail_content = QWidget(self._pages)
            self._detail_layout = QVBoxLayout(self._detail_content)
            self._detail_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            self._detail_scroll = QScrollArea(self._pages)
            self._detail_scroll.setWidgetResizable(True)
            self._detail_scroll.setWidget(self._detail_content)
            self._pages.addWidget(self._detail_scroll)
            details_layout.addWidget(self._pages, 1)
            layout.addWidget(details, 3)
            self.setCentralWidget(root)

            self._show_message("No devices loaded. Refresh to discover OpenRazer devices.")
            QTimer.singleShot(0, self.refresh_devices)

        def refresh_devices(self) -> None:
            """Fetch off the Qt thread and marshal the result back by signal."""

            if self._refresh_in_progress:
                self._refresh_queued = True
                return
            self._refresh_in_progress = True
            self._refresh_button.setEnabled(False)

            def fetch() -> None:
                try:
                    devices = tuple(asyncio.run(self._provider.list_devices()))
                except Exception as error:
                    self._bridge.completed.emit(None, error)
                else:
                    self._bridge.completed.emit(devices, None)

            Thread(target=fetch, name="openrazer-device-refresh", daemon=True).start()

        def _finish_refresh(self, devices: object, error: object) -> None:
            self._refresh_in_progress = False
            self._refresh_button.setEnabled(True)
            if isinstance(error, Exception):
                self._show_message(
                    "Unable to refresh devices: "
                    f"{error}. Check that the OpenRazer daemon is available."
                )
            if devices == "refresh":
                self.refresh_devices()
            elif isinstance(devices, tuple):
                self._apply_devices(devices)

            if self._refresh_queued:
                self._refresh_queued = False
                self.refresh_devices()

        def _apply_devices(self, devices: tuple[object, ...]) -> None:
            selected_path = (
                self._states[self._device_list.currentRow()].path
                if 0 <= self._device_list.currentRow() < len(self._states)
                else None
            )
            self._states = tuple(
                device_page_state(device)
                for device in devices
                if isinstance(device, Mapping)
            )
            self._devices_by_path = {
                state.path: device
                for state, device in zip(self._states, devices, strict=False)
                if isinstance(device, Mapping)
            }
            self._device_list.clear()
            if not self._states:
                self._show_message(
                    "No OpenRazer devices were found. Connect a supported device and refresh."
                )
                return

            selected_row = 0
            for row, state in enumerate(self._states):
                item = QListWidgetItem(state.name)
                item.setToolTip(state.path)
                self._device_list.addItem(item)
                if state.path == selected_path:
                    selected_row = row
            self._device_list.setCurrentRow(selected_row)

        def _show_message(self, message: str) -> None:
            self._message.setText(message)
            self._pages.setCurrentWidget(self._message)

        def _show_device(self, row: int) -> None:
            if row < 0 or row >= len(self._states):
                return
            state = self._states[row]
            self._clear_detail_layout()
            heading = QLabel(state.name, self._detail_content)
            heading.setStyleSheet("font-size: 18px; font-weight: bold;")
            self._detail_layout.addWidget(heading)

            identity = QGroupBox("Device details", self._detail_content)
            identity_layout = QFormLayout(identity)
            for detail in state.identity:
                identity_layout.addRow(detail.label, QLabel(detail.value, identity))
            self._detail_layout.addWidget(identity)

            if state.battery is not None:
                battery = QGroupBox("Battery", self._detail_content)
                battery_layout = QFormLayout(battery)
                battery_layout.addRow(
                    "Charge",
                    QLabel(
                        "Unavailable"
                        if state.battery.percent is None
                        else f"{state.battery.percent:g}%",
                        battery,
                    ),
                )
                if state.battery.is_charging is not None:
                    battery_layout.addRow(
                        "Charging",
                        QLabel(
                            "Charging" if state.battery.is_charging else "Not charging",
                            battery,
                        ),
                    )
                self._detail_layout.addWidget(battery)

            capabilities = QGroupBox("Capabilities", self._detail_content)
            capabilities_layout = QVBoxLayout(capabilities)
            capabilities_layout.addWidget(
                QLabel(
                    ", ".join(state.capabilities) or "No capabilities advertised.",
                    capabilities,
                )
            )
            self._detail_layout.addWidget(capabilities)

            for section in state.sections:
                placeholder = QGroupBox(section.title, self._detail_content)
                placeholder_layout = QVBoxLayout(placeholder)
                device = self._devices_by_path.get(state.path, {})
                if section.title == "DPI":
                    self._add_dpi_controls(placeholder, placeholder_layout, state.path, device)
                elif section.title == "Polling rate":
                    self._add_polling_controls(
                        placeholder, placeholder_layout, state.path, device
                    )
                else:
                    placeholder_layout.addWidget(
                        QLabel(section.description, placeholder)
                    )
                self._detail_layout.addWidget(placeholder)

            self._detail_layout.addStretch()
            self._pages.setCurrentWidget(self._detail_scroll)

        def _clear_detail_layout(self) -> None:
            while self._detail_layout.count():
                item = self._detail_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()


        def _add_dpi_controls(
            self,
            parent: object,
            layout: object,
            path: str,
            device: Mapping[str, object],
        ) -> None:
            maximum = device.get("max_dpi")
            dpi_x = device.get("dpi_x")
            dpi_y = device.get("dpi_y")
            if not (
                isinstance(maximum, int)
                and isinstance(dpi_x, int)
                and isinstance(dpi_y, int)
                and maximum > 0
            ):
                layout.addWidget(QLabel("DPI values are unavailable from this device.", parent))
                return
            form = QFormLayout()
            x_input = QSpinBox(parent)
            y_input = QSpinBox(parent)
            for control, value in ((x_input, dpi_x), (y_input, dpi_y)):
                control.setRange(1, maximum)
                control.setValue(value)
                control.setSingleStep(100)
            form.addRow("Horizontal DPI", x_input)
            form.addRow("Vertical DPI", y_input)
            layout.addLayout(form)
            stages = device.get("dpi_stages")
            if isinstance(stages, Sequence):
                layout.addWidget(
                    QLabel(
                        "Stages: "
                        + ", ".join(
                            f"{stage[0]}×{stage[1]}"
                            for stage in stages
                            if isinstance(stage, Sequence) and len(stage) == 2
                        ),
                        parent,
                    )
                )
            apply = QPushButton("Apply DPI", parent)
            apply.clicked.connect(
                lambda: self._run_performance_action(
                    "set_dpi", path, x_input.value(), y_input.value()
                )
            )
            layout.addWidget(apply)

        def _add_polling_controls(
            self,
            parent: object,
            layout: object,
            path: str,
            device: Mapping[str, object],
        ) -> None:
            supported = device.get("supported_poll_rates")
            if not isinstance(supported, Sequence) or isinstance(
                supported, (str, bytes, bytearray)
            ):
                layout.addWidget(
                    QLabel("Supported polling rates are unavailable from this device.", parent)
                )
                return
            rates = [rate for rate in supported if isinstance(rate, int) and rate > 0]
            if not rates:
                layout.addWidget(
                    QLabel("Supported polling rates are unavailable from this device.", parent)
                )
                return
            combo = QComboBox(parent)
            combo.addItems([f"{rate} Hz" for rate in rates])
            current = device.get("poll_rate")
            if isinstance(current, int) and current in rates:
                combo.setCurrentIndex(rates.index(current))
            layout.addWidget(combo)
            apply = QPushButton("Apply polling rate", parent)
            apply.clicked.connect(
                lambda: self._run_performance_action(
                    "set_poll_rate", path, rates[combo.currentIndex()]
                )
            )
            layout.addWidget(apply)

        def _run_performance_action(
            self, method_name: str, path: str, *values: int
        ) -> None:
            action = getattr(self._provider, method_name, None)
            if not callable(action):
                self._show_message("Performance controls are unavailable from the daemon.")
                return

            def invoke() -> None:
                try:
                    asyncio.run(action(path, *values))
                except Exception as error:
                    self._bridge.completed.emit(None, error)
                else:
                    self._bridge.completed.emit("refresh", None)

            Thread(target=invoke, name="openrazer-performance-apply", daemon=True).start()
    return QtOpenRazerWindow


class OpenRazerWindow:
    """Lazy public Qt window factory.

    Instantiating this class is the GUI launch boundary; importing this module
    does not import or require PySide6.
    """

    def __new__(cls, provider: DeviceProvider) -> object:
        return _window_type()(provider)


class _EmptyDeviceProvider:
    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        return ()


def main(
    argv: Sequence[str] | None = None, provider: DeviceProvider | None = None
) -> int:
    """Launch the standalone, read-only device overview."""

    try:
        (QApplication, *_) = _load_qt()
    except GuiDependencyError as error:
        raise SystemExit(str(error)) from error

    app = QApplication(list(sys.argv if argv is None else argv))
    window = OpenRazerWindow(provider if provider is not None else _EmptyDeviceProvider())
    window.show()
    return app.exec()


__all__ = [
    "BatteryState",
    "CapabilitySection",
    "Detail",
    "DevicePageState",
    "DeviceProvider",
    "GuiDependencyError",
    "OpenRazerWindow",
    "device_page_state",
    "main",
]