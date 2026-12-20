"""Asynchronous application client used by the Synapse-style GUI.

``AppClient`` talks to the open-synapse background daemon over the session
bus.  Device snapshots and performance writes are delegated to an existing
device provider (normally :class:`open_synapse.cli.ApplicationDBusDeviceProvider`);
the Lighting, Profiles and Input interfaces are called directly.  Interfaces
the running daemon does not export are reported through :attr:`available` so
the GUI can show a "backend not available" state instead of failing.

``FakeClient`` implements the same API in memory with realistic data for the
user's three devices.  Tests and the ``OPEN_SYNAPSE_DEMO=1`` preview use it.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .ipc import APPLICATION_BUS_NAME, DEVICE_MANAGER_INTERFACE, DEVICE_MANAGER_OBJECT_PATH


LIGHTING_INTERFACE = "net.it247.OpenSynapse.Lighting"
PROFILES_INTERFACE = "net.it247.OpenSynapse.Profiles"
INPUT_INTERFACE = "net.it247.OpenSynapse.Input"
APPLICATION_OBJECT_PATH = DEVICE_MANAGER_OBJECT_PATH

BACKEND_LIGHTING = "lighting"
BACKEND_PROFILES = "profiles"
BACKEND_INPUT = "input"
ALL_BACKENDS = frozenset({BACKEND_LIGHTING, BACKEND_PROFILES, BACKEND_INPUT})

EVENT_LIGHTING_CHANGED = "lighting_changed"
EVENT_PROFILE_CHANGED = "profile_changed"
EVENT_RECORDING_PROGRESS = "recording_progress"
_EVENTS = (EVENT_LIGHTING_CHANGED, EVENT_PROFILE_CHANGED, EVENT_RECORDING_PROGRESS)

_INTERFACES = {
    BACKEND_LIGHTING: LIGHTING_INTERFACE,
    BACKEND_PROFILES: PROFILES_INTERFACE,
    BACKEND_INPUT: INPUT_INTERFACE,
}
_BACKEND_LABELS = {
    BACKEND_LIGHTING: "Lighting",
    BACKEND_PROFILES: "Profiles",
    BACKEND_INPUT: "Input",
}


class ClientError(RuntimeError):
    """A daemon call failed; the message is suitable for display."""


class BackendUnavailableError(ClientError):
    """The running daemon does not export the requested interface."""


@runtime_checkable
class DeviceProvider(Protocol):
    """Asynchronous source of device discovery snapshots."""

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Return the currently discovered device mappings."""


@dataclass(frozen=True, slots=True)
class EffectInfo:
    id: str
    label: str
    colors: int
    speed: bool
    direction: bool


@dataclass(frozen=True, slots=True)
class LightingInfo:
    device_path: str
    effects: tuple[EffectInfo, ...]
    brightness: int | None
    effect: Mapping[str, object] | None
    matrix: tuple[int, int] | None
    per_key: bool

    def effect_info(self, effect_id: str) -> EffectInfo | None:
        for effect in self.effects:
            if effect.id == effect_id:
                return effect
        return None


@dataclass(frozen=True, slots=True)
class ProfileSummary:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class Layer:
    id: str
    name: str
    is_base: bool


@dataclass(frozen=True, slots=True)
class Binding:
    id: str
    layer_id: str
    trigger: str
    action: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Macro:
    id: str
    name: str
    events: tuple[Mapping[str, object], ...]

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "events": [dict(event) for event in self.events],
        }


@dataclass(frozen=True, slots=True)
class ProfileState:
    active_profile_id: str
    profiles: tuple[ProfileSummary, ...]
    layers: tuple[Layer, ...]
    bindings: tuple[Binding, ...]
    macros: tuple[Macro, ...]

    @property
    def active_profile(self) -> ProfileSummary | None:
        for profile in self.profiles:
            if profile.id == self.active_profile_id:
                return profile
        return None

    @property
    def base_layer(self) -> Layer | None:
        for layer in self.layers:
            if layer.is_base:
                return layer
        return self.layers[0] if self.layers else None

    def binding(self, layer_id: str, trigger: str) -> Binding | None:
        for binding in self.bindings:
            if binding.layer_id == layer_id and binding.trigger == trigger:
                return binding
        return None

    def macro(self, macro_id: str) -> Macro | None:
        for macro in self.macros:
            if macro.id == macro_id:
                return macro
        return None


@dataclass(frozen=True, slots=True)
class InputDevice:
    usb_id: str
    name: str
    kind: str
    device_path: str
    triggers: tuple[str, ...]
    grabbed: bool


@dataclass(frozen=True, slots=True)
class EngineStatus:
    enabled: bool
    grabbed: tuple[str, ...]
    recording: bool
    failsafe_chord: tuple[str, ...]
    failsafe_hold_seconds: float
    error: str | None


CONTROL_TYPES = ("integer", "boolean", "menu")
VALUE_SOURCES = ("live", "last_applied", "unknown")


@dataclass(frozen=True, slots=True)
class CameraControlInfo:
    """One camera control as reported by the daemon."""

    id: str
    label: str
    type: str
    value: int | bool | str | None
    default: int | bool | str | None
    min: int | None
    max: int | None
    step: int | None
    choices: tuple[str, ...]
    read_only: bool
    inactive: bool
    value_source: str


@dataclass(frozen=True, slots=True)
class AudioInfo:
    """Speaker volume (0-100) and mute state."""

    percent: int
    muted: bool


# --------------------------------------------------------------------------
# JSON parsing
# --------------------------------------------------------------------------


def _decode(payload: object, what: str) -> object:
    if not isinstance(payload, str):
        raise ClientError(f"open-synapse daemon returned malformed {what}.")
    try:
        return json.loads(payload)
    except json.JSONDecodeError as error:
        raise ClientError(f"open-synapse daemon returned malformed {what}.") from error


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ClientError(f"open-synapse daemon returned invalid {what}.")
    return value


def _list(value: object, what: str) -> list[object]:
    if not isinstance(value, list):
        raise ClientError(f"open-synapse daemon returned invalid {what}.")
    return value


def _str(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ClientError(f"open-synapse daemon returned invalid {what}.")
    return value


def _bool(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        raise ClientError(f"open-synapse daemon returned invalid {what}.")
    return value


def _optional_int(value: object, what: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ClientError(f"open-synapse daemon returned invalid {what}.")
    return value


def parse_lighting(payload: str) -> LightingInfo:
    """Parse a ``Lighting.GetLighting`` reply."""

    data = _mapping(_decode(payload, "lighting state"), "lighting state")
    effects: list[EffectInfo] = []
    for item in _list(data.get("effects"), "lighting effects"):
        effect = _mapping(item, "lighting effect")
        colors = _optional_int(effect.get("colors"), "effect colors")
        if colors not in (0, 1, 2):
            raise ClientError("open-synapse daemon returned invalid effect colors.")
        effects.append(
            EffectInfo(
                id=_str(effect.get("id"), "effect id"),
                label=_str(effect.get("label"), "effect label"),
                colors=colors,
                speed=_bool(effect.get("speed"), "effect speed"),
                direction=_bool(effect.get("direction"), "effect direction"),
            )
        )
    matrix_value = data.get("matrix")
    matrix: tuple[int, int] | None = None
    if matrix_value is not None:
        matrix_map = _mapping(matrix_value, "lighting matrix")
        rows = _optional_int(matrix_map.get("rows"), "matrix rows")
        cols = _optional_int(matrix_map.get("cols"), "matrix cols")
        if rows is None or cols is None or rows <= 0 or cols <= 0:
            raise ClientError("open-synapse daemon returned invalid lighting matrix.")
        matrix = (rows, cols)
    effect_value = data.get("effect")
    return LightingInfo(
        device_path=_str(data.get("device_path"), "device path"),
        effects=tuple(effects),
        brightness=_optional_int(data.get("brightness"), "brightness"),
        effect=None if effect_value is None else dict(_mapping(effect_value, "effect")),
        matrix=matrix,
        per_key=_bool(data.get("per_key"), "per-key flag"),
    )


def _parse_macro(value: object) -> Macro:
    macro = _mapping(value, "macro")
    events = tuple(
        dict(_mapping(event, "macro event"))
        for event in _list(macro.get("events"), "macro events")
    )
    return Macro(
        id=_str(macro.get("id"), "macro id"),
        name=_str(macro.get("name"), "macro name"),
        events=events,
    )


def parse_profile_state(payload: str) -> ProfileState:
    """Parse a ``Profiles.GetState`` reply."""

    data = _mapping(_decode(payload, "profile state"), "profile state")
    profiles = tuple(
        ProfileSummary(
            id=_str(_mapping(item, "profile").get("id"), "profile id"),
            name=_str(_mapping(item, "profile").get("name"), "profile name"),
        )
        for item in _list(data.get("profiles"), "profiles")
    )
    layers = tuple(
        Layer(
            id=_str(_mapping(item, "layer").get("id"), "layer id"),
            name=_str(_mapping(item, "layer").get("name"), "layer name"),
            is_base=_bool(_mapping(item, "layer").get("is_base"), "layer base flag"),
        )
        for item in _list(data.get("layers"), "layers")
    )
    bindings = tuple(
        Binding(
            id=_str(_mapping(item, "binding").get("id"), "binding id"),
            layer_id=_str(_mapping(item, "binding").get("layer_id"), "binding layer"),
            trigger=_str(_mapping(item, "binding").get("trigger"), "binding trigger"),
            action=dict(_mapping(_mapping(item, "binding").get("action"), "binding action")),
        )
        for item in _list(data.get("bindings"), "bindings")
    )
    macros = tuple(_parse_macro(item) for item in _list(data.get("macros"), "macros"))
    return ProfileState(
        active_profile_id=_str(data.get("active_profile_id"), "active profile"),
        profiles=profiles,
        layers=layers,
        bindings=bindings,
        macros=macros,
    )


def parse_input_devices(payload: str) -> tuple[InputDevice, ...]:
    """Parse an ``Input.ListInputDevices`` reply."""

    devices: list[InputDevice] = []
    for item in _list(_decode(payload, "input devices"), "input devices"):
        device = _mapping(item, "input device")
        devices.append(
            InputDevice(
                usb_id=_str(device.get("usb_id"), "input usb id").lower(),
                name=_str(device.get("name"), "input name"),
                kind=_str(device.get("kind"), "input kind"),
                device_path=_str(device.get("device_path"), "input device path"),
                triggers=tuple(
                    _str(trigger, "trigger")
                    for trigger in _list(device.get("triggers"), "triggers")
                ),
                grabbed=_bool(device.get("grabbed"), "grab flag"),
            )
        )
    return tuple(devices)


def parse_engine_status(payload: str) -> EngineStatus:
    """Parse an ``Input.GetEngineStatus`` reply."""

    data = _mapping(_decode(payload, "engine status"), "engine status")
    failsafe = _mapping(data.get("failsafe"), "failsafe")
    hold = failsafe.get("hold_seconds")
    if isinstance(hold, bool) or not isinstance(hold, (int, float)):
        raise ClientError("open-synapse daemon returned invalid failsafe hold time.")
    error = data.get("error")
    return EngineStatus(
        enabled=_bool(data.get("enabled"), "engine flag"),
        grabbed=tuple(_str(item, "grabbed id") for item in _list(data.get("grabbed"), "grabbed")),
        recording=_bool(data.get("recording"), "recording flag"),
        failsafe_chord=tuple(
            _str(item, "failsafe key") for item in _list(failsafe.get("chord"), "failsafe chord")
        ),
        failsafe_hold_seconds=float(hold),
        error=None if error is None else _str(error, "engine error"),
    )


def parse_events(payload: str) -> tuple[dict[str, object], ...]:
    """Parse a JSON list of macro events (``StopRecording``/``RecordingProgress``)."""

    return tuple(
        dict(_mapping(event, "macro event"))
        for event in _list(_decode(payload, "macro events"), "macro events")
    )


def _control_value(value: object, control_type: str, what: str) -> int | bool | str | None:
    if value is None:
        return None
    if control_type == "boolean" and isinstance(value, bool):
        return value
    if control_type == "integer" and isinstance(value, int) and not isinstance(value, bool):
        return value
    if control_type == "menu" and isinstance(value, str):
        return value
    raise ClientError(f"open-synapse daemon returned invalid {what}.")


def _parse_camera_control(value: object) -> CameraControlInfo:
    item = _mapping(value, "camera control")
    control_type = _str(item.get("type"), "camera control type")
    if control_type not in CONTROL_TYPES:
        raise ClientError("open-synapse daemon returned invalid camera control type.")
    source = _str(item.get("value_source"), "camera value source")
    if source not in VALUE_SOURCES:
        raise ClientError("open-synapse daemon returned invalid camera value source.")
    choices = tuple(_str(choice, "camera choice") for choice in _list(item.get("choices"), "camera choices"))
    minimum = _optional_int(item.get("min"), "camera minimum")
    maximum = _optional_int(item.get("max"), "camera maximum")
    step = _optional_int(item.get("step"), "camera step")
    if control_type == "integer":
        if minimum is None or maximum is None or minimum > maximum or (step is not None and step < 1):
            raise ClientError("open-synapse daemon returned invalid camera range.")
    elif control_type == "menu" and not choices:
        raise ClientError("open-synapse daemon returned a camera menu without choices.")
    current = _control_value(item.get("value"), control_type, "camera value")
    default = _control_value(item.get("default"), control_type, "camera default")
    if control_type == "menu" and any(
        entry is not None and entry not in choices for entry in (current, default)
    ):
        raise ClientError("open-synapse daemon returned a camera value outside its choices.")
    return CameraControlInfo(
        id=_str(item.get("id"), "camera control id"),
        label=_str(item.get("label"), "camera control label"),
        type=control_type,
        value=current,
        default=default,
        min=minimum,
        max=maximum,
        step=step,
        choices=choices,
        read_only=_bool(item.get("read_only"), "camera read-only flag"),
        inactive=_bool(item.get("inactive"), "camera inactive flag"),
        value_source=source,
    )


def parse_camera_controls(payload: str) -> tuple[CameraControlInfo, ...]:
    """Parse a ``GetCameraControls`` reply."""

    return tuple(_parse_camera_control(item) for item in _list(_decode(payload, "camera controls"), "camera controls"))


def parse_camera_control(payload: str) -> CameraControlInfo:
    """Parse a ``SetCameraControl`` reply."""

    return _parse_camera_control(_decode(payload, "camera control"))


def parse_audio(payload: str) -> AudioInfo:
    """Parse a ``GetAudio``/``SetAudio*`` reply."""

    data = _mapping(_decode(payload, "audio state"), "audio state")
    percent = data.get("percent")
    if isinstance(percent, bool) or not isinstance(percent, int) or percent < 0:
        raise ClientError("open-synapse daemon returned invalid volume.")
    return AudioInfo(percent=percent, muted=_bool(data.get("muted"), "mute flag"))


# --------------------------------------------------------------------------
# Shared listener plumbing
# --------------------------------------------------------------------------


class _Listeners:
    """Callback registry for daemon signals."""

    def __init__(self) -> None:
        self._listeners: dict[str, list[Callable[..., None]]] = {name: [] for name in _EVENTS}

    def subscribe(self, event: str, callback: Callable[..., None]) -> Callable[[], None]:
        """Register ``callback`` for ``event``; returns an unsubscribe function."""

        if event not in self._listeners:
            raise ValueError(f"unknown client event {event!r}")
        self._listeners[event].append(callback)

        def unsubscribe() -> None:
            if callback in self._listeners[event]:
                self._listeners[event].remove(callback)

        return unsubscribe

    def _emit(self, event: str, *args: object) -> None:
        for callback in tuple(self._listeners[event]):
            callback(*args)


def backend_label(backend: str) -> str:
    return _BACKEND_LABELS.get(backend, backend.title())


# --------------------------------------------------------------------------
# D-Bus client
# --------------------------------------------------------------------------


class AppClient(_Listeners):
    """Session-bus client for the open-synapse daemon.

    All coroutines must run on one event loop (the GUI runs them on a
    dedicated worker thread).  Signal callbacks fire on that loop.
    With ``use_bus=False`` only the device provider is used and every other
    backend reports unavailable.
    """

    def __init__(self, devices: DeviceProvider | None = None, *, use_bus: bool = True) -> None:
        super().__init__()
        self._devices = devices
        self._use_bus = use_bus
        self._bus: object | None = None
        self._interfaces: dict[str, object] = {}
        self._connect_error: str | None = None
        self._manager: object | None = None

    # -- connection -------------------------------------------------------

    @property
    def available(self) -> frozenset[str]:
        """Backends exported by the connected daemon."""

        return frozenset(self._interfaces)

    @property
    def connection_error(self) -> str | None:
        """Why the daemon could not be reached, if it could not."""

        return self._connect_error

    @property
    def can_set_dpi(self) -> bool:
        return callable(getattr(self._devices, "set_dpi", None))

    @property
    def can_set_poll_rate(self) -> bool:
        return callable(getattr(self._devices, "set_poll_rate", None))

    async def connect(self) -> None:
        """(Re)connect to the daemon and discover its interfaces."""

        await self.close()
        if not self._use_bus:
            self._connect_error = "Only device controls are available in this window."
            return
        try:
            from dbus_next import BusType
            from dbus_next.aio import MessageBus
            from dbus_next.errors import DBusError, InvalidAddressError
        except ModuleNotFoundError as error:
            self._connect_error = "dbus-next is not installed."
            if error.name == "dbus_next" or (error.name or "").startswith("dbus_next."):
                return
            raise

        try:
            bus = await MessageBus(bus_type=BusType.SESSION).connect()
        except (OSError, InvalidAddressError, DBusError) as error:
            self._connect_error = f"Session bus unavailable: {error}"
            return
        try:
            node = await asyncio.wait_for(
                bus.introspect(APPLICATION_BUS_NAME, APPLICATION_OBJECT_PATH), 5
            )
        except (DBusError, TimeoutError) as error:
            bus.disconnect()
            self._connect_error = (
                "open-synapse background service is unavailable "
                f"({getattr(error, 'text', None) or type(error).__name__}). Start it with "
                "'systemctl --user start open-synapse.service'."
            )
            return

        proxy = bus.get_proxy_object(APPLICATION_BUS_NAME, APPLICATION_OBJECT_PATH, node)
        exported = {interface.name for interface in node.interfaces}
        interfaces: dict[str, object] = {}
        for backend, name in _INTERFACES.items():
            if name in exported:
                interfaces[backend] = proxy.get_interface(name)
        self._bus = bus
        self._interfaces = interfaces
        self._manager = (
            proxy.get_interface(DEVICE_MANAGER_INTERFACE)
            if DEVICE_MANAGER_INTERFACE in exported
            else None
        )
        self._connect_error = None
        if BACKEND_LIGHTING in interfaces:
            interfaces[BACKEND_LIGHTING].on_lighting_changed(
                lambda path: self._emit(EVENT_LIGHTING_CHANGED, path)
            )
        if BACKEND_PROFILES in interfaces:
            interfaces[BACKEND_PROFILES].on_profile_changed(
                lambda: self._emit(EVENT_PROFILE_CHANGED)
            )
        if BACKEND_INPUT in interfaces:
            interfaces[BACKEND_INPUT].on_recording_progress(self._recording_progress)

    async def close(self) -> None:
        bus = self._bus
        self._bus = None
        self._interfaces = {}
        self._manager = None
        if bus is not None:
            bus.disconnect()

    def _recording_progress(self, payload: str) -> None:
        try:
            events = parse_events(payload)
        except ClientError:
            return
        self._emit(EVENT_RECORDING_PROGRESS, events)

    async def _call(self, backend: str, method: str, *args: object) -> object:
        interface = self._interfaces.get(backend)
        if interface is None:
            raise BackendUnavailableError(
                f"The {backend_label(backend)} backend is not available in the running daemon."
            )
        from dbus_next.errors import DBusError

        try:
            return await getattr(interface, f"call_{method}")(*args)
        except DBusError as error:
            raise ClientError(error.text or error.type) from error

    # -- devices (delegated) ---------------------------------------------

    async def list_devices(self) -> tuple[Mapping[str, object], ...]:
        if self._devices is None:
            return ()
        return tuple(await self._devices.list_devices())

    async def refresh_devices(self) -> tuple[Mapping[str, object], ...]:
        """Ask the daemon to rediscover camera/audio first, then return the devices.

        Falls back to the cached list for a daemon without ``RefreshDevices``.
        """

        if self._manager is None or getattr(self._manager, "call_refresh_devices", None) is None:
            return await self.list_devices()
        decoded = _list(_decode(await self._call_manager("refresh_devices"), "device list"), "device list")
        return tuple(dict(_mapping(item, "device")) for item in decoded)

    async def set_dpi(self, path: str, dpi_x: int, dpi_y: int) -> None:
        if not self.can_set_dpi:
            raise BackendUnavailableError("DPI changes are unavailable from the daemon.")
        await self._devices.set_dpi(path, dpi_x, dpi_y)  # type: ignore[union-attr]

    async def set_poll_rate(self, path: str, rate: int) -> None:
        if not self.can_set_poll_rate:
            raise BackendUnavailableError("Polling-rate changes are unavailable from the daemon.")
        await self._devices.set_poll_rate(path, rate)  # type: ignore[union-attr]

    # -- lighting ---------------------------------------------------------

    async def get_lighting(self, path: str) -> LightingInfo:
        return parse_lighting(await self._call(BACKEND_LIGHTING, "get_lighting", path))

    async def set_effect(self, path: str, effect: Mapping[str, object]) -> None:
        await self._call(BACKEND_LIGHTING, "set_effect", path, json.dumps(effect))

    async def set_brightness(self, path: str, percent: int) -> None:
        await self._call(BACKEND_LIGHTING, "set_brightness", path, int(percent))

    async def apply_all(self) -> None:
        await self._call(BACKEND_LIGHTING, "apply_all")

    # -- camera and audio ----------------------------------------------------

    async def _call_manager(self, method: str, *args: object) -> object:
        call = getattr(self._manager, f"call_{method}", None) if self._manager is not None else None
        if call is None:
            raise BackendUnavailableError(
                "Camera and sound controls are not available in the running daemon. "
                "Update and restart open-synapse.service."
            )
        from dbus_next.errors import DBusError

        try:
            return await call(*args)
        except DBusError as error:
            raise ClientError(error.text or error.type) from error

    async def get_camera_controls(self, path: str) -> tuple[CameraControlInfo, ...]:
        return parse_camera_controls(await self._call_manager("get_camera_controls", path))

    async def set_camera_control(self, path: str, control_id: str, value: int | bool | str) -> CameraControlInfo:
        if not isinstance(value, (bool, int, str)):
            raise ClientError("A camera control value must be a boolean, whole number or text.")
        return parse_camera_control(
            await self._call_manager("set_camera_control", path, control_id, json.dumps(value))
        )

    async def get_audio(self, path: str) -> AudioInfo:
        return parse_audio(await self._call_manager("get_audio", path))

    async def set_audio_volume(self, path: str, percent: int) -> AudioInfo:
        return parse_audio(await self._call_manager("set_audio_volume", path, int(percent)))

    async def set_audio_muted(self, path: str, muted: bool) -> AudioInfo:
        return parse_audio(await self._call_manager("set_audio_muted", path, bool(muted)))

    # -- profiles ---------------------------------------------------------

    async def get_state(self) -> ProfileState:
        return parse_profile_state(await self._call(BACKEND_PROFILES, "get_state"))

    async def create_profile(self, name: str, copy_from: str = "") -> str:
        return _str(await self._call(BACKEND_PROFILES, "create_profile", name, copy_from), "profile id")

    async def rename_profile(self, profile_id: str, name: str) -> None:
        await self._call(BACKEND_PROFILES, "rename_profile", profile_id, name)

    async def delete_profile(self, profile_id: str) -> None:
        await self._call(BACKEND_PROFILES, "delete_profile", profile_id)

    async def activate_profile(self, profile_id: str) -> None:
        await self._call(BACKEND_PROFILES, "activate_profile", profile_id)

    async def set_binding(self, layer_id: str, trigger: str, action: Mapping[str, object]) -> None:
        await self._call(BACKEND_PROFILES, "set_binding", layer_id, trigger, json.dumps(action))

    async def clear_binding(self, layer_id: str, trigger: str) -> None:
        await self._call(BACKEND_PROFILES, "clear_binding", layer_id, trigger)

    async def save_macro(self, macro: Mapping[str, object]) -> str:
        return _str(await self._call(BACKEND_PROFILES, "save_macro", json.dumps(macro)), "macro id")

    async def delete_macro(self, macro_id: str) -> None:
        await self._call(BACKEND_PROFILES, "delete_macro", macro_id)

    async def export_profile(self, profile_id: str) -> str:
        return _str(await self._call(BACKEND_PROFILES, "export_profile", profile_id), "profile document")

    async def import_profile(self, document: str) -> str:
        return _str(await self._call(BACKEND_PROFILES, "import_profile", document), "profile id")

    # -- input ------------------------------------------------------------

    async def list_input_devices(self) -> tuple[InputDevice, ...]:
        return parse_input_devices(await self._call(BACKEND_INPUT, "list_input_devices"))

    async def get_engine_status(self) -> EngineStatus:
        return parse_engine_status(await self._call(BACKEND_INPUT, "get_engine_status"))

    async def set_engine_enabled(self, enabled: bool) -> None:
        await self._call(BACKEND_INPUT, "set_engine_enabled", bool(enabled))

    async def capture_next_trigger(self, timeout_ms: int) -> str:
        return _str(await self._call(BACKEND_INPUT, "capture_next_trigger", int(timeout_ms)), "trigger")

    async def start_recording(self) -> None:
        await self._call(BACKEND_INPUT, "start_recording")

    async def stop_recording(self) -> tuple[dict[str, object], ...]:
        return parse_events(await self._call(BACKEND_INPUT, "stop_recording"))

    async def cancel_recording(self) -> None:
        await self._call(BACKEND_INPUT, "cancel_recording")

    async def play_macro(self, macro_id: str) -> None:
        await self._call(BACKEND_INPUT, "play_macro", macro_id)

    async def stop_macros(self) -> None:
        await self._call(BACKEND_INPUT, "stop_macros")


# --------------------------------------------------------------------------
# In-memory fake
# --------------------------------------------------------------------------

KEYBOARD_PATH = "/org/razer/device/PM2318H12345678"
MOUSE_PATH = "/org/razer/device/PM2318H23456789"
DOCK_PATH = "/org/razer/device/PM2318H34567890"
AUDIO_ONLY_SPEAKER_PATH = "/net/it247/OpenSynapse/audio/0123456789abcdef"
CAMERA_PATH = "/net/it247/OpenSynapse/camera/fedcba9876543210"

_FAKE_CAMERA_CONTROLS: tuple[dict[str, object], ...] = (
    {"id": "brightness", "label": "Brightness", "type": "integer", "value": 128, "default": 128, "min": 0, "max": 255, "step": 1, "choices": [], "read_only": False, "inactive": False, "value_source": "live"},
    {"id": "contrast", "label": "Contrast", "type": "integer", "value": 32, "default": 32, "min": 0, "max": 64, "step": 1, "choices": [], "read_only": False, "inactive": False, "value_source": "live"},
    {"id": "auto_focus", "label": "Auto focus", "type": "boolean", "value": True, "default": True, "min": None, "max": None, "step": None, "choices": [], "read_only": False, "inactive": False, "value_source": "live"},
    {"id": "focus_absolute", "label": "Focus", "type": "integer", "value": 0, "default": 0, "min": 0, "max": 255, "step": 5, "choices": [], "read_only": False, "inactive": True, "value_source": "live"},
    {"id": "hdr", "label": "HDR", "type": "boolean", "value": None, "default": None, "min": None, "max": None, "step": None, "choices": [], "read_only": False, "inactive": False, "value_source": "unknown"},
    {"id": "fov", "label": "Field of view", "type": "menu", "value": None, "default": None, "min": None, "max": None, "step": None, "choices": ["65", "78", "90"], "read_only": False, "inactive": False, "value_source": "unknown"},
)

_ALL_EFFECTS: dict[str, tuple[str, int, bool, bool]] = {
    "none": ("Off", 0, False, False),
    "static": ("Static", 1, False, False),
    "spectrum": ("Spectrum Cycling", 0, False, False),
    "wave": ("Wave", 0, False, True),
    "breathing_single": ("Breathing", 1, False, False),
    "breathing_dual": ("Breathing (Dual)", 2, False, False),
    "breathing_random": ("Breathing (Random)", 0, False, False),
    "reactive": ("Reactive", 1, True, False),
    "starlight_single": ("Starlight", 1, True, False),
    "starlight_dual": ("Starlight (Dual)", 2, True, False),
    "starlight_random": ("Starlight (Random)", 0, True, False),
    "ripple": ("Ripple", 1, False, False),
    "ripple_random": ("Ripple (Random)", 0, False, False),
}


def _effects(*ids: str) -> list[dict[str, object]]:
    return [
        {
            "id": effect_id,
            "label": _ALL_EFFECTS[effect_id][0],
            "colors": _ALL_EFFECTS[effect_id][1],
            "speed": _ALL_EFFECTS[effect_id][2],
            "direction": _ALL_EFFECTS[effect_id][3],
        }
        for effect_id in ids
    ]


def _keyboard_triggers() -> list[str]:
    names = [f"KEY_{letter}" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    names += [f"KEY_{digit}" for digit in "1234567890"]
    names += [f"KEY_F{number}" for number in range(1, 25)]
    names += [
        "KEY_ESC", "KEY_GRAVE", "KEY_MINUS", "KEY_EQUAL", "KEY_BACKSPACE", "KEY_TAB",
        "KEY_LEFTBRACE", "KEY_RIGHTBRACE", "KEY_BACKSLASH", "KEY_CAPSLOCK", "KEY_SEMICOLON",
        "KEY_APOSTROPHE", "KEY_ENTER", "KEY_LEFTSHIFT", "KEY_COMMA", "KEY_DOT", "KEY_SLASH",
        "KEY_RIGHTSHIFT", "KEY_LEFTCTRL", "KEY_LEFTMETA", "KEY_LEFTALT", "KEY_SPACE",
        "KEY_RIGHTALT", "KEY_COMPOSE", "KEY_RIGHTCTRL", "KEY_SYSRQ", "KEY_SCROLLLOCK",
        "KEY_PAUSE", "KEY_INSERT", "KEY_HOME", "KEY_PAGEUP", "KEY_DELETE", "KEY_END",
        "KEY_PAGEDOWN", "KEY_UP", "KEY_LEFT", "KEY_DOWN", "KEY_RIGHT", "KEY_NUMLOCK",
        "KEY_KPSLASH", "KEY_KPASTERISK", "KEY_KPMINUS", "KEY_KP7", "KEY_KP8", "KEY_KP9",
        "KEY_KPPLUS", "KEY_KP4", "KEY_KP5", "KEY_KP6", "KEY_KP1", "KEY_KP2", "KEY_KP3",
        "KEY_KPENTER", "KEY_KP0", "KEY_KPDOT", "KEY_MUTE", "KEY_VOLUMEDOWN",
        "KEY_VOLUMEUP", "KEY_PLAYPAUSE", "KEY_NEXTSONG", "KEY_PREVIOUSSONG",
        "KEY_MACRO1", "KEY_MACRO2", "KEY_MACRO3", "KEY_MACRO4", "KEY_MACRO5",
        "KEY_MACRO6", "KEY_MACRO7", "KEY_MACRO8",
    ]
    return names


_IDENTIFIER = re.compile(r"[^a-z0-9]+")


def _slug(text: str, taken: Sequence[str]) -> str:
    base = _IDENTIFIER.sub("-", text.lower()).strip("-") or "item"
    candidate = base
    for number in itertools.count(2):
        if candidate not in taken:
            return candidate
        candidate = f"{base}-{number}"
    raise AssertionError("unreachable")


class FakeClient(_Listeners):
    """In-memory client with realistic data for previews and tests.

    Every mutating call is appended to :attr:`calls` as ``(method, *args)``
    with JSON payloads already decoded, so tests can assert exact payloads.
    """

    RECORDED_EVENTS: tuple[dict[str, object], ...] = (
        {"type": "key_down", "key": "KEY_H"},
        {"type": "delay", "milliseconds": 85},
        {"type": "key_up", "key": "KEY_H"},
        {"type": "delay", "milliseconds": 40},
        {"type": "key_down", "key": "KEY_I"},
        {"type": "delay", "milliseconds": 70},
        {"type": "key_up", "key": "KEY_I"},
    )

    def __init__(
        self,
        *,
        available: frozenset[str] | set[str] = ALL_BACKENDS,
        latency: float = 0.0,
        peripherals: bool = False,
    ) -> None:
        super().__init__()
        self.peripheral_errors: dict[str, str] = {}
        self._audio = {"percent": 55, "muted": False}
        self._camera_controls = copy.deepcopy(list(_FAKE_CAMERA_CONTROLS))
        self._available = frozenset(available)
        self._latency = latency
        self.calls: list[tuple[object, ...]] = []
        self.next_capture = "1532:028d/KEY_CAPSLOCK"
        self.connection_error: str | None = (
            None if self._available == ALL_BACKENDS else "Demo daemon without some backends."
        )
        self._recording_task: asyncio.Task[None] | None = None
        self._recording = False
        self._engine_enabled = True
        self._devices: list[dict[str, object]] = [
            {
                "path": KEYBOARD_PATH,
                "name": "Razer BlackWidow V4 Pro",
                "vid": 0x1532,
                "pid": 0x028D,
                "serial": "PM2318H12345678",
                "firmware": "v1.03",
                "capabilities": [
                    "brightness",
                    "dedicated_macro_keys",
                    "hardware_lighting",
                    "keyboard_toggles",
                    "macro_device_controls",
                    "polling_rate",
                ],
                "poll_rate": 1000,
                "supported_poll_rates": [125, 250, 500, 1000, 2000, 4000, 8000],
            },
            {
                "path": MOUSE_PATH,
                "name": "Razer Naga V2 Pro (Docked)",
                "vid": 0x1532,
                "pid": 0x00A4,
                "serial": "PM2318H23456789",
                "firmware": "v1.02",
                "capabilities": [
                    "battery",
                    "brightness",
                    "charging",
                    "dpi",
                    "hardware_lighting",
                    "idle_sleep",
                    "polling_rate",
                ],
                "battery_percent": 78,
                "is_charging": True,
                "dpi_x": 1800,
                "dpi_y": 1800,
                "max_dpi": 30000,
                "dpi_stages": [[400, 400], [800, 800], [1800, 1800], [3200, 3200], [6400, 6400]],
                "poll_rate": 1000,
                "supported_poll_rates": [125, 500, 1000],
            },
            {
                "path": DOCK_PATH,
                "name": "Razer Mouse Dock Pro",
                "vid": 0x1532,
                "pid": 0x00A4,
                "serial": "PM2318H34567890",
                "firmware": "v1.00",
                "capabilities": ["brightness", "hardware_lighting"],
            },
        ]
        if peripherals:
            self._devices.append(
                {
                    "path": AUDIO_ONLY_SPEAKER_PATH,
                    "name": "Razer Leviathan V2 X",
                    "vid": 0x1532,
                    "pid": 0x054A,
                    "serial": "Not reported",
                    "firmware": "Not reported",
                    "capabilities": ["audio_controls"],
                    "kind": "speaker",
                    "status": "Lighting is unavailable: OpenRazer does not list this speaker yet. Volume and mute work.",
                }
            )
            self._devices.append(
                {
                    "path": CAMERA_PATH,
                    "name": "Razer Kiyo Pro",
                    "vid": 0x1532,
                    "pid": 0x0E05,
                    "serial": "Not reported",
                    "firmware": "Not reported",
                    "capabilities": ["camera_controls"],
                    "kind": "webcam",
                }
            )
        self._lighting: dict[str, dict[str, object]] = {
            KEYBOARD_PATH: {
                "device_path": KEYBOARD_PATH,
                "effects": _effects(*_ALL_EFFECTS),
                "brightness": 80,
                "effect": {
                    "type": "hardware",
                    "effect": "wave",
                    "color": None,
                    "secondary_color": None,
                    "speed": None,
                    "direction": "right",
                },
                "matrix": {"rows": 8, "cols": 23},
                "per_key": True,
            },
            MOUSE_PATH: {
                "device_path": MOUSE_PATH,
                "effects": _effects(
                    "static", "spectrum", "breathing_single",
                    "breathing_dual", "breathing_random", "reactive",
                ),
                "brightness": 65,
                "effect": {
                    "type": "hardware",
                    "effect": "static",
                    "color": {"red": 68, "green": 214, "blue": 44},
                    "secondary_color": None,
                    "speed": None,
                    "direction": None,
                },
                "matrix": {"rows": 1, "cols": 3},
                "per_key": True,
            },
            DOCK_PATH: {
                "device_path": DOCK_PATH,
                "effects": _effects(
                    "none", "static", "spectrum", "breathing_single", "breathing_random"
                ),
                "brightness": 50,
                "effect": {
                    "type": "hardware",
                    "effect": "spectrum",
                    "color": None,
                    "secondary_color": None,
                    "speed": None,
                    "direction": None,
                },
                "matrix": {"rows": 1, "cols": 8},
                "per_key": True,
            },
        }
        self._macros: list[dict[str, object]] = [
            {
                "id": "copy-paste",
                "name": "Copy + Paste",
                "events": [
                    {"type": "key_down", "key": "KEY_LEFTCTRL"},
                    {"type": "key_down", "key": "KEY_C"},
                    {"type": "key_up", "key": "KEY_C"},
                    {"type": "delay", "milliseconds": 50},
                    {"type": "key_down", "key": "KEY_V"},
                    {"type": "key_up", "key": "KEY_V"},
                    {"type": "key_up", "key": "KEY_LEFTCTRL"},
                ],
            },
            {
                "id": "gg",
                "name": "GG WP",
                "events": [
                    {"type": "key_down", "key": "KEY_G"},
                    {"type": "key_up", "key": "KEY_G"},
                    {"type": "delay", "milliseconds": 30},
                    {"type": "key_down", "key": "KEY_G"},
                    {"type": "key_up", "key": "KEY_G"},
                ],
            },
        ]
        self._profiles: dict[str, dict[str, object]] = {
            "default": {
                "name": "Default",
                "layers": [
                    {"id": "base", "name": "Standard", "is_base": True},
                    {"id": "hypershift", "name": "Hypershift", "is_base": False},
                ],
                "bindings": [
                    {
                        "id": "b1",
                        "layer_id": "base",
                        "trigger": "1532:028d/KEY_CAPSLOCK",
                        "action": {"type": "layer", "layer_id": "hypershift", "mode": "hold"},
                    },
                    {
                        "id": "b2",
                        "layer_id": "base",
                        "trigger": "1532:028d/KEY_F13",
                        "action": {"type": "macro", "macro_id": "copy-paste", "mode": "once"},
                    },
                    {
                        "id": "b3",
                        "layer_id": "hypershift",
                        "trigger": "1532:028d/KEY_W",
                        "action": {"type": "key", "keys": ["KEY_UP"]},
                    },
                    {
                        "id": "b4",
                        "layer_id": "base",
                        "trigger": "1532:00a4/KEY_1",
                        "action": {"type": "text", "text": "gg wp"},
                    },
                ],
            },
            "fps": {
                "name": "FPS Games",
                "layers": [
                    {"id": "base", "name": "Standard", "is_base": True},
                    {"id": "hypershift", "name": "Hypershift", "is_base": False},
                ],
                "bindings": [
                    {
                        "id": "b1",
                        "layer_id": "base",
                        "trigger": "1532:028d/KEY_LEFTMETA",
                        "action": {"type": "disable"},
                    }
                ],
            },
        }
        self._active = "default"
        self._binding_ids = itertools.count(100)
        self._input_devices: list[dict[str, object]] = [
            {
                "usb_id": "1532:028d",
                "name": "Razer BlackWidow V4 Pro",
                "kind": "keyboard",
                "device_path": KEYBOARD_PATH,
                "triggers": _keyboard_triggers(),
                "grabbed": True,
            },
            {
                "usb_id": "1532:00a4",
                "name": "Razer Mouse Dock Pro",
                "kind": "dock",
                "device_path": MOUSE_PATH,
                "triggers": [
                    "BTN_LEFT", "BTN_RIGHT", "BTN_MIDDLE", "BTN_SIDE", "BTN_EXTRA",
                    "KEY_1", "KEY_2", "KEY_3", "KEY_4", "KEY_5", "KEY_6",
                    "KEY_7", "KEY_8", "KEY_9", "KEY_0", "KEY_MINUS", "KEY_EQUAL",
                ],
                "grabbed": True,
            },
        ]

    # -- plumbing ---------------------------------------------------------

    @property
    def available(self) -> frozenset[str]:
        return self._available

    can_set_dpi = True
    can_set_poll_rate = True

    async def _tick(self) -> None:
        await asyncio.sleep(self._latency)

    def _require(self, backend: str) -> None:
        if backend not in self._available:
            raise BackendUnavailableError(
                f"The {backend_label(backend)} backend is not available in the running daemon."
            )

    def _profile(self) -> dict[str, object]:
        return self._profiles[self._active]

    async def connect(self) -> None:
        await self._tick()

    async def close(self) -> None:
        if self._recording_task is not None:
            self._recording_task.cancel()

    # -- devices ----------------------------------------------------------

    async def list_devices(self) -> tuple[Mapping[str, object], ...]:
        await self._tick()
        return tuple(copy.deepcopy(device) for device in self._devices)

    def _device(self, path: str) -> dict[str, object]:
        for device in self._devices:
            if device["path"] == path:
                return device
        raise ClientError(f"Unknown device {path}.")

    async def refresh_devices(self) -> tuple[Mapping[str, object], ...]:
        return await self.list_devices()

    async def set_dpi(self, path: str, dpi_x: int, dpi_y: int) -> None:
        await self._tick()
        self.calls.append(("set_dpi", path, dpi_x, dpi_y))
        device = self._device(path)
        device["dpi_x"], device["dpi_y"] = dpi_x, dpi_y

    async def set_poll_rate(self, path: str, rate: int) -> None:
        await self._tick()
        self.calls.append(("set_poll_rate", path, rate))
        self._device(path)["poll_rate"] = rate

    # -- lighting ---------------------------------------------------------

    async def get_lighting(self, path: str) -> LightingInfo:
        await self._tick()
        self._require(BACKEND_LIGHTING)
        if path not in self._lighting:
            raise ClientError(f"Device {path} has no lighting.")
        return parse_lighting(json.dumps(self._lighting[path]))

    async def set_effect(self, path: str, effect: Mapping[str, object]) -> None:
        await self._tick()
        self._require(BACKEND_LIGHTING)
        payload = json.loads(json.dumps(effect))
        self.calls.append(("set_effect", path, payload))
        self._lighting[path]["effect"] = payload
        self._emit(EVENT_LIGHTING_CHANGED, path)

    async def set_brightness(self, path: str, percent: int) -> None:
        await self._tick()
        self._require(BACKEND_LIGHTING)
        self.calls.append(("set_brightness", path, int(percent)))
        self._lighting[path]["brightness"] = int(percent)
        self._emit(EVENT_LIGHTING_CHANGED, path)

    async def apply_all(self) -> None:
        await self._tick()
        self._require(BACKEND_LIGHTING)
        self.calls.append(("apply_all",))

    # -- camera and audio ----------------------------------------------------

    def _peripheral(self, method: str, path: str, capability: str) -> None:
        if method in self.peripheral_errors:
            raise ClientError(self.peripheral_errors[method])
        device = self._device(path)
        if capability not in device["capabilities"]:  # type: ignore[operator]
            raise ClientError(f"Device {path} has no {capability.replace('_', ' ')}.")

    async def get_camera_controls(self, path: str) -> tuple[CameraControlInfo, ...]:
        await self._tick()
        self._peripheral("get_camera_controls", path, "camera_controls")
        return parse_camera_controls(json.dumps(self._camera_controls))

    async def set_camera_control(self, path: str, control_id: str, value: int | bool | str) -> CameraControlInfo:
        await self._tick()
        self.calls.append(("set_camera_control", path, control_id, value))
        self._peripheral("set_camera_control", path, "camera_controls")
        control = next((item for item in self._camera_controls if item["id"] == control_id), None)
        if control is None:
            raise ClientError(f"The camera has no control {control_id!r}.")
        if control["read_only"] or control["inactive"]:
            raise ClientError(f"{control['label']} cannot be changed right now.")
        control["value"] = value
        if control_id == "auto_focus":
            for other in self._camera_controls:
                if other["id"] == "focus_absolute":
                    other["inactive"] = bool(value)
        if control["value_source"] == "unknown":
            control["value_source"] = "last_applied"
        return parse_camera_control(json.dumps(control))

    async def get_audio(self, path: str) -> AudioInfo:
        await self._tick()
        self._peripheral("get_audio", path, "audio_controls")
        return parse_audio(json.dumps(self._audio))

    async def set_audio_volume(self, path: str, percent: int) -> AudioInfo:
        await self._tick()
        self.calls.append(("set_audio_volume", path, int(percent)))
        self._peripheral("set_audio_volume", path, "audio_controls")
        self._audio["percent"] = int(percent)
        return parse_audio(json.dumps(self._audio))

    async def set_audio_muted(self, path: str, muted: bool) -> AudioInfo:
        await self._tick()
        self.calls.append(("set_audio_muted", path, bool(muted)))
        self._peripheral("set_audio_muted", path, "audio_controls")
        self._audio["muted"] = bool(muted)
        return parse_audio(json.dumps(self._audio))

    # -- profiles ---------------------------------------------------------

    def _state_json(self) -> str:
        profile = self._profile()
        return json.dumps(
            {
                "active_profile_id": self._active,
                "profiles": [
                    {"id": profile_id, "name": data["name"]}
                    for profile_id, data in self._profiles.items()
                ],
                "layers": profile["layers"],
                "bindings": profile["bindings"],
                "macros": self._macros,
            }
        )

    def _changed(self) -> None:
        self._emit(EVENT_PROFILE_CHANGED)

    async def get_state(self) -> ProfileState:
        await self._tick()
        self._require(BACKEND_PROFILES)
        return parse_profile_state(self._state_json())

    async def create_profile(self, name: str, copy_from: str = "") -> str:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("create_profile", name, copy_from))
        profile_id = _slug(name, tuple(self._profiles))
        if copy_from:
            if copy_from not in self._profiles:
                raise ClientError(f"Profile '{copy_from}' does not exist.")
            data = copy.deepcopy(self._profiles[copy_from])
            data["name"] = name
        else:
            data = {
                "name": name,
                "layers": [
                    {"id": "base", "name": "Standard", "is_base": True},
                    {"id": "hypershift", "name": "Hypershift", "is_base": False},
                ],
                "bindings": [],
            }
        self._profiles[profile_id] = data
        self._changed()
        return profile_id

    async def rename_profile(self, profile_id: str, name: str) -> None:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("rename_profile", profile_id, name))
        if profile_id not in self._profiles:
            raise ClientError(f"Profile '{profile_id}' does not exist.")
        self._profiles[profile_id]["name"] = name
        self._changed()

    async def delete_profile(self, profile_id: str) -> None:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("delete_profile", profile_id))
        if len(self._profiles) <= 1:
            raise ClientError("The last profile cannot be deleted.")
        if profile_id not in self._profiles:
            raise ClientError(f"Profile '{profile_id}' does not exist.")
        del self._profiles[profile_id]
        if self._active == profile_id:
            self._active = next(iter(self._profiles))
        self._changed()

    async def activate_profile(self, profile_id: str) -> None:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("activate_profile", profile_id))
        if profile_id not in self._profiles:
            raise ClientError(f"Profile '{profile_id}' does not exist.")
        self._active = profile_id
        self._changed()

    async def set_binding(self, layer_id: str, trigger: str, action: Mapping[str, object]) -> None:
        await self._tick()
        self._require(BACKEND_PROFILES)
        payload = json.loads(json.dumps(action))
        self.calls.append(("set_binding", layer_id, trigger, payload))
        bindings: list[dict[str, object]] = self._profile()["bindings"]  # type: ignore[assignment]
        for binding in bindings:
            if binding["layer_id"] == layer_id and binding["trigger"] == trigger:
                binding["action"] = payload
                break
        else:
            bindings.append(
                {
                    "id": f"b{next(self._binding_ids)}",
                    "layer_id": layer_id,
                    "trigger": trigger,
                    "action": payload,
                }
            )
        self._changed()

    async def clear_binding(self, layer_id: str, trigger: str) -> None:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("clear_binding", layer_id, trigger))
        profile = self._profile()
        profile["bindings"] = [
            binding
            for binding in profile["bindings"]  # type: ignore[union-attr]
            if not (binding["layer_id"] == layer_id and binding["trigger"] == trigger)
        ]
        self._changed()

    async def save_macro(self, macro: Mapping[str, object]) -> str:
        await self._tick()
        self._require(BACKEND_PROFILES)
        payload = json.loads(json.dumps(macro))
        self.calls.append(("save_macro", copy.deepcopy(payload)))
        macro_id = payload.get("id") or _slug(
            str(payload.get("name", "macro")), tuple(str(item["id"]) for item in self._macros)
        )
        payload["id"] = macro_id
        for index, existing in enumerate(self._macros):
            if existing["id"] == macro_id:
                self._macros[index] = payload
                break
        else:
            self._macros.append(payload)
        self._changed()
        return str(macro_id)

    async def delete_macro(self, macro_id: str) -> None:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("delete_macro", macro_id))
        for profile in self._profiles.values():
            for binding in profile["bindings"]:  # type: ignore[union-attr]
                action = binding["action"]
                if action.get("type") == "macro" and action.get("macro_id") == macro_id:
                    raise ClientError(
                        f"Macro '{macro_id}' is assigned to {binding['trigger']} in profile "
                        f"'{profile['name']}'. Remove that assignment first."
                    )
        self._macros = [macro for macro in self._macros if macro["id"] != macro_id]
        self._changed()

    async def export_profile(self, profile_id: str) -> str:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("export_profile", profile_id))
        profile = self._profiles[profile_id]
        return json.dumps(
            {
                "format": "open-synapse-profile",
                "version": 1,
                "profile": {"id": profile_id, **profile},
                "macros": self._macros,
            },
            indent=2,
        )

    async def import_profile(self, document: str) -> str:
        await self._tick()
        self._require(BACKEND_PROFILES)
        self.calls.append(("import_profile", document))
        data = _mapping(_decode(document, "profile document"), "profile document")
        profile = dict(_mapping(data.get("profile"), "profile"))
        name = _str(profile.get("name"), "profile name")
        names = {str(item["name"]) for item in self._profiles.values()}
        candidate = name
        for number in itertools.count(2):
            if candidate not in names:
                break
            candidate = f"{name} ({number})"
        profile_id = _slug(candidate, tuple(self._profiles))
        self._profiles[profile_id] = {
            "name": candidate,
            "layers": profile.get("layers", []),
            "bindings": profile.get("bindings", []),
        }
        self._changed()
        return profile_id

    # -- input ------------------------------------------------------------

    async def list_input_devices(self) -> tuple[InputDevice, ...]:
        await self._tick()
        self._require(BACKEND_INPUT)
        return parse_input_devices(json.dumps(self._input_devices))

    async def get_engine_status(self) -> EngineStatus:
        await self._tick()
        self._require(BACKEND_INPUT)
        return parse_engine_status(
            json.dumps(
                {
                    "enabled": self._engine_enabled,
                    "grabbed": ["1532:028d", "1532:00a4"] if self._engine_enabled else [],
                    "recording": self._recording,
                    "failsafe": {
                        "chord": ["KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_LEFTSHIFT", "KEY_ESC"],
                        "hold_seconds": 3,
                    },
                    "error": None,
                }
            )
        )

    async def set_engine_enabled(self, enabled: bool) -> None:
        await self._tick()
        self._require(BACKEND_INPUT)
        self.calls.append(("set_engine_enabled", bool(enabled)))
        self._engine_enabled = bool(enabled)

    async def capture_next_trigger(self, timeout_ms: int) -> str:
        self._require(BACKEND_INPUT)
        self.calls.append(("capture_next_trigger", int(timeout_ms)))
        await asyncio.sleep(min(0.2, timeout_ms / 1000))
        return self.next_capture

    async def start_recording(self) -> None:
        await self._tick()
        self._require(BACKEND_INPUT)
        if self._recording:
            raise ClientError("A recording is already in progress.")
        self.calls.append(("start_recording",))
        self._recording = True
        self._recording_task = asyncio.get_running_loop().create_task(self._simulate_recording())

    async def _simulate_recording(self) -> None:
        for count in range(1, len(self.RECORDED_EVENTS) + 1):
            await asyncio.sleep(0.05)
            self._emit(EVENT_RECORDING_PROGRESS, tuple(self.RECORDED_EVENTS[:count]))

    async def stop_recording(self) -> tuple[dict[str, object], ...]:
        await self._tick()
        self._require(BACKEND_INPUT)
        if not self._recording:
            raise ClientError("No recording is in progress.")
        self.calls.append(("stop_recording",))
        self._recording = False
        if self._recording_task is not None:
            self._recording_task.cancel()
            self._recording_task = None
        return tuple(dict(event) for event in self.RECORDED_EVENTS)

    async def cancel_recording(self) -> None:
        await self._tick()
        self._require(BACKEND_INPUT)
        self.calls.append(("cancel_recording",))
        self._recording = False
        if self._recording_task is not None:
            self._recording_task.cancel()
            self._recording_task = None

    async def play_macro(self, macro_id: str) -> None:
        await self._tick()
        self._require(BACKEND_INPUT)
        self.calls.append(("play_macro", macro_id))

    async def stop_macros(self) -> None:
        await self._tick()
        self._require(BACKEND_INPUT)
        self.calls.append(("stop_macros",))


__all__ = [
    "ALL_BACKENDS",
    "AppClient",
    "AudioInfo",
    "BACKEND_INPUT",
    "BACKEND_LIGHTING",
    "BACKEND_PROFILES",
    "BackendUnavailableError",
    "Binding",
    "CameraControlInfo",
    "ClientError",
    "DeviceProvider",
    "AUDIO_ONLY_SPEAKER_PATH",
    "CAMERA_PATH",
    "DOCK_PATH",
    "EVENT_LIGHTING_CHANGED",
    "EVENT_PROFILE_CHANGED",
    "EVENT_RECORDING_PROGRESS",
    "EffectInfo",
    "EngineStatus",
    "FakeClient",
    "INPUT_INTERFACE",
    "InputDevice",
    "KEYBOARD_PATH",
    "LIGHTING_INTERFACE",
    "Layer",
    "LightingInfo",
    "Macro",
    "MOUSE_PATH",
    "PROFILES_INTERFACE",
    "ProfileState",
    "ProfileSummary",
    "backend_label",
    "parse_audio",
    "parse_camera_control",
    "parse_camera_controls",
    "parse_engine_status",
    "parse_events",
    "parse_input_devices",
    "parse_lighting",
    "parse_profile_state",
]
