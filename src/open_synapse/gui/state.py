"""Pure, Qt-free device page state for the Synapse-style GUI."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import os


CAPABILITY_BATTERY = "battery"
CAPABILITY_CHARGING = "charging"
CAPABILITY_DPI = "dpi"
CAPABILITY_POLLING_RATE = "polling_rate"
CAPABILITY_HARDWARE_LIGHTING = "hardware_lighting"
CAPABILITY_BRIGHTNESS = "brightness"
CAPABILITY_KEYBOARD_TOGGLES = "keyboard_toggles"
CAPABILITY_MACRO_DEVICE_CONTROLS = "macro_device_controls"
CAPABILITY_DEDICATED_MACRO_KEYS = "dedicated_macro_keys"
CAPABILITY_CAMERA_CONTROLS = "camera_controls"
CAPABILITY_AUDIO_CONTROLS = "audio_controls"

_KEYBOARD_CATEGORY_CAPABILITIES = frozenset(
    {
        CAPABILITY_KEYBOARD_TOGGLES,
        CAPABILITY_MACRO_DEVICE_CONTROLS,
        CAPABILITY_DEDICATED_MACRO_KEYS,
    }
)


class GuiDependencyError(RuntimeError):
    """Raised when a caller launches the GUI without its Qt dependency."""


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
    kind: str = "generic"
    vid: int | None = None
    pid: int | None = None
    firmware: str = "Unavailable"
    serial: str = "Unavailable"

    @property
    def has_performance(self) -> bool:
        """Whether the selected device should expose a Performance page."""

        return self.performance is not None

    @property
    def has_lighting(self) -> bool:
        """Whether the device advertises any lighting control."""

        return any(
            capability in (CAPABILITY_HARDWARE_LIGHTING, CAPABILITY_BRIGHTNESS)
            for capability in self.capabilities
        )

    @property
    def has_audio(self) -> bool:
        """Whether the device advertises volume and mute control."""

        return CAPABILITY_AUDIO_CONTROLS in self.capabilities

    @property
    def has_camera(self) -> bool:
        """Whether the device advertises camera controls."""

        return CAPABILITY_CAMERA_CONTROLS in self.capabilities

    @property
    def usb_id(self) -> str | None:
        """Lowercase ``vid:pid`` text as used by input triggers."""

        if self.vid is None or self.pid is None:
            return None
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def tabs(self) -> tuple[str, ...]:
        """Synapse-style device tabs, gated by device kind and capabilities."""

        tabs: list[str] = []
        if self.kind in (KIND_KEYBOARD, KIND_MOUSE, KIND_KEYPAD):
            tabs.append(TAB_CUSTOMIZE)
        if self.has_audio:
            tabs.append(TAB_AUDIO)
        if self.has_camera:
            tabs.append(TAB_CAMERA)
        if self.has_lighting:
            tabs.append(TAB_LIGHTING)
        if self.performance is not None:
            tabs.append(TAB_PERFORMANCE)
        if self.battery is not None:
            tabs.append(TAB_POWER)
        tabs.append(TAB_INFO)
        return tuple(tabs)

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
    (
        "Audio",
        frozenset({CAPABILITY_AUDIO_CONTROLS}),
        "Volume and mute are available.",
    ),
    (
        "Camera",
        frozenset({CAPABILITY_CAMERA_CONTROLS}),
        "Camera controls are available.",
    ),
)


KIND_KEYBOARD = "keyboard"
KIND_MOUSE = "mouse"
KIND_DOCK = "dock"
KIND_SPEAKER = "speaker"
KIND_WEBCAM = "webcam"
KIND_KEYPAD = "keypad"
KIND_HEADSET = "headset"
KIND_MOUSEMAT = "mousemat"
KIND_ACCESSORY = "accessory"
KIND_GENERIC = "generic"

TAB_CUSTOMIZE = "CUSTOMIZE"
TAB_AUDIO = "AUDIO"
TAB_CAMERA = "CAMERA"
TAB_LIGHTING = "LIGHTING"
TAB_PERFORMANCE = "PERFORMANCE"
TAB_POWER = "POWER"
TAB_INFO = "INFO"

_KIND_NAME_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Model names first: "Naga V2 Pro (Docked)" is a mouse, "Mouse Dock Pro" a dock.
    (KIND_MOUSE, ("naga", "deathadder", "basilisk", "viper", "orochi", "mamba", "cobra", "lancehead")),
    (KIND_KEYBOARD, ("blackwidow", "huntsman", "ornata", "cynosa", "deathstalker")),
    (KIND_SPEAKER, ("leviathan",)),
    (KIND_WEBCAM, ("kiyo", "webcam")),
    (KIND_DOCK, ("dock", "charging pad", "base station")),
    (KIND_KEYBOARD, ("keyboard",)),
    (KIND_MOUSE, ("mouse",)),
)


_OPENRAZER_TYPE_KINDS = {
    "keyboard": KIND_KEYBOARD,
    "mouse": KIND_MOUSE,
    "keypad": KIND_KEYPAD,
    "headset": KIND_HEADSET,
    "mousemat": KIND_MOUSEMAT,
}
# OpenRazer files docks, speakers and webcams under "accessory"; their names
# say what they really are, so those hints still win for that type.
_ACCESSORY_HINT_KINDS = frozenset({KIND_SPEAKER, KIND_WEBCAM, KIND_DOCK})


_LAPTOP_NAME = re.compile(r"razer (blade|book)\b", re.IGNORECASE)


def is_laptop(device_name: str) -> bool:
    """Whether a model name is a Razer laptop; OpenRazer reports no laptop flag."""

    return _LAPTOP_NAME.match(device_name.strip()) is not None


def device_kind(device: Mapping[str, object], capabilities: Sequence[str] = ()) -> str:
    """Classify a snapshot as keyboard, mouse, dock or generic for artwork and tabs."""

    razer_type = _text(device.get("device_type"), "").lower()
    if razer_type in _OPENRAZER_TYPE_KINDS:
        return _OPENRAZER_TYPE_KINDS[razer_type]
    if razer_type == "accessory":
        name = _text(device.get("name"), "").lower()
        for kind, hints in _KIND_NAME_HINTS:
            if kind in _ACCESSORY_HINT_KINDS and any(hint in name for hint in hints):
                return kind
        return KIND_ACCESSORY
    for key in ("category", "device_type", "kind"):
        category = _text(device.get(key), "").lower()
        if category in (KIND_KEYBOARD, KIND_MOUSE, KIND_DOCK, KIND_SPEAKER, KIND_WEBCAM):
            return category
    name = _text(device.get("name"), "").lower()
    for kind, hints in _KIND_NAME_HINTS:
        if any(hint in name for hint in hints):
            return kind
    if any(capability in _KEYBOARD_CATEGORY_CAPABILITIES for capability in capabilities):
        return KIND_KEYBOARD
    if CAPABILITY_AUDIO_CONTROLS in capabilities:
        return KIND_SPEAKER
    if CAPABILITY_CAMERA_CONTROLS in capabilities:
        return KIND_WEBCAM
    if CAPABILITY_DPI in capabilities:
        return KIND_MOUSE
    return KIND_GENERIC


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
            *(
                (Detail("Status", _text(device.get("status"), "")),)
                if _text(device.get("status"), "")
                else ()
            ),
        ),
        capabilities=capabilities,
        battery=battery,
        sections=tuple(
            CapabilitySection(title, description)
            for title, required_capabilities, description in _SECTION_RULES
            if any(capability in required_capabilities for capability in capabilities)
        ),
        performance=_performance_state(device, capabilities),
        kind=device_kind(device, capabilities),
        vid=vid,
        pid=pid,
        firmware=firmware,
        serial=serial,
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
            if category.strip().lower() == KIND_MOUSEMAT:
                return "Mouse Mat"
            return category.replace("_", " ").title()
    kind = _text(device.get("kind"), "")
    if kind in (KIND_SPEAKER, KIND_WEBCAM):
        return kind.title()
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
            return f"{round(battery.percent)}% battery"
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
        else f"{round(battery.percent)}%"
    )
    if battery.is_charging is True:
        return f"{percent} · Charging"
    if battery.is_charging is False:
        return f"{percent} · On battery"
    return percent


def _error_text(error: object) -> str:
    text = str(error).strip()
    return text or type(error).__name__

