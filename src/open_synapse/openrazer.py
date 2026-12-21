"""Read-only discovery of OpenRazer devices exposed on the session D-Bus."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

OPENRAZER_SERVICE = "org.razer"
DEVICE_ROOT = "/org/razer/device"
MISC_INTERFACE = "razer.device.misc"
DEVICE_MANAGER_PATH = "/org/razer"
DEVICE_MANAGER_INTERFACE = "razer.devices"

LIGHTING_CHROMA_INTERFACE = "razer.device.lighting.chroma"
LIGHTING_BRIGHTNESS_INTERFACE = "razer.device.lighting.brightness"
LIGHTING_CUSTOM_INTERFACE = "razer.device.lighting.custom"
LIGHTING_ZONE_INTERFACES = (
    ("razer.device.lighting.logo", "Logo"),
    ("razer.device.lighting.scroll", "Scroll"),
    ("razer.device.lighting.left", "Left"),
    ("razer.device.lighting.right", "Right"),
    ("razer.device.lighting.backlight", "Backlight"),
)


def zone_static_method(zone: str) -> str:
    """The solid-colour setter a named lighting zone must expose to be usable."""

    return f"set{zone}Static"


_LIGHTING_INTERFACES = frozenset(
    {LIGHTING_CHROMA_INTERFACE, LIGHTING_BRIGHTNESS_INTERFACE, LIGHTING_CUSTOM_INTERFACE}
    | {name for name, _ in LIGHTING_ZONE_INTERFACES}
)
_LIGHTING_METHOD = re.compile("(get|set)[A-Z][A-Za-z]*")


CAPABILITY_BATTERY = "battery"
CAPABILITY_CHARGING = "charging"
CAPABILITY_IDLE_SLEEP = "idle_sleep"
CAPABILITY_DPI = "dpi"
CAPABILITY_POLLING_RATE = "polling_rate"
CAPABILITY_HARDWARE_LIGHTING = "hardware_lighting"
CAPABILITY_BRIGHTNESS = "brightness"
CAPABILITY_KEYBOARD_TOGGLES = "keyboard_toggles"
CAPABILITY_MACRO_DEVICE_CONTROLS = "macro_device_controls"
CAPABILITY_DEDICATED_MACRO_KEYS = "dedicated_macro_keys"

_CAPABILITIES_BY_INTERFACE = {
    "razer.device.power": frozenset(
        {
            CAPABILITY_BATTERY,
            CAPABILITY_CHARGING,
            CAPABILITY_IDLE_SLEEP,
        }
    ),
    "razer.device.dpi": frozenset({CAPABILITY_DPI}),
    "razer.device.lighting.chroma": frozenset({CAPABILITY_HARDWARE_LIGHTING}),
    "razer.device.lighting.brightness": frozenset(
        {CAPABILITY_HARDWARE_LIGHTING, CAPABILITY_BRIGHTNESS}
    ),
    "razer.device.lighting.channel": frozenset(
        {CAPABILITY_HARDWARE_LIGHTING, CAPABILITY_BRIGHTNESS}
    ),
    "razer.device.led.gamemode": frozenset({CAPABILITY_KEYBOARD_TOGGLES}),
    "razer.device.led.macromode": frozenset({CAPABILITY_KEYBOARD_TOGGLES}),
    "razer.device.misc.keyswitchoptimization": frozenset(
        {CAPABILITY_KEYBOARD_TOGGLES}
    ),
    "razer.device.macro": frozenset({CAPABILITY_MACRO_DEVICE_CONTROLS}),
}
_READ_ONLY_MISC_METHODS = frozenset(
    {
        "getDeviceName",
        "getVidPid",
        "getSerial",
        "getFirmware",
        "getDeviceType",
        "hasMatrix",
        "getMatrixDimensions",
        "getPollRate",
        "getSupportedPollRates",
        "hasDedicatedMacroKeys",
    }
)
_UNAVAILABLE = object()
_FIRST_CAPITAL = re.compile("(.)([A-Z][a-z]+)")
_SECOND_CAPITAL = re.compile("([a-z0-9])([A-Z])")


@runtime_checkable
class OpenRazerTransport(Protocol):
    """Read-only D-Bus operations required to discover OpenRazer devices."""

    async def list_device_paths(self) -> Sequence[str]:
        """Return the D-Bus paths directly below :data:`DEVICE_ROOT`."""

    async def get_interface_names(self, object_path: str) -> Collection[str]:
        """Return the interfaces introspected for one device object."""

    async def call_misc(self, object_path: str, method: str) -> object:
        """Call a no-argument method on ``razer.device.misc``."""




@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    """A stable, read-only snapshot of one OpenRazer device object."""

    object_path: str
    name: str | None = None
    usb_vid: int | None = None
    usb_pid: int | None = None
    serial: str | None = None
    firmware: str | None = None
    device_type: str | None = None
    matrix_dimensions: tuple[int, int] | None = None
    capabilities: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        capabilities = self.capabilities
        if not isinstance(capabilities, frozenset):
            capabilities = frozenset(capabilities)
        if not all(isinstance(capability, str) for capability in capabilities):
            raise TypeError("capabilities must contain only strings")
        object.__setattr__(self, "capabilities", capabilities)

        matrix_dimensions = self.matrix_dimensions
        if matrix_dimensions is not None and not isinstance(matrix_dimensions, tuple):
            object.__setattr__(self, "matrix_dimensions", tuple(matrix_dimensions))


class DeviceEventKind(StrEnum):
    """A transition observed by :class:`DeviceWatcher`."""

    INITIAL = "initial"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    CHANGED = "changed"


@dataclass(frozen=True, slots=True)
class DeviceEvent:
    """An immutable device transition.

    ``device`` holds the current snapshot, except for a disconnection where it
    holds the last snapshot. ``previous`` is populated only for a change.
    """

    kind: DeviceEventKind
    device: DiscoveredDevice
    previous: DiscoveredDevice | None = None


def infer_capabilities(interface_names: Collection[str]) -> frozenset[str]:
    """Infer capabilities strictly from upstream OpenRazer interface names."""

    capabilities: set[str] = set()
    for name in interface_names:
        if isinstance(name, str):
            capabilities.update(_CAPABILITIES_BY_INTERFACE.get(name, ()))
    return frozenset(capabilities)


async def discover_devices(
    transport: OpenRazerTransport,
) -> tuple[DiscoveredDevice, ...]:
    """Discover supported OpenRazer devices without sending a write request.

    Devices are sorted by object path so callers observe stable ordering. A
    failure while reading optional misc data returns a partial record; a
    mandatory introspection failure is withheld until a later poll can produce
    a coherent record.
    """

    devices, _ = await _discover_snapshot(transport)
    return devices


async def _discover_snapshot(
    transport: OpenRazerTransport,
) -> tuple[tuple[DiscoveredDevice, ...], frozenset[str]]:
    paths = await transport.list_device_paths()
    device_paths = sorted({path for path in paths if _is_device_path(path)})
    devices: list[DiscoveredDevice] = []
    unresolved_paths: set[str] = set()

    for object_path in device_paths:
        try:
            device = await _discover_device(transport, object_path)
        except Exception:
            device = None
        if device is None:
            unresolved_paths.add(object_path)
        else:
            devices.append(device)

    return tuple(devices), frozenset(unresolved_paths)


async def _discover_device(
    transport: OpenRazerTransport,
    object_path: str,
) -> DiscoveredDevice | None:
    interface_names = await _read_interface_names(transport, object_path)
    if interface_names is None:
        return None

    capabilities = set(infer_capabilities(interface_names))
    if CAPABILITY_HARDWARE_LIGHTING not in capabilities and any(
        name in interface_names for name, _ in LIGHTING_ZONE_INTERFACES
    ):
        zone_static = await _has_zone_static(transport, object_path)
        if zone_static is None:
            return None
        if zone_static:
            capabilities.add(CAPABILITY_HARDWARE_LIGHTING)
    if MISC_INTERFACE not in interface_names:
        return DiscoveredDevice(
            object_path=object_path,
            capabilities=frozenset(capabilities),
        )

    name = _as_text(await _optional_misc(transport, object_path, "getDeviceName"))
    usb_vid, usb_pid = _as_usb_ids(
        await _optional_misc(transport, object_path, "getVidPid")
    )
    serial = _as_text(await _optional_misc(transport, object_path, "getSerial"))
    firmware = _as_text(await _optional_misc(transport, object_path, "getFirmware"))
    device_type = _as_text(
        await _optional_misc(transport, object_path, "getDeviceType")
    )

    matrix_dimensions: tuple[int, int] | None = None
    if await _optional_misc(transport, object_path, "hasMatrix") is True:
        matrix_dimensions = _as_matrix_dimensions(
            await _optional_misc(transport, object_path, "getMatrixDimensions")
        )

    poll_rate = await _optional_misc(transport, object_path, "getPollRate")
    supported_poll_rates = await _optional_misc(
        transport,
        object_path,
        "getSupportedPollRates",
    )
    if poll_rate is not _UNAVAILABLE or supported_poll_rates is not _UNAVAILABLE:
        capabilities.add(CAPABILITY_POLLING_RATE)

    if await _optional_misc(
        transport,
        object_path,
        "hasDedicatedMacroKeys",
    ) is True:
        capabilities.add(CAPABILITY_DEDICATED_MACRO_KEYS)

    return DiscoveredDevice(
        object_path=object_path,
        name=name,
        usb_vid=usb_vid,
        usb_pid=usb_pid,
        serial=serial,
        firmware=firmware,
        device_type=device_type,
        matrix_dimensions=matrix_dimensions,
        capabilities=frozenset(capabilities),
    )


async def _has_zone_static(transport: object, object_path: str) -> bool | None:
    """Whether any named zone exposes its Static setter; ``None`` if introspection fails.

    Zones that only toggle on/off or set brightness cannot show an effect, so
    they must not grant a Lighting tab.
    """

    get_methods = getattr(transport, "get_interface_methods", None)
    if get_methods is None:
        return False
    try:
        methods = await get_methods(object_path)
    except Exception:
        return None
    return any(
        zone_static_method(zone) in methods.get(interface, ())
        for interface, zone in LIGHTING_ZONE_INTERFACES
    )


async def _read_interface_names(
    transport: OpenRazerTransport,
    object_path: str,
) -> frozenset[str] | None:
    try:
        names = await transport.get_interface_names(object_path)
    except Exception:
        return None
    return frozenset(name for name in names if isinstance(name, str))


async def _optional_misc(
    transport: OpenRazerTransport,
    object_path: str,
    method: str,
) -> object:
    try:
        return await transport.call_misc(object_path, method)
    except Exception:
        return _UNAVAILABLE


def _is_device_path(path: object) -> bool:
    prefix = f"{DEVICE_ROOT}/"
    return (
        isinstance(path, str)
        and path.startswith(prefix)
        and bool(path[len(prefix) :])
        and "/" not in path[len(prefix) :]
    )


def _as_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _as_usb_ids(value: object) -> tuple[int | None, int | None]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return None, None
    if len(value) < 2:
        return None, None
    return _as_usb_id(value[0]), _as_usb_id(value[1])


def _as_usb_id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 0xFFFF else None


def _as_matrix_dimensions(value: object) -> tuple[int, int] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return None
    if len(value) != 2:
        return None

    rows, columns = value
    if (
        isinstance(rows, bool)
        or not isinstance(rows, int)
        or isinstance(columns, bool)
        or not isinstance(columns, int)
        or rows <= 0
        or columns <= 0
    ):
        return None
    return rows, columns


class DeviceWatcher:
    """Poll device snapshots and emit ordered, cancellation-safe transitions."""

    def __init__(
        self,
        transport: OpenRazerTransport,
        *,
        poll_interval: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if poll_interval < 0:
            raise ValueError("poll_interval must not be negative")
        self._transport = transport
        self._poll_interval = poll_interval
        self._sleep = sleep
        self._initialized = False
        self._previous: dict[str, DiscoveredDevice] = {}
    @property
    def current_devices(self) -> tuple[DiscoveredDevice, ...]:
        """Return the last coherent snapshot in stable object-path order."""

        return tuple(self._previous[path] for path in sorted(self._previous))


    async def poll(self) -> tuple[DeviceEvent, ...]:
        """Perform one deterministic discovery poll.

        Initial, connected, disconnected, and changed events are each ordered
        by object path. When a poll contains several transition types, their
        groups appear in that order.
        """

        devices, unresolved_paths = await _discover_snapshot(self._transport)
        current = {device.object_path: device for device in devices}
        for object_path in unresolved_paths:
            previous = self._previous.get(object_path)
            if previous is not None:
                current[object_path] = previous

        if not self._initialized:
            events = tuple(
                DeviceEvent(DeviceEventKind.INITIAL, current[path])
                for path in sorted(current)
            )
            self._initialized = True
        else:
            connected = tuple(
                DeviceEvent(DeviceEventKind.CONNECTED, current[path])
                for path in sorted(current.keys() - self._previous.keys())
            )
            disconnected = tuple(
                DeviceEvent(DeviceEventKind.DISCONNECTED, self._previous[path])
                for path in sorted(self._previous.keys() - current.keys())
            )
            changed = tuple(
                DeviceEvent(
                    DeviceEventKind.CHANGED,
                    current[path],
                    previous=self._previous[path],
                )
                for path in sorted(current.keys() & self._previous.keys())
                if current[path] != self._previous[path]
            )
            events = connected + disconnected + changed

        self._previous = current
        return events

    async def events(self) -> AsyncIterator[DeviceEvent]:
        """Yield transition events until the consumer closes or cancels it.

        No cancellation exception is caught, so cancelling the consuming task
        interrupts a pending sleep immediately and performs no further poll.
        """

        while True:
            for event in await self.poll():
                yield event
            await self._sleep(self._poll_interval)


class DBusNextTransport:
    """Concrete session-bus transport, importing :mod:`dbus_next` on connect."""

    def __init__(self, bus: Any) -> None:
        self._bus = bus
        self._interfaces: dict[tuple[str, str], Any] = {}
        self._misc_interfaces: dict[str, Any] = {}

    @property
    def bus(self) -> Any:
        """Expose the connected session bus for application-owned exports."""

        return self._bus

    def disconnect(self) -> None:
        """Close the session-bus connection when the application daemon stops."""

        self._bus.disconnect()

    @classmethod
    async def connect(cls) -> DBusNextTransport:
        """Connect to the session bus without importing ``dbus_next`` earlier."""

        from dbus_next import BusType
        from dbus_next.aio import MessageBus

        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        return cls(bus)

    async def list_device_paths(self) -> tuple[str, ...]:
        """Enumerate ``/org/razer/device/*`` through ``razer.devices``."""

        self._misc_interfaces.clear()
        self._interfaces.clear()
        node = await self._bus.introspect(OPENRAZER_SERVICE, DEVICE_MANAGER_PATH)
        proxy = self._bus.get_proxy_object(
            OPENRAZER_SERVICE,
            DEVICE_MANAGER_PATH,
            node,
        )
        device_manager = proxy.get_interface(DEVICE_MANAGER_INTERFACE)
        serials = await getattr(device_manager, _dbus_call_name("getDevices"))()

        paths: set[str] = set()
        for serial in serials:
            if not isinstance(serial, str):
                continue
            object_path = f"{DEVICE_ROOT}/{serial}"
            if _is_device_path(object_path):
                paths.add(object_path)
        return tuple(sorted(paths))

    async def get_interface_names(self, object_path: str) -> frozenset[str]:
        """Introspect one device and retain its misc proxy for this poll."""

        node = await self._bus.introspect(OPENRAZER_SERVICE, object_path)
        proxy = self._bus.get_proxy_object(OPENRAZER_SERVICE, object_path, node)
        for interface in getattr(node, "interfaces", ()):
            name = getattr(interface, "name", None)
            if not isinstance(name, str):
                continue
            try:
                self._interfaces[(object_path, name)] = proxy.get_interface(name)
            except Exception:
                self._interfaces.pop((object_path, name), None)
        misc = self._interfaces.get((object_path, MISC_INTERFACE))
        if misc is not None:
            self._misc_interfaces[object_path] = misc
        else:
            self._misc_interfaces.pop(object_path, None)

        return frozenset(
            name
            for interface in getattr(node, "interfaces", ())
            if isinstance(name := getattr(interface, "name", None), str)
        )

    async def call_misc(self, object_path: str, method: str) -> object:
        """Call one allowlisted read-only method on ``razer.device.misc``."""

        if method not in _READ_ONLY_MISC_METHODS:
            raise ValueError(f"Unsupported read-only misc method: {method}")

        interface = await self._interface(object_path, MISC_INTERFACE)
        call = getattr(interface, _dbus_call_name(method))
        return await call()

    async def get_interface_methods(self, object_path: str) -> dict[str, frozenset[str]]:
        """Introspect one device and return its method names per interface."""

        node = await self._bus.introspect(OPENRAZER_SERVICE, object_path)
        methods: dict[str, frozenset[str]] = {}
        for interface in getattr(node, "interfaces", ()):
            name = getattr(interface, "name", None)
            if not isinstance(name, str):
                continue
            methods[name] = frozenset(
                method_name
                for method in getattr(interface, "methods", ())
                if isinstance(method_name := getattr(method, "name", None), str)
            )
        return methods

    async def call_lighting(
        self, object_path: str, interface_name: str, method: str, *arguments: object
    ) -> object:
        """Call one getter or setter on an upstream OpenRazer lighting interface."""

        if interface_name not in _LIGHTING_INTERFACES:
            raise ValueError(f"Unsupported lighting interface: {interface_name}")
        if _LIGHTING_METHOD.fullmatch(method) is None:
            raise ValueError(f"Unsupported lighting method: {method}")
        interface = await self._interface(object_path, interface_name)
        return await getattr(interface, _dbus_call_name(method))(*arguments)

    async def get_effect_sync(self) -> bool:
        """Return whether the daemon mirrors lighting writes across devices."""

        manager = await self._interface(DEVICE_MANAGER_PATH, DEVICE_MANAGER_INTERFACE)
        return bool(await manager.call_get_sync_effects())

    async def set_effect_sync(self, enabled: bool) -> None:
        """Toggle the daemon's runtime (non-persisted) cross-device effect mirroring."""

        manager = await self._interface(DEVICE_MANAGER_PATH, DEVICE_MANAGER_INTERFACE)
        await manager.call_sync_effects(enabled)

    async def get_dpi(self, object_path: str) -> object:
        return await self._performance_read(object_path, "razer.device.dpi", "getDPI")

    async def get_max_dpi(self, object_path: str) -> object:
        return await self._performance_read(object_path, "razer.device.dpi", "maxDPI")

    async def get_dpi_stages(self, object_path: str) -> object:
        return await self._performance_read(object_path, "razer.device.dpi", "getDPIStages")

    async def get_poll_rate(self, object_path: str) -> object:
        return await self._performance_read(object_path, MISC_INTERFACE, "getPollRate")

    async def get_supported_poll_rates(self, object_path: str) -> object:
        return await self._performance_read(
            object_path, MISC_INTERFACE, "getSupportedPollRates"
        )

    async def set_dpi(self, object_path: str, x: int, y: int) -> None:
        await self._performance_write(object_path, "razer.device.dpi", "setDPI", x, y)

    async def set_poll_rate(self, object_path: str, rate: int) -> None:
        await self._performance_write(object_path, MISC_INTERFACE, "setPollRate", rate)

    async def get_power_state(self, object_path: str) -> tuple[float | None, bool | None]:
        """Read optional battery state through documented OpenRazer D-Bus methods."""

        power = await self._interface(object_path, "razer.device.power")
        battery: float | None = None
        charging: bool | None = None
        try:
            candidate = await power.call_get_battery()
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                battery = float(candidate)
        except Exception:
            pass
        try:
            candidate = await power.call_is_charging()
            if isinstance(candidate, bool):
                charging = candidate
        except Exception:
            pass
        return battery, charging

    async def _performance_read(
        self, object_path: str, interface_name: str, method: str
    ) -> object:
        interface = await self._interface(object_path, interface_name)
        return await getattr(interface, _dbus_call_name(method))()

    async def _performance_write(
        self, object_path: str, interface_name: str, method: str, *arguments: int
    ) -> None:
        interface = await self._interface(object_path, interface_name)
        await getattr(interface, _dbus_call_name(method))(*arguments)

    async def _interface(self, object_path: str, interface_name: str) -> Any:
        cached = self._interfaces.get((object_path, interface_name))
        if cached is not None:
            return cached
        node = await self._bus.introspect(OPENRAZER_SERVICE, object_path)
        proxy = self._bus.get_proxy_object(OPENRAZER_SERVICE, object_path, node)
        interface = proxy.get_interface(interface_name)
        self._interfaces[(object_path, interface_name)] = interface
        return interface


def _dbus_call_name(method: str) -> str:
    first_pass = _FIRST_CAPITAL.sub(r"\1_\2", method)
    return f"call_{_SECOND_CAPITAL.sub(r'\1_\2', first_pass).lower()}"
