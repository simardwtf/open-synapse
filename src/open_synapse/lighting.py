"""Validated lighting control through the upstream OpenRazer session-bus daemon.

Capabilities are derived strictly from the methods each OpenRazer device object
advertises. Effect documents are validated exactly (nothing is clamped), applied
through an injected transport, persisted through a :class:`LightingStore`, and
re-applied when devices appear or the active profile changes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .openrazer import (
    LIGHTING_BRIGHTNESS_INTERFACE,
    LIGHTING_CHROMA_INTERFACE,
    LIGHTING_CUSTOM_INTERFACE,
    LIGHTING_ZONE_INTERFACES,
    MISC_INTERFACE,
    DiscoveredDevice,
    zone_static_method,
)
from .schema import LED_MATRIX_MAX_COLUMNS, LED_MATRIX_MAX_ROWS, MAX_LED_CELLS

LOG = logging.getLogger(__name__)

EFFECT_TYPE_HARDWARE = "hardware"
EFFECT_TYPE_PER_KEY = "per_key"
RIPPLE_REFRESH_RATE = 0.05
"""Seconds between daemon-rendered ripple frames (OpenRazer's customary value)."""

_HARDWARE_KEYS = frozenset(
    {"type", "effect", "color", "secondary_color", "speed", "direction"}
)
_PER_KEY_KEYS = frozenset({"type", "background", "cells"})
_CELL_KEYS = frozenset({"row", "col", "color"})
_COLOR_KEYS = ("red", "green", "blue")
_WAVE_DIRECTIONS = {"right": 1, "left": 2}
"""OpenRazer ``setWave``: 1 is left-to-right, 2 is right-to-left."""
_MAX_MATRIX_SIDE = 256


class LightingError(ValueError):
    """Raised for an invalid lighting request or unavailable device feature."""


class LightingTransportError(LightingError):
    """Raised when the OpenRazer daemon rejects or fails a lighting call."""


@dataclass(frozen=True, slots=True)
class EffectSpec:
    """Static description of one contract effect identifier."""

    id: str
    label: str
    colors: int
    speed: tuple[int, int] | None
    direction: bool
    suffix: str
    """Method suffix after ``set``/``set<Zone>``; empty for daemon-rendered effects."""


EFFECTS: tuple[EffectSpec, ...] = (
    EffectSpec("static", "Static", 1, None, False, "Static"),
    EffectSpec("spectrum", "Spectrum Cycling", 0, None, False, "Spectrum"),
    EffectSpec("wave", "Wave", 0, None, True, "Wave"),
    EffectSpec("breathing_single", "Breathing", 1, None, False, "BreathSingle"),
    EffectSpec("breathing_dual", "Breathing (Dual)", 2, None, False, "BreathDual"),
    EffectSpec("breathing_random", "Breathing (Random)", 0, None, False, "BreathRandom"),
    EffectSpec("reactive", "Reactive", 1, (1, 4), False, "Reactive"),
    EffectSpec("starlight_single", "Starlight", 1, (1, 3), False, "StarlightSingle"),
    EffectSpec("starlight_dual", "Starlight (Dual)", 2, (1, 3), False, "StarlightDual"),
    EffectSpec("starlight_random", "Starlight (Random)", 0, (1, 3), False, "StarlightRandom"),
    EffectSpec("ripple", "Ripple", 1, None, False, ""),
    EffectSpec("ripple_random", "Ripple (Random)", 0, None, False, ""),
    EffectSpec("none", "Off", 0, None, False, "None"),
)
EFFECTS_BY_ID: Mapping[str, EffectSpec] = {spec.id: spec for spec in EFFECTS}
_RIPPLE_METHODS = {"ripple": "setRipple", "ripple_random": "setRippleRandomColour"}

_DAEMON_EFFECT_NAMES = {
    "none": "none",
    "static": "static",
    "spectrum": "spectrum",
    "wave": "wave",
    "breathSingle": "breathing_single",
    "breathDual": "breathing_dual",
    "breathRandom": "breathing_random",
    "reactive": "reactive",
    "starlightSingle": "starlight_single",
    "starlightDual": "starlight_dual",
    "starlightRandom": "starlight_random",
    "ripple": "ripple",
    "rippleRandomColour": "ripple_random",
}


class LightingStore(Protocol):
    """Persistence for the active profile's per-device lighting."""

    async def load_lighting(
        self, model: str, pid: int
    ) -> tuple[Mapping[str, object] | None, int | None]: ...  # (effect json, brightness)

    async def save_lighting(
        self,
        model: str,
        pid: int,
        effect: Mapping[str, object] | None,
        brightness: int | None,
    ) -> None: ...

    def subscribe_profile_changes(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]: ...  # returns unsubscribe


@runtime_checkable
class LightingTransport(Protocol):
    """OpenRazer D-Bus operations needed for lighting."""

    async def get_interface_methods(
        self, object_path: str
    ) -> Mapping[str, Collection[str]]:
        """Return introspected method names keyed by interface name."""

    async def call_misc(self, object_path: str, method: str) -> object:
        """Call a read-only no-argument method on ``razer.device.misc``."""

    async def call_lighting(
        self, object_path: str, interface_name: str, method: str, *arguments: object
    ) -> object:
        """Call one method on an OpenRazer lighting interface."""

    async def get_effect_sync(self) -> bool:
        """Return whether the OpenRazer daemon mirrors effects across devices."""

    async def set_effect_sync(self, enabled: bool) -> None:
        """Enable or disable the OpenRazer daemon's cross-device effect mirroring."""


@dataclass(frozen=True, slots=True)
class LightingTarget:
    """One OpenRazer lighting zone: the chroma matrix or a named LED zone."""

    interface: str
    zone: str
    """Method infix: empty for ``razer.device.lighting.chroma``, e.g. ``Logo``."""
    methods: frozenset[str]

    def effect_method(self, spec: EffectSpec) -> str | None:
        if not spec.suffix:
            return None
        name = f"set{self.zone}{spec.suffix}"
        return name if name in self.methods else None

    @property
    def getter_prefix(self) -> str:
        return f"get{self.zone}"


@dataclass(frozen=True, slots=True)
class LightingCapabilities:
    """Lighting features advertised by one OpenRazer device object."""

    effects: tuple[str, ...] = ()
    matrix: tuple[int, int] | None = None
    per_key: bool = False
    brightness: bool = False
    primary: LightingTarget | None = None
    zones: tuple[LightingTarget, ...] = ()
    ripple_methods: frozenset[str] = frozenset()
    brightness_methods: frozenset[str] = frozenset()

    def effect_entries(self) -> list[dict[str, object]]:
        return [
            {
                "id": spec.id,
                "label": spec.label,
                "colors": spec.colors,
                "speed": spec.speed is not None,
                "direction": spec.direction,
            }
            for spec in (EFFECTS_BY_ID[effect] for effect in self.effects)
        ]


def derive_capabilities(
    methods: Mapping[str, Collection[str]], matrix: tuple[int, int] | None
) -> LightingCapabilities:
    """Derive lighting capabilities strictly from advertised D-Bus methods.

    Only effect-capable targets are considered. The primary is the first target
    offering static, else the first with any effect. An effect-less chroma is
    primary only when no zone offers effects (per-key matrix devices). Other
    targets follow the primary where they expose the same effect.
    """

    chroma_target: LightingTarget | None = None
    chroma = frozenset(methods.get(LIGHTING_CHROMA_INTERFACE, ()))
    if chroma:
        chroma_target = LightingTarget(LIGHTING_CHROMA_INTERFACE, "", chroma)
    candidates: list[LightingTarget] = []
    if chroma_target is not None:
        candidates.append(chroma_target)
    for interface_name, zone in LIGHTING_ZONE_INTERFACES:
        zone_methods = frozenset(methods.get(interface_name, ()))
        if zone_static_method(zone) in zone_methods:
            candidates.append(LightingTarget(interface_name, zone, zone_methods))
    targets = [
        target for target in candidates if any(target.effect_method(spec) for spec in EFFECTS)
    ]
    if targets:
        primary = next(
            (t for t in targets if any(t.effect_method(s) and s.id == "static" for s in EFFECTS)),
            targets[0],
        )
        targets.remove(primary)
        targets.insert(0, primary)
    elif chroma_target is not None:
        targets = [chroma_target]  # per-key matrix device without daemon effects
    primary = targets[0] if targets else None
    ripple_methods = frozenset(methods.get(LIGHTING_CUSTOM_INTERFACE, ()))
    effects: list[str] = []
    if primary is not None:
        for spec in EFFECTS:
            if spec.id in _RIPPLE_METHODS:
                supported = (
                    primary.interface == LIGHTING_CHROMA_INTERFACE
                    and matrix is not None
                    and _RIPPLE_METHODS[spec.id] in ripple_methods
                )
            else:
                supported = primary.effect_method(spec) is not None
            if supported:
                effects.append(spec.id)

    per_key = (
        matrix is not None
        and primary is not None
        and primary.interface == LIGHTING_CHROMA_INTERFACE
        and {"setKeyRow", "setCustom"} <= primary.methods
    )
    brightness_methods = frozenset(methods.get(LIGHTING_BRIGHTNESS_INTERFACE, ()))
    brightness = "setBrightness" in brightness_methods or any(
        f"set{target.zone}Brightness" in target.methods
        for target in targets
        if target.zone
    )
    return LightingCapabilities(
        effects=tuple(effects),
        matrix=matrix,
        per_key=per_key,
        brightness=brightness,
        primary=primary,
        zones=tuple(targets[1:]),
        ripple_methods=ripple_methods,
        brightness_methods=brightness_methods,
    )


def validate_effect(
    effect: object, capabilities: LightingCapabilities | None = None
) -> dict[str, object]:
    """Return a canonical copy of ``effect`` or raise :class:`LightingError`.

    With ``capabilities`` the effect must also be supported by the device and
    per-key cells must lie inside its matrix.
    """

    document = _require_mapping(effect, "effect")
    if "type" not in document:
        raise LightingError("effect is missing required key: type")
    effect_type = document["type"]
    if effect_type == EFFECT_TYPE_HARDWARE:
        return _validate_hardware(document, capabilities)
    if effect_type == EFFECT_TYPE_PER_KEY:
        return _validate_per_key(document, capabilities)
    raise LightingError(f"effect.type must be 'hardware' or 'per_key', got {effect_type!r}")


def validate_brightness(value: object) -> int:
    """Return an integer brightness percentage or raise :class:`LightingError`."""

    return _require_int(value, "brightness", 0, 100)


def build_frame(
    rows: int,
    cols: int,
    cells: Sequence[Mapping[str, object]],
    background: Mapping[str, object] | None,
) -> bytes:
    """Build an OpenRazer ``setKeyRow`` payload for a whole matrix.

    Every row is encoded as ``row, start_col=0, end_col=cols-1`` followed by
    ``cols`` RGB triplets; rows are concatenated in order. ``background`` (or
    black when null) fills every LED not named by a cell. Inputs must already be
    validated by :func:`validate_effect`.
    """

    fill = bytes(_rgb(background)) if background is not None else bytes(3)
    matrix = [bytearray(fill * cols) for _ in range(rows)]
    for cell in cells:
        row = cell["row"]
        col = cell["col"]
        assert isinstance(row, int) and isinstance(col, int)
        offset = col * 3
        matrix[row][offset : offset + 3] = bytes(_rgb(cell["color"]))  # type: ignore[arg-type]
    payload = bytearray()
    for index, row_bytes in enumerate(matrix):
        payload += bytes((index, 0, cols - 1))
        payload += row_bytes
    return bytes(payload)


def effect_call(
    effect: Mapping[str, object], target: LightingTarget
) -> tuple[str, str, tuple[object, ...]] | None:
    """Return ``(interface, method, arguments)`` for a validated hardware effect.

    Returns ``None`` when ``target`` does not advertise the effect. Ripple
    effects are daemon-rendered on ``razer.device.lighting.custom`` and are
    therefore only produced for the chroma target.
    """

    spec = EFFECTS_BY_ID[str(effect["effect"])]
    color = effect["color"]
    secondary = effect["secondary_color"]
    speed = effect["speed"]
    arguments: list[object] = []
    if spec.colors >= 1:
        arguments.extend(_rgb(color))  # type: ignore[arg-type]
    if spec.colors == 2:
        arguments.extend(_rgb(secondary))  # type: ignore[arg-type]
    if spec.speed is not None:
        arguments.append(speed)
    if spec.direction:
        arguments.append(_WAVE_DIRECTIONS[str(effect["direction"])])

    if spec.id in _RIPPLE_METHODS:
        if target.interface != LIGHTING_CHROMA_INTERFACE:
            return None
        arguments.append(RIPPLE_REFRESH_RATE)
        return LIGHTING_CUSTOM_INTERFACE, _RIPPLE_METHODS[spec.id], tuple(arguments)

    method = target.effect_method(spec)
    if method is None:
        return None
    return target.interface, method, tuple(arguments)


def decode_daemon_effect(
    name: object, colors: object, speed: object, wave_direction: object
) -> dict[str, object] | None:
    """Map OpenRazer read-back values to a contract hardware effect, if exact."""

    if not isinstance(name, str) or name not in _DAEMON_EFFECT_NAMES:
        return None
    spec = EFFECTS_BY_ID[_DAEMON_EFFECT_NAMES[name]]
    color_bytes = bytes(colors) if isinstance(colors, (bytes, bytearray, list, tuple)) else b""
    effect: dict[str, object] = {
        "type": EFFECT_TYPE_HARDWARE,
        "effect": spec.id,
        "color": None,
        "secondary_color": None,
        "speed": None,
        "direction": None,
    }
    try:
        if spec.colors >= 1:
            effect["color"] = _color_from_bytes(color_bytes, 0)
        if spec.colors == 2:
            effect["secondary_color"] = _color_from_bytes(color_bytes, 3)
        if spec.speed is not None:
            effect["speed"] = speed
        if spec.direction:
            effect["direction"] = next(
                (key for key, value in _WAVE_DIRECTIONS.items() if value == wave_direction),
                None,
            )
        return validate_effect(effect)
    except ValueError:
        return None


OPENSYNAPSE_PATH_PREFIX = "/net/it247/OpenSynapse/"
"""Device paths under this prefix belong to non-OpenRazer backends."""


class LightingBackend(Protocol):
    """One lighting provider; the controller routes each device to its owner."""

    def owns(self, device: DiscoveredDevice) -> bool: ...

    def forget(self, object_path: str) -> None:
        """Drop any per-device state; the device changed or disappeared."""

    async def capabilities(self, device: DiscoveredDevice) -> LightingCapabilities: ...

    async def prepare_write(self) -> None:
        """Called by the controller, holding its write lock, before every write."""

    async def apply_effect(
        self,
        device: DiscoveredDevice,
        capabilities: LightingCapabilities,
        effect: dict[str, object],
    ) -> None: ...

    async def apply_brightness(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities, brightness: int
    ) -> None: ...

    async def read_effect(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities
    ) -> dict[str, object] | None: ...

    async def read_brightness(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities
    ) -> int | None: ...


class OpenRazerLightingBackend:
    """Lighting through the upstream OpenRazer session-bus daemon.

    OpenRazer's runtime "sync effects" option mirrors every effect and
    brightness write onto all other devices (re-scaling brightness wrongly
    while doing so), which makes per-device lighting impossible. With
    ``manage_effect_sync`` (the default) :meth:`prepare_write` switches it off;
    the daemon does not persist the option and re-enables it for newly
    attached devices, hence the per-write check.
    """

    def __init__(
        self, transport: LightingTransport, *, manage_effect_sync: bool = True
    ) -> None:
        self._transport = transport
        self._manage_effect_sync = manage_effect_sync
        self._applied_per_key: dict[str, tuple[dict[str, object], object]] = {}

    def owns(self, device: DiscoveredDevice) -> bool:
        return not device.object_path.startswith(OPENSYNAPSE_PATH_PREFIX)

    def forget(self, object_path: str) -> None:
        self._applied_per_key.pop(object_path, None)

    async def capabilities(self, device: DiscoveredDevice) -> LightingCapabilities:
        object_path = device.object_path
        methods = await self._call(
            object_path, "introspection", self._transport.get_interface_methods(object_path)
        )
        matrix = device.matrix_dimensions
        if matrix is None and "getMatrixDimensions" in methods.get(MISC_INTERFACE, ()):
            matrix = _matrix(
                await self._call(
                    object_path,
                    "getMatrixDimensions",
                    self._transport.call_misc(object_path, "getMatrixDimensions"),
                )
            )
        return derive_capabilities(methods, matrix)

    async def prepare_write(self) -> None:
        if not self._manage_effect_sync:
            return
        try:
            if await self._transport.get_effect_sync():
                await self._transport.set_effect_sync(False)
                LOG.info("disabled OpenRazer effect sync so devices keep their own lighting")
        except asyncio.CancelledError:
            raise
        except Exception as error:  # the write still proceeds; mirroring is recoverable
            LOG.warning("could not disable OpenRazer effect sync: %s", error)

    async def apply_effect(
        self,
        device: DiscoveredDevice,
        capabilities: LightingCapabilities,
        effect: dict[str, object],
    ) -> None:
        object_path = device.object_path
        primary = capabilities.primary
        if primary is None:
            raise LightingError(f"{object_path} has no lighting control")
        if effect["type"] == EFFECT_TYPE_PER_KEY:
            assert capabilities.matrix is not None
            rows, cols = capabilities.matrix
            frame = build_frame(
                rows,
                cols,
                effect["cells"],  # type: ignore[arg-type]
                effect["background"],  # type: ignore[arg-type]
            )
            await self._invoke(object_path, primary.interface, "setKeyRow", frame)
            await self._invoke(object_path, primary.interface, "setCustom")
            marker = await self._optional_get(object_path, primary, "Effect")
            self._applied_per_key[object_path] = (effect, marker)
            return

        self._applied_per_key.pop(object_path, None)
        call = effect_call(effect, primary)
        if call is None:
            raise LightingError(f"{object_path} does not support effect {effect['effect']!r}")
        await self._invoke(object_path, call[0], call[1], *call[2])
        for zone in capabilities.zones:
            zone_call = effect_call(effect, zone)
            if zone_call is None:
                continue
            try:
                await self._invoke(object_path, zone_call[0], zone_call[1], *zone_call[2])
            except LightingTransportError as error:
                LOG.warning("could not sync %s zone: %s", zone.zone, error)

    async def apply_brightness(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities, brightness: int
    ) -> None:
        object_path = device.object_path
        applied = False
        if "setBrightness" in capabilities.brightness_methods:
            await self._invoke(
                object_path, LIGHTING_BRIGHTNESS_INTERFACE, "setBrightness", float(brightness)
            )
            applied = True
        for target in (capabilities.primary, *capabilities.zones):
            if target is None or not target.zone:
                continue
            method = f"set{target.zone}Brightness"
            if method not in target.methods:
                continue
            if applied:
                try:
                    await self._invoke(object_path, target.interface, method, float(brightness))
                except LightingTransportError as error:
                    LOG.warning("could not sync %s brightness: %s", target.zone, error)
            else:
                await self._invoke(object_path, target.interface, method, float(brightness))
                applied = True

    async def read_brightness(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities
    ) -> int | None:
        object_path = device.object_path
        value: object = None
        if "getBrightness" in capabilities.brightness_methods:
            value = await self._optional_call(
                object_path, LIGHTING_BRIGHTNESS_INTERFACE, "getBrightness"
            )
        else:
            for target in (capabilities.primary, *capabilities.zones):
                if target is not None and target.zone:
                    value = await self._optional_get(object_path, target, "Brightness")
                    if value is not None:
                        break
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        rounded = round(value)
        return rounded if 0 <= rounded <= 100 else None

    async def read_effect(
        self, device: DiscoveredDevice, capabilities: LightingCapabilities
    ) -> dict[str, object] | None:
        object_path = device.object_path
        primary = capabilities.primary
        if primary is None:
            return None
        name = await self._optional_get(object_path, primary, "Effect")
        applied = self._applied_per_key.get(object_path)
        if applied is not None:
            if name == applied[1]:
                return applied[0]
            self._applied_per_key.pop(object_path, None)
        if name is None:
            return None
        colors = await self._optional_get(object_path, primary, "EffectColors")
        speed = await self._optional_get(object_path, primary, "EffectSpeed")
        direction = await self._optional_get(object_path, primary, "WaveDir")
        return decode_daemon_effect(name, colors, speed, direction)

    async def _optional_get(
        self, object_path: str, target: LightingTarget, suffix: str
    ) -> object:
        method = f"{target.getter_prefix}{suffix}"
        if method not in target.methods:
            return None
        return await self._optional_call(object_path, target.interface, method)

    async def _optional_call(self, object_path: str, interface_name: str, method: str) -> object:
        try:
            return await self._invoke(object_path, interface_name, method)
        except LightingTransportError as error:
            LOG.debug("lighting read %s failed on %s: %s", method, object_path, error)
            return None

    async def _invoke(
        self, object_path: str, interface_name: str, method: str, *arguments: object
    ) -> object:
        return await self._call(
            object_path,
            method,
            self._transport.call_lighting(object_path, interface_name, method, *arguments),
        )

    @staticmethod
    async def _call[T](object_path: str, what: str, awaitable: Awaitable[T]) -> T:
        try:
            return await awaitable
        except asyncio.CancelledError:
            raise
        except LightingError:
            raise
        except Exception as error:  # transport boundary: surface a readable message
            raise LightingTransportError(
                f"OpenRazer {what} failed on {object_path}: {_error_summary(error)}"
            ) from error


class LightingController:
    """Apply, read back, persist, and restore lighting for lighting devices.

    Call :meth:`start` once inside the event loop, then :meth:`sync_devices`
    after every device poll: devices that appear (including the first sync after
    daemon start) or whose snapshot changed get their stored lighting re-applied
    in the background.

    Each device is written only by the first :class:`LightingBackend` that owns
    it. The controller holds the write lock and calls the owning backend's
    ``prepare_write`` inside it before every write.
    """

    def __init__(
        self,
        backends: Sequence[LightingBackend],
        store: LightingStore,
        *,
        debounce: float = 0.3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if debounce < 0:
            raise ValueError("debounce must not be negative")
        self._backends = tuple(backends)
        self._store = store
        self._debounce = debounce
        self._sleep = sleep
        self._devices: dict[str, DiscoveredDevice] = {}
        self._capabilities: dict[str, LightingCapabilities] = {}
        self._write_lock = asyncio.Lock()
        self._listeners: list[Callable[[str], None]] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._profile_generation = 0

    async def start(self) -> None:
        """Subscribe to profile changes; idempotent."""

        if self._unsubscribe is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._unsubscribe = self._store.subscribe_profile_changes(self._profile_changed)

    async def close(self) -> None:
        """Unsubscribe and cancel background re-application."""

        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def add_change_listener(self, callback: Callable[[str], None]) -> None:
        """Call ``callback(device_path)`` after lighting changed on a device."""

        self._listeners.append(callback)

    def sync_devices(self, devices: Sequence[DiscoveredDevice]) -> None:
        """Track the current devices and re-apply lighting to new or changed ones."""

        current = {device.object_path: device for device in devices}
        changed = [
            device
            for path, device in sorted(current.items())
            if self._devices.get(path) != device
        ]
        for path in self._devices.keys() - current.keys():
            self._forget(path)
        for device in changed:
            self._forget(device.object_path)
        self._devices = current
        for device in changed:
            self._spawn(self._reapply_logged(device))

    async def wait_idle(self) -> None:
        """Wait until all background re-application currently scheduled finished."""

        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def capabilities(self, object_path: str) -> LightingCapabilities:
        """Return (cached) capabilities of a connected device."""

        device = self._device(object_path)
        cached = self._capabilities.get(object_path)
        if cached is not None:
            return cached
        capabilities = await self._backend(device).capabilities(device)
        if object_path in self._devices:
            self._capabilities[object_path] = capabilities
        return capabilities

    async def get_lighting(self, object_path: str) -> dict[str, object]:
        """Return the ``GetLighting`` payload for one connected device."""

        device = self._device(object_path)
        backend = self._backend(device)
        capabilities = await self.capabilities(object_path)
        stored_effect, stored_brightness = await self._load(device)
        brightness = await backend.read_brightness(device, capabilities)
        if brightness is None:
            brightness = stored_brightness
        effect = await backend.read_effect(device, capabilities)
        if effect is None and stored_effect is not None:
            try:
                effect = validate_effect(stored_effect, capabilities)
            except LightingError:
                effect = None
        return {
            "device_path": object_path,
            "effects": capabilities.effect_entries(),
            "brightness": brightness,
            "effect": effect,
            "matrix": (
                {"rows": capabilities.matrix[0], "cols": capabilities.matrix[1]}
                if capabilities.matrix is not None
                else None
            ),
            "per_key": capabilities.per_key,
        }

    async def set_effect(self, object_path: str, effect: object) -> None:
        """Validate, apply, and persist one effect for a connected device."""

        device = self._device(object_path)
        backend = self._backend(device)
        model, pid = _identity(device)
        capabilities = await self.capabilities(object_path)
        normalized = validate_effect(effect, capabilities)
        async with self._write_lock:
            await backend.prepare_write()
            await backend.apply_effect(device, capabilities, normalized)
            _, brightness = await self._load(device)
            await self._store.save_lighting(model, pid, normalized, brightness)
        self._notify(object_path)

    async def set_brightness(self, object_path: str, percent: object) -> None:
        """Validate, apply, and persist a brightness percentage."""

        device = self._device(object_path)
        backend = self._backend(device)
        model, pid = _identity(device)
        brightness = validate_brightness(percent)
        capabilities = await self.capabilities(object_path)
        if not capabilities.brightness:
            raise LightingError(f"{object_path} does not support brightness")
        async with self._write_lock:
            await backend.prepare_write()
            await backend.apply_brightness(device, capabilities, brightness)
            effect, _ = await self._load(device)
            await self._store.save_lighting(model, pid, effect, brightness)
        self._notify(object_path)

    async def apply_all(self) -> None:
        """Re-apply stored lighting to every connected device.

        Every device is attempted; afterwards a :class:`LightingError` naming the
        failed devices is raised if any failed.
        """

        devices = tuple(self._devices.values())
        results = await asyncio.gather(
            *(self._reapply(device) for device in devices), return_exceptions=True
        )
        failures: list[str] = []
        for device, result in zip(devices, results, strict=True):
            if isinstance(result, Exception):
                LOG.warning("could not apply lighting to %s: %s", device.object_path, result)
                failures.append(f"{device.object_path}: {result}")
            elif isinstance(result, BaseException):
                raise result
        if failures:
            raise LightingError("could not apply lighting to " + "; ".join(failures))

    # Internal helpers -----------------------------------------------------

    def _device(self, object_path: str) -> DiscoveredDevice:
        device = self._devices.get(object_path)
        if device is None:
            raise LightingError(f"device {object_path!r} is not connected")
        return device

    def _backend(self, device: DiscoveredDevice) -> LightingBackend:
        for backend in self._backends:
            if backend.owns(device):
                return backend
        raise LightingError(f"no lighting backend handles {device.object_path!r}")

    def _forget(self, object_path: str) -> None:
        self._capabilities.pop(object_path, None)
        for backend in self._backends:
            backend.forget(object_path)

    def _spawn(self, coroutine: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _notify(self, object_path: str) -> None:
        for listener in tuple(self._listeners):
            listener(object_path)

    def _profile_changed(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._schedule_profile_reapply)

    def _schedule_profile_reapply(self) -> None:
        self._profile_generation += 1
        self._spawn(self._debounced_reapply(self._profile_generation))

    async def _debounced_reapply(self, generation: int) -> None:
        await self._sleep(self._debounce)
        if generation != self._profile_generation:
            return
        for device in tuple(self._devices.values()):
            self._spawn(self._reapply_logged(device))

    async def _reapply_logged(self, device: DiscoveredDevice) -> None:
        try:
            await self._reapply(device)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # one failing device must never stop the daemon
            LOG.warning("could not restore lighting on %s: %s", device.object_path, error)

    async def _reapply(self, device: DiscoveredDevice) -> None:
        object_path = device.object_path
        if device.name is None or device.usb_pid is None:
            return
        model, pid = device.name, device.usb_pid
        backend = self._backend(device)
        async with self._write_lock:
            effect, brightness = await self._store.load_lighting(model, pid)
            if effect is None and brightness is None:
                return
            await backend.prepare_write()
            capabilities = await self.capabilities(object_path)
            effect_error: LightingError | None = None
            if effect is not None:
                try:
                    await backend.apply_effect(
                        device, capabilities, validate_effect(effect, capabilities)
                    )
                except LightingError as error:
                    effect_error = error
            if brightness is not None and capabilities.brightness:
                await backend.apply_brightness(
                    device, capabilities, validate_brightness(brightness)
                )
        self._notify(object_path)
        if effect_error is not None:
            raise effect_error

    async def _load(
        self, device: DiscoveredDevice
    ) -> tuple[Mapping[str, object] | None, int | None]:
        if device.name is None or device.usb_pid is None:
            return None, None
        return await self._store.load_lighting(device.name, device.usb_pid)


def _identity(device: DiscoveredDevice) -> tuple[str, int]:
    if not device.name or device.usb_pid is None:
        raise LightingError(
            f"{device.object_path} has no model name or USB product ID; lighting cannot be saved"
        )
    return device.name, device.usb_pid


def _error_summary(error: BaseException) -> str:
    """Reduce an error (OpenRazer replies carry a Python traceback) to its last line."""

    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    return lines[-1] if lines else type(error).__name__


def _validate_hardware(
    document: Mapping[str, object], capabilities: LightingCapabilities | None
) -> dict[str, object]:
    _require_exact_keys(document, "effect", _HARDWARE_KEYS)
    effect_id = document["effect"]
    if not isinstance(effect_id, str) or effect_id not in EFFECTS_BY_ID:
        raise LightingError(
            f"effect.effect must be one of {', '.join(sorted(EFFECTS_BY_ID))}; got {effect_id!r}"
        )
    spec = EFFECTS_BY_ID[effect_id]
    color = _optional_color(document["color"], "effect.color", required=spec.colors >= 1)
    secondary = _optional_color(
        document["secondary_color"], "effect.secondary_color", required=spec.colors == 2
    )
    speed: int | None = None
    if spec.speed is None:
        if document["speed"] is not None:
            raise LightingError(f"effect.speed must be null for {effect_id}")
    else:
        speed = _require_int(document["speed"], "effect.speed", *spec.speed)
    direction = document["direction"]
    if spec.direction:
        if direction not in _WAVE_DIRECTIONS:
            raise LightingError(
                f"effect.direction must be 'left' or 'right' for {effect_id}; got {direction!r}"
            )
    elif direction is not None:
        raise LightingError(f"effect.direction must be null for {effect_id}")
    if capabilities is not None and effect_id not in capabilities.effects:
        raise LightingError(f"device does not support effect {effect_id!r}")
    return {
        "type": EFFECT_TYPE_HARDWARE,
        "effect": effect_id,
        "color": color,
        "secondary_color": secondary,
        "speed": speed,
        "direction": direction,
    }


def _validate_per_key(
    document: Mapping[str, object], capabilities: LightingCapabilities | None
) -> dict[str, object]:
    _require_exact_keys(document, "effect", _PER_KEY_KEYS)
    background = _optional_color(document["background"], "effect.background", required=None)
    raw_cells = document["cells"]
    if not isinstance(raw_cells, Sequence) or isinstance(raw_cells, (str, bytes, bytearray)):
        raise LightingError("effect.cells must be a list")
    if capabilities is not None and not capabilities.per_key:
        raise LightingError("device does not support per-key lighting")
    matrix = capabilities.matrix if capabilities is not None else None
    if len(raw_cells) > MAX_LED_CELLS:
        raise LightingError(f"effect.cells must have at most {MAX_LED_CELLS} entries")
    seen: set[tuple[int, int]] = set()
    cells: list[dict[str, object]] = []
    for index, raw in enumerate(raw_cells):
        path = f"effect.cells[{index}]"
        cell = _require_mapping(raw, path)
        _require_exact_keys(cell, path, _CELL_KEYS)
        row = _require_int(cell["row"], f"{path}.row", 0, LED_MATRIX_MAX_ROWS - 1)
        col = _require_int(cell["col"], f"{path}.col", 0, LED_MATRIX_MAX_COLUMNS - 1)
        if matrix is not None and (row >= matrix[0] or col >= matrix[1]):
            raise LightingError(
                f"{path} ({row}, {col}) is outside the {matrix[0]}x{matrix[1]} matrix"
            )
        if (row, col) in seen:
            raise LightingError(f"{path} duplicates LED ({row}, {col})")
        seen.add((row, col))
        cells.append(
            {"row": row, "col": col, "color": _color(cell["color"], f"{path}.color")}
        )
    return {"type": EFFECT_TYPE_PER_KEY, "background": background, "cells": cells}


def _optional_color(value: object, path: str, *, required: bool | None) -> dict[str, int] | None:
    """Validate a color; ``required`` True/False demands/forbids it, None allows null."""

    if value is None:
        if required:
            raise LightingError(f"{path} is required for this effect")
        return None
    if required is False:
        raise LightingError(f"{path} must be null for this effect")
    return _color(value, path)


def _color(value: object, path: str) -> dict[str, int]:
    document = _require_mapping(value, path)
    _require_exact_keys(document, path, frozenset(_COLOR_KEYS))
    return {key: _require_int(document[key], f"{path}.{key}", 0, 255) for key in _COLOR_KEYS}


def _rgb(color: Mapping[str, object]) -> tuple[int, int, int]:
    return (
        int(color["red"]),  # type: ignore[call-overload]
        int(color["green"]),  # type: ignore[call-overload]
        int(color["blue"]),  # type: ignore[call-overload]
    )


def _color_from_bytes(data: bytes, offset: int) -> dict[str, int]:
    if len(data) < offset + 3:
        raise LightingError("effect colors read-back is too short")
    return {"red": data[offset], "green": data[offset + 1], "blue": data[offset + 2]}


def _matrix(value: object) -> tuple[int, int] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return None
    if len(value) != 2:
        return None
    rows, cols = value
    if (
        isinstance(rows, bool)
        or isinstance(cols, bool)
        or not isinstance(rows, int)
        or not isinstance(cols, int)
        or not 0 < rows <= _MAX_MATRIX_SIDE
        or not 0 < cols <= _MAX_MATRIX_SIDE
    ):
        return None
    return rows, cols


def _require_mapping(value: object, path: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise LightingError(f"{path} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise LightingError(f"{path} has a non-text key")
    return value


def _require_exact_keys(
    document: Mapping[str, object], path: str, expected: frozenset[str]
) -> None:
    keys = frozenset(document)
    missing = expected - keys
    unknown = keys - expected
    if missing:
        raise LightingError(f"{path} is missing required key(s): {', '.join(sorted(missing))}")
    if unknown:
        raise LightingError(f"{path} has unknown key(s): {', '.join(sorted(unknown))}")


def _require_int(value: object, path: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LightingError(f"{path} must be an integer")
    if not minimum <= value <= maximum:
        raise LightingError(f"{path} must be from {minimum} through {maximum}; got {value}")
    return value


__all__ = [
    "EFFECTS",
    "EffectSpec",
    "LightingBackend",
    "LightingCapabilities",
    "LightingController",
    "LightingError",
    "LightingStore",
    "LightingTarget",
    "LightingTransport",
    "LightingTransportError",
    "OpenRazerLightingBackend",
    "build_frame",
    "decode_daemon_effect",
    "derive_capabilities",
    "effect_call",
    "validate_brightness",
    "validate_effect",
]
