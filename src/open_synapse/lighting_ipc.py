"""``net.it247.OpenSynapse.Lighting`` D-Bus interface over :class:`LightingController`."""

# No ``from __future__ import annotations``: dbus-next reads the literal
# signature strings ("s", "u") from the method annotations.

import json
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from .ipc import DEVICE_MANAGER_OBJECT_PATH, DBusDependencyError
from .lighting import LightingError, LightingTransportError

if TYPE_CHECKING:
    from .lighting import LightingController

LIGHTING_INTERFACE = "net.it247.OpenSynapse.Lighting"
LIGHTING_OBJECT_PATH = DEVICE_MANAGER_OBJECT_PATH
ERROR_INVALID = f"{LIGHTING_INTERFACE}.Error.InvalidArgument"
ERROR_FAILED = f"{LIGHTING_INTERFACE}.Error.Failed"


def encode_payload(payload: object) -> str:
    """Encode a lighting payload as canonical JSON."""

    return json.dumps(payload, separators=(",", ":"), sort_keys=True, allow_nan=False)


def decode_effect_json(text: str) -> object:
    """Decode an effect JSON string or raise :class:`LightingError`."""

    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise LightingError(f"effect_json is not valid JSON: {error.msg}") from error


def create_lighting_interface(controller: LightingController) -> object:
    """Create the lazily imported ``dbus-next`` interface for ``controller``."""

    ServiceInterface, method, signal, DBusError = _load_dbus_next()

    async def guarded[T](operation: Callable[[], Awaitable[T]]) -> T:
        try:
            return await operation()
        except LightingTransportError as error:
            raise DBusError(ERROR_FAILED, str(error)) from error
        except ValueError as error:  # LightingError and the store's SchemaValidationError
            raise DBusError(ERROR_INVALID, str(error)) from error

    class LightingInterface(ServiceInterface):  # type: ignore[misc, valid-type]
        def __init__(self) -> None:
            super().__init__(LIGHTING_INTERFACE)
            controller.add_change_listener(self.LightingChanged)

        @method()
        async def GetLighting(self, device_path: "s") -> "s":
            return encode_payload(await guarded(lambda: controller.get_lighting(device_path)))

        @method()
        async def SetEffect(self, device_path: "s", effect_json: "s") -> "":
            async def apply() -> None:
                await controller.set_effect(device_path, decode_effect_json(effect_json))

            await guarded(apply)

        @method()
        async def SetBrightness(self, device_path: "s", percent: "u") -> "":
            await guarded(lambda: controller.set_brightness(device_path, percent))

        @method()
        async def ApplyAll(self) -> "":
            await guarded(controller.apply_all)

        @signal()
        def LightingChanged(self, device_path: "s") -> "s":
            return device_path

    return LightingInterface()


async def export_lighting(bus: object, controller: LightingController) -> object:
    """Export the lighting interface at the application object path.

    The well-known bus name is requested by the device-manager export, not here.
    """

    interface = create_lighting_interface(controller)
    bus.export(LIGHTING_OBJECT_PATH, interface)  # type: ignore[attr-defined]
    return interface


def _load_dbus_next() -> tuple[type, Callable[..., object], Callable[..., object], type]:
    try:
        from dbus_next.errors import DBusError
        from dbus_next.service import ServiceInterface, method, signal
    except ModuleNotFoundError as error:
        if error.name == "dbus_next":
            raise DBusDependencyError(
                "dbus-next is required to create the D-Bus service interface"
            ) from error
        raise
    return ServiceInterface, method, signal, DBusError


__all__ = [
    "ERROR_FAILED",
    "ERROR_INVALID",
    "LIGHTING_INTERFACE",
    "LIGHTING_OBJECT_PATH",
    "create_lighting_interface",
    "decode_effect_json",
    "encode_payload",
    "export_lighting",
]
