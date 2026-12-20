"""Shared fakes for the camera/audio daemon, client and GUI tests.

``InProcessManager`` stands in for the dbus-next proxy of the real
``DeviceManager`` service interface: it calls the exported method bodies (so the
daemon's argument validation and error mapping run) after enforcing the D-Bus
wire types the real marshaller would enforce.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence

from dbus_next.service import ServiceInterface

from open_synapse.camera import CameraControl, CameraError, CameraValidationError
from open_synapse.client import AppClient
from open_synapse.ipc import DeviceManagerState, create_device_manager_interface
from open_synapse.peripherals import PeripheralHub

KEYBOARD = "/org/razer/device/PM2318H12345678"
LEVIATHAN_RAZER = "/org/razer/device/PM9999LEVIATHAN1"
LEVIATHAN_RAZER_2 = "/org/razer/device/PM9999LEVIATHAN2"
CAMERA_BACKEND_PATH = "/dev/v4l/by-id/usb-Razer_Inc_Razer_Kiyo_Pro_ABC123-video-index0"
AUDIO_BACKEND_PATH = "pulse:sink:alsa_output.usb-Razer_Razer_Leviathan_V2_X-01.analog-stereo"


def razer_snapshot(path: str, name: str, vid: int, pid: int, *capabilities: str) -> dict[str, object]:
    return {
        "path": path,
        "name": name,
        "vid": vid,
        "pid": pid,
        "serial": f"SERIAL-{path[-6:]}",
        "firmware": "v1.0",
        "capabilities": list(capabilities),
    }


def keyboard() -> dict[str, object]:
    return razer_snapshot(KEYBOARD, "Razer BlackWidow V4 Pro", 0x1532, 0x028D, "hardware_lighting", "brightness")


def leviathan(path: str = LEVIATHAN_RAZER) -> dict[str, object]:
    return razer_snapshot(path, "Razer Leviathan V2 X", 0x1532, 0x054A, "hardware_lighting", "brightness")


class FakeRazer:
    def __init__(self, *snapshots: dict[str, object]) -> None:
        self.snapshots = list(snapshots)

    async def list_devices(self) -> list[dict[str, object]]:
        return [dict(snapshot) for snapshot in self.snapshots]


def camera_control(
    control_id: str = "brightness",
    control_type: str = "integer",
    value: int | bool | str | None = 128,
    **overrides: object,
) -> CameraControl:
    fields: dict[str, object] = {
        "id": control_id,
        "label": control_id.replace("_", " ").title(),
        "type": control_type,
        "value": value,
        "default": value,
        "min": 0 if control_type == "integer" else None,
        "max": 255 if control_type == "integer" else None,
        "step": 1 if control_type == "integer" else None,
        "choices": ("65", "78", "90") if control_type == "menu" else (),
        "read_only": False,
        "inactive": False,
        "value_source": "live",
    }
    fields.update(overrides)
    return CameraControl(**fields)  # type: ignore[arg-type]


class FakeCamera:
    """CameraController stand-in; records every call and can fail on demand."""

    def __init__(self, *, discover: Sequence[Mapping[str, object]] | None = None) -> None:
        self.snapshots = (
            [
                {
                    "id": "camera:video0",
                    "kind": "camera",
                    "name": "Razer Kiyo Pro",
                    "vendor_id": "1532",
                    "product_id": "0e05",
                    "path": CAMERA_BACKEND_PATH,
                    "available": True,
                    "detail": None,
                }
            ]
            if discover is None
            else list(discover)
        )
        self.controls = {
            "brightness": camera_control("brightness", value=128),
            "auto_focus": camera_control("auto_focus", "boolean", True),
            "hdr": camera_control("hdr", "boolean", None, value_source="unknown"),
            "fov": camera_control("fov", "menu", None, value_source="unknown"),
            "focus_absolute": camera_control("focus_absolute", value=0, inactive=True),
        }
        self.discover_calls = 0
        self.discover_error: Exception | None = None
        self.error: Exception | None = None
        self.reads: list[str] = []
        self.writes: list[tuple[str, str, object]] = []

    async def discover(self) -> list[Mapping[str, object]]:
        self.discover_calls += 1
        if self.discover_error is not None:
            raise self.discover_error
        return list(self.snapshots)

    async def get_controls(self, path: str) -> tuple[CameraControl, ...]:
        self.reads.append(path)
        if self.error is not None:
            raise self.error
        return tuple(self.controls.values())

    async def set_control(self, path: str, control_id: str, value: int | bool | str) -> CameraControl:
        self.writes.append((path, control_id, value))
        if self.error is not None:
            raise self.error
        control = self.controls.get(control_id)
        if control is None:
            raise CameraValidationError("unknown_control", f"The camera has no control {control_id!r}.")
        if control.inactive:
            raise CameraValidationError("inactive", f"{control.label} is inactive in the current camera mode.")
        source = "last_applied" if control.value_source == "unknown" else control.value_source
        updated = CameraControl(
            id=control.id, label=control.label, type=control.type, value=value, default=control.default,
            min=control.min, max=control.max, step=control.step, choices=control.choices,
            read_only=control.read_only, inactive=control.inactive, value_source=source,
        )
        self.controls[control_id] = updated
        return updated


def busy_error() -> CameraError:
    return CameraError("busy", "The camera is in use by another application. Close it and try again.")


_WIRE = {
    "s": lambda value: isinstance(value, str),
    "u": lambda value: isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**32,
    "b": lambda value: isinstance(value, bool),
}


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


class InProcessManager:
    """Proxy-shaped adapter exposing ``call_<snake_case>`` for each exported method."""

    def __init__(self, interface: object) -> None:
        self._interface = interface
        self._methods = {method.name: method for method in ServiceInterface._get_methods(interface)}

    def __getattr__(self, attribute: str):  # noqa: ANN204
        if not attribute.startswith("call_"):
            raise AttributeError(attribute)
        for name, method in self._methods.items():
            if f"call_{_snake(name)}" == attribute:
                return self._caller(method)
        raise AttributeError(attribute)

    def _caller(self, method):  # noqa: ANN001, ANN202
        async def call(*args: object) -> object:
            signature = list(method.in_signature)
            assert len(args) == len(signature), f"{method.name}: wrong argument count"
            for argument, wire in zip(args, signature, strict=True):
                assert _WIRE[wire](argument), f"{method.name}: {argument!r} is not D-Bus type {wire!r}"
            return await method.fn(self._interface, *args)

        return call


class World:
    """Hub, strict snapshot state, real service interface and an AppClient over them."""

    def __init__(
        self,
        razer: FakeRazer,
        camera: FakeCamera | None,
        audio: object | None,
        *,
        discovery_interval: float = 0.0,
        openrgb: object | None = None,
        openrgb_installed: Callable[[], bool] | None = None,
    ) -> None:
        self.razer, self.camera, self.audio = razer, camera, audio
        options: dict[str, object] = {}
        if openrgb is not None:
            options["openrgb"] = openrgb
        if openrgb_installed is not None:
            options["openrgb_installed"] = openrgb_installed
        self.hub = PeripheralHub(razer, camera, audio, discovery_interval=discovery_interval, **options)  # type: ignore[arg-type]
        self.state = DeviceManagerState(self.hub)
        self.interface = create_device_manager_interface(self.state, None, self.hub)
        self.manager = InProcessManager(self.interface)
        self.client = _BridgedClient(self)

    async def devices(self) -> list[dict[str, object]]:
        """The device list exactly as a client sees it over the bus (strict validation + JSON)."""

        return json.loads(await self.state.refresh())

    def by_kind(self, devices: Sequence[Mapping[str, object]], kind: str) -> list[Mapping[str, object]]:
        return [device for device in devices if device.get("kind") == kind]


class _ValidatedProvider:
    def __init__(self, world: World) -> None:
        self._world = world

    async def list_devices(self) -> list[dict[str, object]]:
        return await self._world.devices()


class _BridgedClient(AppClient):
    """The real AppClient with its DeviceManager proxy replaced by the in-process interface."""

    def __init__(self, world: World) -> None:
        super().__init__(_ValidatedProvider(world), use_bus=False)
        self._world = world

    async def connect(self) -> None:
        self._manager = self._world.manager
        self._connect_error = None
