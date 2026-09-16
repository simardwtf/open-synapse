
"""Qt desktop controls for discovered OpenRazer devices.

The module deliberately has no Qt imports at module scope. This keeps the
pure page-state helpers usable where the optional GUI dependency is not
installed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
import os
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

_KEYBOARD_CATEGORY_CAPABILITIES = frozenset(
    {
        CAPABILITY_KEYBOARD_TOGGLES,
        CAPABILITY_MACRO_DEVICE_CONTROLS,
        CAPABILITY_DEDICATED_MACRO_KEYS,
    }
)


class GuiDependencyError(RuntimeError):
    """Raised when a caller launches the GUI without its Qt dependency."""


@runtime_checkable
class DeviceProvider(Protocol):
    """Asynchronous source of device discovery snapshots."""

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Return the currently discovered device mappings."""


@dataclass(frozen=True, slots=True)
class Detail:
    """One diagnostic identity value shown in a device overview."""

    label: str
    value: str


@dataclass(frozen=True, slots=True)
class BatteryState:
    """The available battery status for a device."""

    percent: int | float | None
    is_charging: bool | None


@dataclass(frozen=True, slots=True)
class CapabilitySection:
    """A supported non-performance hardware feature for the overview."""

    title: str
    description: str


@dataclass(frozen=True, slots=True)
class DpiState:
    """The DPI values and selectable presets advertised by a device."""

    dpi_x: int | None
    dpi_y: int | None
    max_dpi: int | None
    stages: tuple[tuple[int, int], ...]

    @property
    def has_current_value(self) -> bool:
        """Whether both current axes are available for display."""

        return self.dpi_x is not None and self.dpi_y is not None

    @property
    def can_apply(self) -> bool:
        """Whether a bounded DPI edit can safely be offered."""

        return self.has_current_value and self.max_dpi is not None


@dataclass(frozen=True, slots=True)
class PollingRateState:
    """The current and selectable polling rates advertised by a device."""

    poll_rate: int | None
    supported_rates: tuple[int, ...]

    @property
    def can_apply(self) -> bool:
        """Whether at least one advertised rate can safely be selected."""

        return bool(self.supported_rates)


@dataclass(frozen=True, slots=True)
class PerformanceState:
    """Capability-gated performance settings for one device page."""

    dpi: DpiState | None
    polling_rate: PollingRateState | None


@dataclass(frozen=True, slots=True)
class DevicePageState:
    """Pure, display-ready representation of one device mapping."""

    path: str
    name: str
    model: str
    category: str
    status: str
    identity: tuple[Detail, ...]
    capabilities: tuple[str, ...]
    battery: BatteryState | None
    sections: tuple[CapabilitySection, ...]
    performance: PerformanceState | None

    @property
    def has_performance(self) -> bool:
        """Whether the selected device should expose a Performance page."""

        return self.performance is not None

@dataclass(frozen=True, slots=True)
class _ImportSourcesState:
    """Locally queued source paths for the future import review."""

    sources: tuple[str, ...] = ()

    def add(self, paths: Iterable[object]) -> _ImportSourcesState:
        """Return this selection with normalized new paths appended."""

        sources = list(self.sources)
        known_sources = set(sources)
        for path in paths:
            normalized = _normalize_source_path(path)
            if normalized is not None and normalized not in known_sources:
                sources.append(normalized)
                known_sources.add(normalized)
        return type(self)(tuple(sources))

    def remove(self, paths: Iterable[object]) -> _ImportSourcesState:
        """Return this selection without the normalized paths requested."""

        removed_sources = {
            normalized
            for path in paths
            if (normalized := _normalize_source_path(path)) is not None
        }
        if not removed_sources:
            return self
        return type(self)(
            tuple(source for source in self.sources if source not in removed_sources)
        )


def _normalize_source_path(path: object) -> str | None:
    """Normalize a chosen path lexically without touching its source."""

    if not isinstance(path, str):
        return None
    source = path.strip()
    return os.path.normpath(source) if source else None


_SECTION_RULES: tuple[tuple[str, frozenset[str], str], ...] = (
    (
        "Lighting",
        frozenset({CAPABILITY_HARDWARE_LIGHTING, CAPABILITY_BRIGHTNESS}),
        "On-board lighting is available.",
    ),
    (
        "Keyboard controls",
        frozenset({CAPABILITY_KEYBOARD_TOGGLES}),
        "Keyboard controls are available.",
    ),
    (
        "Macro controls",
        frozenset(
            {CAPABILITY_MACRO_DEVICE_CONTROLS, CAPABILITY_DEDICATED_MACRO_KEYS}
        ),
        "Macro controls are available.",
    ),
)


def device_page_state(device: Mapping[str, object]) -> DevicePageState:
    """Derive a page state solely from a discovery mapping.

    Capability-dependent pages are selected exclusively from ``capabilities``;
    model names, USB IDs, and incidental performance values never enable a
    hardware setting.
    """

    capabilities = _capabilities(device.get("capabilities"))
    name = _text(device.get("name"), "Unknown device")
    model = _text(device.get("model"), name)
    path = _text(device.get("path"), "Unknown path")
    battery = _battery_state(device, capabilities)
    firmware = _text(device.get("firmware"), "Unavailable")
    serial = _text(device.get("serial"), "Unavailable")
    vid = _usb_id(device.get("vid"))
    pid = _usb_id(device.get("pid"))

    return DevicePageState(
        path=path,
        name=name,
        model=model,
        category=_device_category(device, capabilities),
        status=_device_status(device, battery),
        identity=(
            Detail("Model", model),
            Detail("Vendor ID", _usb_id_text(vid)),
            Detail("PID", _usb_id_text(pid)),
            Detail("Firmware", firmware),
            Detail("Serial", serial),
            Detail("Device path", path),
        ),
        capabilities=capabilities,
        battery=battery,
        sections=tuple(
            CapabilitySection(title, description)
            for title, required_capabilities, description in _SECTION_RULES
            if any(capability in required_capabilities for capability in capabilities)
        ),
        performance=_performance_state(device, capabilities),
    )


def _capabilities(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()
    return tuple(sorted({item for item in value if isinstance(item, str)}))


def _text(value: object, fallback: str) -> str:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return fallback


def _usb_id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 0xFFFF else None


def _usb_id_text(value: int | None) -> str:
    return "Unavailable" if value is None else f"0x{value:04X}"


def _device_category(
    device: Mapping[str, object], capabilities: Sequence[str]
) -> str:
    for key in ("category", "device_type"):
        category = _text(device.get(key), "")
        if category:
            return category.replace("_", " ").title()
    if any(
        capability in _KEYBOARD_CATEGORY_CAPABILITIES
        for capability in capabilities
    ):
        return "Keyboard"
    if CAPABILITY_DPI in capabilities:
        return "Mouse"
    return "Peripheral"


def _device_status(
    device: Mapping[str, object], battery: BatteryState | None
) -> str:
    status = _text(device.get("status"), "")
    if status:
        return status
    if battery is not None:
        if battery.is_charging:
            return "Charging"
        if battery.percent is not None:
            return f"{battery.percent:g}% battery"
    return "Connected"


def _battery_state(
    device: Mapping[str, object], capabilities: Sequence[str]
) -> BatteryState | None:
    if CAPABILITY_BATTERY not in capabilities:
        return None

    percent = device.get("battery_percent")
    if (
        isinstance(percent, bool)
        or not isinstance(percent, (int, float))
        or not 0 <= percent <= 100
    ):
        percent = None
    charging = (
        device.get("is_charging") if CAPABILITY_CHARGING in capabilities else None
    )
    return BatteryState(percent, charging if isinstance(charging, bool) else None)


def _performance_state(
    device: Mapping[str, object], capabilities: Sequence[str]
) -> PerformanceState | None:
    dpi = _dpi_state(device) if CAPABILITY_DPI in capabilities else None
    polling_rate = (
        _polling_rate_state(device)
        if CAPABILITY_POLLING_RATE in capabilities
        else None
    )
    if dpi is None and polling_rate is None:
        return None
    return PerformanceState(dpi=dpi, polling_rate=polling_rate)


def _dpi_state(device: Mapping[str, object]) -> DpiState:
    max_dpi = _positive_int(device.get("max_dpi"))
    dpi_x = _positive_int(device.get("dpi_x"))
    dpi_y = _positive_int(device.get("dpi_y"))
    if max_dpi is not None:
        if dpi_x is not None and dpi_x > max_dpi:
            dpi_x = None
        if dpi_y is not None and dpi_y > max_dpi:
            dpi_y = None
    stages = tuple(
        (dpi_x_stage, dpi_y_stage)
        for dpi_x_stage, dpi_y_stage in _dpi_stages(device.get("dpi_stages"))
        if max_dpi is None or (dpi_x_stage <= max_dpi and dpi_y_stage <= max_dpi)
    )
    return DpiState(dpi_x=dpi_x, dpi_y=dpi_y, max_dpi=max_dpi, stages=stages)


def _dpi_stages(value: object) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()

    stages: list[tuple[int, int]] = []
    for stage in value:
        if (
            not isinstance(stage, Sequence)
            or isinstance(stage, (str, bytes, bytearray))
            or len(stage) != 2
        ):
            continue
        dpi_x = _positive_int(stage[0])
        dpi_y = _positive_int(stage[1])
        if dpi_x is not None and dpi_y is not None:
            stages.append((dpi_x, dpi_y))
    return tuple(stages)


def _polling_rate_state(device: Mapping[str, object]) -> PollingRateState:
    rates = _positive_int_values(device.get("supported_poll_rates"))
    return PollingRateState(
        poll_rate=_positive_int(device.get("poll_rate")),
        supported_rates=rates,
    )


def _positive_int_values(value: object) -> tuple[int, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()

    values: list[int] = []
    for item in value:
        normalized = _positive_int(item)
        if normalized is not None and normalized not in values:
            values.append(normalized)
    return tuple(values)


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _format_dpi_pair(dpi_x: int | None, dpi_y: int | None) -> str:
    if dpi_x is None or dpi_y is None:
        return "Unavailable"
    if dpi_x == dpi_y:
        return f"{dpi_x:,} DPI"
    return f"X {dpi_x:,} DPI · Y {dpi_y:,} DPI"


def _format_battery(battery: BatteryState) -> str:
    percent = (
        "Battery unavailable"
        if battery.percent is None
        else f"{battery.percent:g}%"
    )
    if battery.is_charging is True:
        return f"{percent} · Charging"
    if battery.is_charging is False:
        return f"{percent} · On battery"
    return percent


def _error_text(error: object) -> str:
    text = str(error).strip()
    return text or type(error).__name__


_DARK_STYLE = """
QMainWindow, QDialog, QWidget#windowRoot {
    background: #1b1e22;
    color: #edf0f2;
    font-family: "Noto Sans", "Segoe UI", sans-serif;
    font-size: 13px;
}
QWidget#sidebar {
    background: #15181c;
    border-right: 1px solid #303640;
}
QLabel#sidebarTitle {
    color: #aeb6c1;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
}
QLabel#sidebarHint {
    color: #7f8996;
}
QListWidget {
    background: transparent;
    border: 0;
    outline: 0;
}
QListWidget::item {
    border-bottom: 1px solid #242a31;
    color: #dbe0e6;
    padding: 13px 12px;
}
QListWidget::item:hover {
    background: #20262d;
}
QListWidget::item:selected {
    background: #2c3640;
    border-left: 3px solid #7ba7cf;
    color: #ffffff;
}
QListWidget#importSources {
    background: #20262d;
    border: 1px solid #485664;
    border-radius: 4px;
}
QListWidget#importSources::item {
    padding: 6px 8px;
}
QPushButton {
    background: #313b46;
    border: 1px solid #485664;
    border-radius: 5px;
    color: #f5f7f9;
    min-height: 30px;
    padding: 4px 13px;
}
QPushButton:hover {
    background: #3a4754;
}
QPushButton:disabled {
    background: #252a30;
    border-color: #303640;
    color: #7d8792;
}
QComboBox, QSpinBox {
    background: #20262d;
    border: 1px solid #485664;
    border-radius: 4px;
    color: #f4f6f8;
    min-height: 28px;
    padding: 2px 8px;
}
QComboBox:focus, QSpinBox:focus, QPushButton:focus, QListWidget:focus {
    border: 1px solid #86b6e2;
}
QCheckBox {
    spacing: 7px;
}
QTabWidget::pane {
    background: #1f242a;
    border: 1px solid #303640;
    border-radius: 6px;
    top: -1px;
}
QTabBar::tab {
    background: #181c20;
    border: 1px solid #303640;
    border-bottom: 0;
    color: #9da7b2;
    min-width: 100px;
    padding: 9px 15px;
}
QTabBar::tab:selected {
    background: #1f242a;
    color: #f5f7f9;
}
QWidget#deviceHeader, QWidget#controlPanel {
    background: #232930;
    border: 1px solid #303944;
    border-radius: 7px;
}
QLabel#deviceName {
    color: #ffffff;
    font-size: 24px;
    font-weight: 700;
}
QLabel#deviceSubtitle, QLabel#deviceIdentity, QLabel#sectionDescription {
    color: #aeb8c3;
}
QLabel#batteryStatus {
    background: #273844;
    border: 1px solid #3f6078;
    border-radius: 12px;
    color: #d9ecfb;
    padding: 5px 9px;
}
QLabel#sectionHeading {
    color: #f2f5f7;
    font-size: 16px;
    font-weight: 700;
}
QLabel#currentValue {
    color: #cbd6df;
    font-size: 15px;
    font-weight: 600;
}
QLabel#feedback {
    border-radius: 5px;
    padding: 8px 10px;
}
"""


def _load_qt() -> tuple[object, ...]:
    """Import Qt only at the point that a GUI object is requested."""

    try:
        from PySide6.QtCore import QObject, Qt, QTimer, Signal
        from PySide6.QtWidgets import (
            QAbstractItemView,
            QApplication,
            QCheckBox,
            QComboBox,
            QDialog,
            QDialogButtonBox,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QListWidget,
            QListWidgetItem,
            QMainWindow,
            QPushButton,
            QScrollArea,
            QSpinBox,
            QStackedWidget,
            QTabWidget,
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
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QFormLayout,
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
        QTabWidget,
        QTimer,
        QVBoxLayout,
        QWidget,
        Signal,
        Qt,
    )


@cache
def _window_type() -> type[object]:
    (
        QAbstractItemView,
        _,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QFormLayout,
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
        QTabWidget,
        QTimer,
        QVBoxLayout,
        QWidget,
        Signal,
        Qt,
    ) = _load_qt()

    class AsyncBridge(QObject):
        refresh_completed = Signal(object, object)
        action_completed = Signal(str, str, object)


    class ImportSourcesDialog(QDialog):
        """Queue read-only sources for a future import dry-run review."""

        def __init__(self, parent: object) -> None:
            super().__init__(parent)
            self._state = _ImportSourcesState()
            self.setWindowTitle("Import sources")
            self.setModal(True)
            self.setMinimumWidth(540)
            self.setAccessibleName("Import sources")
            self.setAccessibleDescription(
                "Queue read-only sources for a future dry-run review."
            )

            layout = QVBoxLayout(self)
            layout.setContentsMargins(24, 22, 24, 20)
            layout.setSpacing(12)
            heading = QLabel("Import sources", self)
            heading.setObjectName("sectionHeading")
            layout.addWidget(heading)
            explanation = QLabel(
                "Sources are read-only; no configuration is changed until a "
                "future dry-run review.",
                self,
            )
            explanation.setObjectName("sectionDescription")
            explanation.setWordWrap(True)
            layout.addWidget(explanation)
            guidance = QLabel(
                "Choose Synapse export files or a local-data folder to queue "
                "for review. Sources are not inspected or imported here.",
                self,
            )
            guidance.setWordWrap(True)
            layout.addWidget(guidance)

            source_label = QLabel("&Queued sources", self)
            layout.addWidget(source_label)
            self._source_list = QListWidget(self)
            self._source_list.setObjectName("importSources")
            self._source_list.setAccessibleName("Queued import sources")
            self._source_list.setSelectionMode(
                QAbstractItemView.SelectionMode.ExtendedSelection
            )
            self._source_list.setMinimumHeight(150)
            self._source_list.setMaximumHeight(220)
            self._source_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
            self._source_list.itemSelectionChanged.connect(
                self._update_remove_button
            )
            source_label.setBuddy(self._source_list)
            layout.addWidget(self._source_list)

            self._selection_status = QLabel(self)
            self._selection_status.setObjectName("sectionDescription")
            self._selection_status.setWordWrap(True)
            layout.addWidget(self._selection_status)

            source_actions = QHBoxLayout()
            choose_files = QPushButton("Choose &files…", self)
            choose_files.setObjectName("chooseImportFiles")
            choose_files.clicked.connect(self._choose_files)
            source_actions.addWidget(choose_files)
            choose_folder = QPushButton("Choose &folder…", self)
            choose_folder.setObjectName("chooseImportFolder")
            choose_folder.clicked.connect(self._choose_folder)
            source_actions.addWidget(choose_folder)
            source_actions.addStretch()
            self._remove_button = QPushButton("Remove &selected", self)
            self._remove_button.setObjectName("removeImportSources")
            self._remove_button.clicked.connect(self._remove_selected_sources)
            source_actions.addWidget(self._remove_button)
            layout.addLayout(source_actions)

            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Close,
                parent=self,
            )
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)
            self._render_sources()

        def _choose_files(self) -> None:
            paths, _ = QFileDialog.getOpenFileNames(
                self,
                "Choose settings files",
                "",
                "All files (*)",
            )
            self._add_sources(paths)

        def _choose_folder(self) -> None:
            path = QFileDialog.getExistingDirectory(
                self,
                "Choose settings folder",
            )
            self._add_sources((path,))

        def _add_sources(self, paths: Iterable[object]) -> None:
            self._state = self._state.add(paths)
            self._render_sources()

        def _remove_selected_sources(self) -> None:
            self._state = self._state.remove(
                item.text() for item in self._source_list.selectedItems()
            )
            self._render_sources()

        def _render_sources(self) -> None:
            self._source_list.clear()
            for source in self._state.sources:
                self._source_list.addItem(QListWidgetItem(source))
            count = len(self._state.sources)
            self._selection_status.setText(
                (
                    "No sources queued. Nothing has been imported."
                    if count == 0
                    else f"{count} source{'s' if count != 1 else ''} queued for "
                    "a future dry-run review. Nothing has been imported."
                )
            )
            self._update_remove_button()

        def _update_remove_button(self) -> None:
            self._remove_button.setEnabled(
                bool(self._source_list.selectedItems())
            )

    class QtOpenRazerWindow(QMainWindow):
        def __init__(self, provider: DeviceProvider) -> None:
            super().__init__()
            self._provider = provider
            self._states: tuple[DevicePageState, ...] = ()
            self._devices_by_path: dict[str, Mapping[str, object]] = {}
            self._displayed_path: str | None = None
            self._selected_tabs: dict[str, str] = {}
            self._feedback_by_path: dict[str, tuple[str, bool]] = {}
            self._feedback_label: object | None = None
            self._action_buttons: list[object] = []
            self._refresh_in_progress = False
            self._refresh_queued = False
            self._refresh_after_action_active = False
            self._refresh_after_action_queued = False
            self._performance_action_in_progress = False
            self._pending_action_feedback: tuple[str, str, bool] | None = None
            self._bridge = AsyncBridge(self)
            self._bridge.refresh_completed.connect(self._finish_refresh)
            self._bridge.action_completed.connect(self._finish_performance_action)

            self.setWindowTitle("OpenRazer Synapse")
            self.resize(1_040, 640)
            self.setStyleSheet(_DARK_STYLE)

            root = QWidget(self)
            root.setObjectName("windowRoot")
            layout = QHBoxLayout(root)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)

            sidebar = QWidget(root)
            sidebar.setObjectName("sidebar")
            sidebar.setMinimumWidth(265)
            sidebar.setMaximumWidth(330)
            sidebar_layout = QVBoxLayout(sidebar)
            sidebar_layout.setContentsMargins(16, 18, 16, 16)
            sidebar_layout.setSpacing(8)
            sidebar_title = QLabel("DEVICES", sidebar)
            sidebar_title.setObjectName("sidebarTitle")
            sidebar_layout.addWidget(sidebar_title)
            sidebar_hint = QLabel("Connected OpenRazer devices", sidebar)
            sidebar_hint.setObjectName("sidebarHint")
            sidebar_layout.addWidget(sidebar_hint)

            self._device_list = QListWidget(sidebar)
            self._device_list.setMinimumWidth(233)
            self._device_list.currentRowChanged.connect(self._show_device)
            sidebar_layout.addWidget(self._device_list, 1)
            self._import_button = QPushButton("&Import settings…", sidebar)
            self._import_button.setObjectName("importSettings")
            self._import_button.clicked.connect(self._show_import_sources)
            sidebar_layout.addWidget(self._import_button)
            self._refresh_button = QPushButton("&Refresh devices", sidebar)
            self._refresh_button.clicked.connect(lambda: self.refresh_devices())
            sidebar_layout.addWidget(self._refresh_button)
            layout.addWidget(sidebar)

            details = QWidget(root)
            details_layout = QVBoxLayout(details)
            details_layout.setContentsMargins(28, 24, 28, 24)
            details_layout.setSpacing(14)
            self._pages = QStackedWidget(details)
            self._message = QLabel(self._pages)
            self._message.setWordWrap(True)
            self._message.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._pages.addWidget(self._message)

            self._detail_content = QWidget(self._pages)
            self._detail_layout = QVBoxLayout(self._detail_content)
            self._detail_layout.setContentsMargins(0, 0, 0, 0)
            self._detail_layout.setSpacing(12)
            self._detail_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            self._detail_scroll = QScrollArea(self._pages)
            self._detail_scroll.setWidgetResizable(True)
            self._detail_scroll.setWidget(self._detail_content)
            self._pages.addWidget(self._detail_scroll)
            details_layout.addWidget(self._pages, 1)
            layout.addWidget(details, 1)
            self.setCentralWidget(root)

            self._show_message(
                "No devices loaded. Refresh to discover OpenRazer devices."
            )
            QTimer.singleShot(0, lambda: self.refresh_devices())

        def _show_import_sources(self) -> None:
            ImportSourcesDialog(self).exec()

        def refresh_devices(self, *, after_action: bool = False) -> None:
            """Fetch devices off the Qt thread and marshal results by signal."""

            if self._refresh_in_progress:
                self._refresh_queued = True
                self._refresh_after_action_queued |= after_action
                return
            self._refresh_in_progress = True
            self._refresh_after_action_active = after_action
            self._refresh_button.setEnabled(False)

            def fetch() -> None:
                try:
                    devices = tuple(asyncio.run(self._provider.list_devices()))
                except Exception as error:
                    self._bridge.refresh_completed.emit(None, error)
                else:
                    self._bridge.refresh_completed.emit(devices, None)

            Thread(
                target=fetch,
                name="openrazer-device-refresh",
                daemon=True,
            ).start()

        def _finish_refresh(self, devices: object, error: object) -> None:
            after_action = self._refresh_after_action_active
            self._refresh_after_action_active = False
            self._refresh_in_progress = False
            self._refresh_button.setEnabled(True)

            if isinstance(error, Exception):
                message = (
                    "Unable to refresh devices: "
                    f"{_error_text(error)}. "
                    "Check that the OpenRazer daemon is available."
                )
                if after_action and self._pending_action_feedback is not None:
                    path, feedback, _ = self._pending_action_feedback
                    self._pending_action_feedback = None
                    self._set_performance_action_busy(False)
                    self._set_feedback(
                        path,
                        f"{feedback} The device could not be refreshed: "
                        f"{_error_text(error)}",
                        is_error=True,
                    )
                elif self._displayed_path is not None:
                    self._set_feedback(self._displayed_path, message, is_error=True)
                else:
                    self._show_message(message)
            elif isinstance(devices, tuple):
                self._apply_devices(devices)
                if after_action and self._pending_action_feedback is not None:
                    path, feedback, is_error = self._pending_action_feedback
                    self._pending_action_feedback = None
                    self._set_performance_action_busy(False)
                    self._set_feedback(path, feedback, is_error=is_error)

            if self._refresh_queued:
                after_queued_action = self._refresh_after_action_queued
                self._refresh_queued = False
                self._refresh_after_action_queued = False
                self.refresh_devices(after_action=after_queued_action)

        def _apply_devices(self, devices: tuple[object, ...]) -> None:
            selected_path = (
                self._states[self._device_list.currentRow()].path
                if 0 <= self._device_list.currentRow() < len(self._states)
                else None
            )
            entries = tuple(
                (device_page_state(device), device)
                for device in devices
                if isinstance(device, Mapping)
            )
            self._states = tuple(state for state, _ in entries)
            self._devices_by_path = {
                state.path: device for state, device in entries
            }
            self._device_list.clear()
            if not self._states:
                self._displayed_path = None
                self._show_message(
                    "No OpenRazer devices were found. Connect a supported device "
                    "and refresh."
                )
                return

            selected_row = 0
            for row, state in enumerate(self._states):
                item = QListWidgetItem(
                    f"{state.name}\n{state.category} · {state.status}"
                )
                item.setToolTip(
                    f"{state.name}\n{state.category} · {state.status}\n{state.path}"
                )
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
            self._displayed_path = state.path
            self._clear_detail_layout()
            self._action_buttons = []

            self._detail_layout.addWidget(self._build_device_header(state))
            feedback = QLabel(self._detail_content)
            feedback.setObjectName("feedback")
            feedback.setWordWrap(True)
            feedback.setVisible(False)
            self._detail_layout.addWidget(feedback)
            self._feedback_label = feedback
            self._render_feedback(state.path)

            tabs = QTabWidget(self._detail_content)
            tabs.addTab(self._build_overview_page(state), "&Overview")
            if state.performance is not None:
                tabs.addTab(
                    self._build_performance_page(state.path, state.performance),
                    "&Performance",
                )
            self._restore_tab(state.path, tabs)
            tabs.currentChanged.connect(
                lambda index, path=state.path, tab_widget=tabs: self._remember_tab(
                    path, tab_widget, index
                )
            )
            self._detail_layout.addWidget(tabs, 1)
            self._detail_layout.addStretch()
            self._set_performance_action_busy(self._performance_action_in_progress)
            self._detail_scroll.verticalScrollBar().setValue(0)
            self._pages.setCurrentWidget(self._detail_scroll)

        def _build_device_header(self, state: DevicePageState) -> object:
            header = QWidget(self._detail_content)
            header.setObjectName("deviceHeader")
            layout = QVBoxLayout(header)
            layout.setContentsMargins(18, 16, 18, 16)
            layout.setSpacing(5)
            top_row = QHBoxLayout()
            device_name = QLabel(state.name, header)
            device_name.setObjectName("deviceName")
            top_row.addWidget(device_name)
            top_row.addStretch()
            if state.battery is not None:
                battery = QLabel(_format_battery(state.battery), header)
                battery.setObjectName("batteryStatus")
                top_row.addWidget(battery)
            layout.addLayout(top_row)

            subtitle = QLabel(f"{state.category} · {state.status}", header)
            subtitle.setObjectName("deviceSubtitle")
            layout.addWidget(subtitle)
            identity = QLabel(
                f"Model: {state.model}   ·   Firmware: "
                f"{self._detail_value(state, 'Firmware')}   ·   Serial: "
                f"{self._detail_value(state, 'Serial')}",
                header,
            )
            identity.setObjectName("deviceIdentity")
            identity.setWordWrap(True)
            layout.addWidget(identity)
            return header

        def _build_overview_page(self, state: DevicePageState) -> object:
            page = QWidget(self._detail_content)
            layout = QVBoxLayout(page)
            layout.setContentsMargins(20, 18, 20, 18)
            layout.setSpacing(12)
            heading = QLabel("Device overview", page)
            heading.setObjectName("sectionHeading")
            layout.addWidget(heading)
            description = QLabel(
                "Identity and supported on-board features for this device.", page
            )
            description.setObjectName("sectionDescription")
            description.setWordWrap(True)
            layout.addWidget(description)

            details = QWidget(page)
            form = QFormLayout(details)
            form.setContentsMargins(0, 4, 0, 0)
            form.setHorizontalSpacing(24)
            form.setVerticalSpacing(9)
            for detail in state.identity:
                form.addRow(detail.label, QLabel(detail.value, details))
            if state.sections:
                form.addRow(
                    "Available hardware",
                    QLabel(
                        ", ".join(section.title for section in state.sections),
                        details,
                    ),
                )
            layout.addWidget(details)
            layout.addStretch()
            return page

        def _build_performance_page(
            self,
            path: str,
            performance: PerformanceState,
        ) -> object:
            page = QWidget(self._detail_content)
            layout = QVBoxLayout(page)
            layout.setContentsMargins(20, 18, 20, 18)
            layout.setSpacing(14)
            heading = QLabel("Performance", page)
            heading.setObjectName("sectionHeading")
            layout.addWidget(heading)
            description = QLabel(
                "Adjust sensitivity and response rate for this device.", page
            )
            description.setObjectName("sectionDescription")
            layout.addWidget(description)
            if performance.dpi is not None:
                self._add_dpi_controls(page, layout, path, performance.dpi)
            if performance.polling_rate is not None:
                self._add_polling_controls(
                    page,
                    layout,
                    path,
                    performance.polling_rate,
                )
            layout.addStretch()
            return page

        def _clear_detail_layout(self) -> None:
            self._feedback_label = None
            while self._detail_layout.count():
                item = self._detail_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()

        def _detail_value(self, state: DevicePageState, label: str) -> str:
            for detail in state.identity:
                if detail.label == label:
                    return detail.value
            return "Unavailable"

        def _restore_tab(self, path: str, tabs: object) -> None:
            selected_tab = self._selected_tabs.get(path, "Overview")
            for index in range(tabs.count()):
                if tabs.tabText(index).replace("&", "") == selected_tab:
                    tabs.setCurrentIndex(index)
                    return

        def _remember_tab(self, path: str, tabs: object, index: int) -> None:
            if index >= 0:
                self._selected_tabs[path] = tabs.tabText(index).replace("&", "")

        def _render_feedback(self, path: str) -> None:
            if self._feedback_label is None:
                return
            feedback = self._feedback_by_path.get(path)
            if feedback is None:
                self._feedback_label.setVisible(False)
                return
            message, is_error = feedback
            self._feedback_label.setText(message)
            self._feedback_label.setStyleSheet(
                (
                    "background: #402a2e; border: 1px solid #8a4c57; color: #ffdfe3;"
                    if is_error
                    else (
                        "background: #253b31; border: 1px solid #4d7d62; "
                        "color: #dcf6e5;"
                    )
                )
            )
            self._feedback_label.setVisible(True)

        def _set_feedback(self, path: str, message: str, *, is_error: bool) -> None:
            self._feedback_by_path[path] = (message, is_error)
            if path == self._displayed_path:
                self._render_feedback(path)

        def _set_performance_action_busy(self, busy: bool) -> None:
            self._performance_action_in_progress = busy
            for button in self._action_buttons:
                button.setEnabled(not busy)

        def _add_dpi_controls(
            self,
            parent: object,
            layout: object,
            path: str,
            dpi: DpiState,
        ) -> None:
            panel = QWidget(parent)
            panel.setObjectName("controlPanel")
            panel_layout = QVBoxLayout(panel)
            panel_layout.setContentsMargins(16, 14, 16, 16)
            panel_layout.setSpacing(10)
            title = QLabel("DPI sensitivity", panel)
            title.setObjectName("sectionHeading")
            panel_layout.addWidget(title)
            current = QLabel(
                f"Current DPI: {_format_dpi_pair(dpi.dpi_x, dpi.dpi_y)}",
                panel,
            )
            current.setObjectName("currentValue")
            panel_layout.addWidget(current)

            if not callable(getattr(self._provider, "set_dpi", None)):
                unavailable = QLabel(
                    "DPI changes are unavailable from the daemon.",
                    panel,
                )
                unavailable.setWordWrap(True)
                panel_layout.addWidget(unavailable)
                layout.addWidget(panel)
                return

            if not dpi.can_apply:
                unavailable = QLabel(
                    "DPI controls are unavailable until the device reports its "
                    "current value and maximum DPI.",
                    panel,
                )
                unavailable.setWordWrap(True)
                panel_layout.addWidget(unavailable)
                if dpi.stages:
                    panel_layout.addWidget(
                        QLabel(
                            "Advertised presets: "
                            + ", ".join(
                                _format_dpi_pair(dpi_x, dpi_y)
                                for dpi_x, dpi_y in dpi.stages
                            ),
                            panel,
                        )
                    )
                layout.addWidget(panel)
                return

            maximum = dpi.max_dpi
            dpi_x = dpi.dpi_x
            dpi_y = dpi.dpi_y
            assert maximum is not None
            assert dpi_x is not None
            assert dpi_y is not None
            step = min(100, maximum)

            linked_row = QWidget(panel)
            linked_layout = QHBoxLayout(linked_row)
            linked_layout.setContentsMargins(0, 0, 0, 0)
            linked_label = QLabel("&DPI", linked_row)
            linked_input = QSpinBox(linked_row)
            linked_label.setBuddy(linked_input)
            linked_input.setRange(1, maximum)
            linked_input.setSingleStep(step)
            linked_input.setValue(dpi_x)
            linked_layout.addWidget(linked_label)
            linked_layout.addWidget(linked_input, 1)
            panel_layout.addWidget(linked_row)

            axes_toggle = QCheckBox("&Set X and Y independently", panel)
            panel_layout.addWidget(axes_toggle)
            axis_controls = QWidget(panel)
            axes_form = QFormLayout(axis_controls)
            axes_form.setContentsMargins(0, 0, 0, 0)
            x_label = QLabel("&Horizontal DPI", axis_controls)
            x_input = QSpinBox(axis_controls)
            x_label.setBuddy(x_input)
            y_label = QLabel("&Vertical DPI", axis_controls)
            y_input = QSpinBox(axis_controls)
            y_label.setBuddy(y_input)
            for control, value in ((x_input, dpi_x), (y_input, dpi_y)):
                control.setRange(1, maximum)
                control.setSingleStep(step)
                control.setValue(value)
            axes_form.addRow(x_label, x_input)
            axes_form.addRow(y_label, y_input)
            axis_controls.setVisible(False)
            panel_layout.addWidget(axis_controls)

            def sync_linked_value(value: int) -> None:
                if not axes_toggle.isChecked():
                    x_input.setValue(value)
                    y_input.setValue(value)

            def toggle_axes(independent: bool) -> None:
                linked_row.setVisible(not independent)
                axis_controls.setVisible(independent)
                if not independent:
                    linked_value = x_input.value()
                    linked_input.setValue(linked_value)
                    y_input.setValue(linked_value)

            linked_input.valueChanged.connect(sync_linked_value)
            axes_toggle.toggled.connect(toggle_axes)

            if dpi.stages:
                presets_row = QWidget(panel)
                presets_layout = QHBoxLayout(presets_row)
                presets_layout.setContentsMargins(0, 0, 0, 0)
                presets_label = QLabel("DPI &preset", presets_row)
                presets = QComboBox(presets_row)
                presets.setObjectName("dpiPreset")
                presets_label.setBuddy(presets)
                for stage_x, stage_y in dpi.stages:
                    presets.addItem(_format_dpi_pair(stage_x, stage_y))
                presets_layout.addWidget(presets_label)
                presets_layout.addWidget(presets, 1)
                panel_layout.addWidget(presets_row)

                def select_preset(index: int) -> None:
                    if index < 0:
                        return
                    stage_x, stage_y = dpi.stages[index]
                    if stage_x != stage_y:
                        axes_toggle.setChecked(True)
                    linked_input.setValue(stage_x)
                    x_input.setValue(stage_x)
                    y_input.setValue(stage_y)

                presets.currentIndexChanged.connect(select_preset)

            range_label = QLabel(f"Range: 1–{maximum:,} DPI", panel)
            range_label.setObjectName("sectionDescription")
            panel_layout.addWidget(range_label)

            def target_values() -> tuple[int, int]:
                if axes_toggle.isChecked():
                    return x_input.value(), y_input.value()
                value = linked_input.value()
                return value, value

            apply = QPushButton("Apply &DPI", panel)
            apply.setObjectName("applyDpi")
            apply.clicked.connect(
                lambda: self._run_performance_action(
                    "set_dpi", "DPI", path, *target_values()
                )
            )
            panel_layout.addWidget(apply)
            self._action_buttons.append(apply)
            layout.addWidget(panel)

        def _add_polling_controls(
            self,
            parent: object,
            layout: object,
            path: str,
            polling_rate: PollingRateState,
        ) -> None:
            panel = QWidget(parent)
            panel.setObjectName("controlPanel")
            panel_layout = QVBoxLayout(panel)
            panel_layout.setContentsMargins(16, 14, 16, 16)
            panel_layout.setSpacing(10)
            title = QLabel("Polling rate", panel)
            title.setObjectName("sectionHeading")
            panel_layout.addWidget(title)
            current = (
                "Unavailable"
                if polling_rate.poll_rate is None
                else f"{polling_rate.poll_rate:,} Hz"
            )
            current_label = QLabel(f"Current rate: {current}", panel)
            current_label.setObjectName("currentValue")
            panel_layout.addWidget(current_label)

            if not callable(getattr(self._provider, "set_poll_rate", None)):
                unavailable = QLabel(
                    "Polling-rate changes are unavailable from the daemon.",
                    panel,
                )
                unavailable.setWordWrap(True)
                panel_layout.addWidget(unavailable)
                layout.addWidget(panel)
                return

            if not polling_rate.can_apply:
                unavailable = QLabel(
                    "Supported polling rates are unavailable from this device.",
                    panel,
                )
                unavailable.setWordWrap(True)
                panel_layout.addWidget(unavailable)
                layout.addWidget(panel)
                return

            selection_row = QWidget(panel)
            selection_layout = QHBoxLayout(selection_row)
            selection_layout.setContentsMargins(0, 0, 0, 0)
            selection_label = QLabel("&Polling rate", selection_row)
            selection = QComboBox(selection_row)
            selection_label.setBuddy(selection)
            for rate in polling_rate.supported_rates:
                selection.addItem(f"{rate:,} Hz")
            if polling_rate.poll_rate in polling_rate.supported_rates:
                selection.setCurrentIndex(
                    polling_rate.supported_rates.index(polling_rate.poll_rate)
                )
            selection_layout.addWidget(selection_label)
            selection_layout.addWidget(selection, 1)
            panel_layout.addWidget(selection_row)

            apply = QPushButton("Apply &polling rate", panel)
            apply.clicked.connect(
                lambda: self._run_performance_action(
                    "set_poll_rate",
                    "Polling rate",
                    path,
                    polling_rate.supported_rates[selection.currentIndex()],
                )
            )
            panel_layout.addWidget(apply)
            self._action_buttons.append(apply)
            layout.addWidget(panel)

        def _run_performance_action(
            self,
            method_name: str,
            action_name: str,
            path: str,
            *values: int,
        ) -> None:
            if self._performance_action_in_progress:
                return
            action = getattr(self._provider, method_name, None)
            if not callable(action):
                self._set_feedback(
                    path,
                    f"{action_name} controls are unavailable from the daemon.",
                    is_error=True,
                )
                return
            self._set_performance_action_busy(True)
            self._set_feedback(path, f"Applying {action_name}…", is_error=False)

            def invoke() -> None:
                try:
                    asyncio.run(action(path, *values))
                except Exception as error:
                    self._bridge.action_completed.emit(action_name, path, error)
                else:
                    self._bridge.action_completed.emit(action_name, path, None)

            Thread(
                target=invoke,
                name="openrazer-performance-apply",
                daemon=True,
            ).start()

        def _finish_performance_action(
            self,
            action_name: str,
            path: str,
            error: object,
        ) -> None:
            if isinstance(error, Exception):
                feedback = f"Could not apply {action_name}: {_error_text(error)}"
                is_error = True
            else:
                feedback = f"{action_name} applied."
                is_error = False
            self._pending_action_feedback = (path, feedback, is_error)
            self._set_feedback(
                path,
                f"{feedback} Refreshing device settings…",
                is_error=is_error,
            )
            self.refresh_devices(after_action=True)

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
    """Launch the standalone OpenRazer device controls."""

    try:
        (_, QApplication, *_) = _load_qt()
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
    "DpiState",
    "GuiDependencyError",
    "OpenRazerWindow",
    "PerformanceState",
    "PollingRateState",
    "device_page_state",
    "main",
]