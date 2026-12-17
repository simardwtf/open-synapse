"""``net.it247.OpenSynapse.Input`` D-Bus interface over :class:`InputEngine`."""

# No ``from __future__ import annotations``: dbus-next reads the literal
# signature strings ("s", "u", "b") from the method annotations.

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from .input_engine import InputArgumentError, InputEngineError
from .ipc import DEVICE_MANAGER_OBJECT_PATH, DBusDependencyError

if TYPE_CHECKING:
    from .input_engine import InputEngine

INPUT_INTERFACE = "net.it247.OpenSynapse.Input"
INPUT_OBJECT_PATH = DEVICE_MANAGER_OBJECT_PATH
ERROR_INVALID = f"{INPUT_INTERFACE}.Error.InvalidArgument"
ERROR_FAILED = f"{INPUT_INTERFACE}.Error.Failed"


def encode_payload(payload: object) -> str:
    """Encode an input payload as canonical JSON."""

    return json.dumps(payload, separators=(",", ":"), sort_keys=True, allow_nan=False)


def create_input_interface(engine: "InputEngine") -> object:
    """Create the lazily imported ``dbus-next`` interface for ``engine``."""

    ServiceInterface, method, signal, DBusError = _load_dbus_next()

    def dbus_error(error: InputEngineError) -> Exception:
        if isinstance(error, InputArgumentError):
            return DBusError(ERROR_INVALID, str(error))
        return DBusError(ERROR_FAILED, str(error))

    class InputInterface(ServiceInterface):  # type: ignore[misc, valid-type]
        def __init__(self) -> None:
            super().__init__(INPUT_INTERFACE)
            engine.add_recording_listener(self._recording_progress)

        def _recording_progress(self, events: list[dict[str, object]]) -> None:
            self.RecordingProgress(encode_payload(events))

        @method()
        def ListInputDevices(self) -> "s":
            return encode_payload(engine.list_devices())

        @method()
        def GetEngineStatus(self) -> "s":
            return encode_payload(engine.status())

        @method()
        def SetEngineEnabled(self, enabled: "b") -> "":
            engine.set_enabled(bool(enabled))

        @method()
        async def CaptureNextTrigger(self, timeout_ms: "u") -> "s":
            try:
                return await engine.capture_next_trigger(int(timeout_ms))
            except InputEngineError as error:
                raise dbus_error(error) from error

        @method()
        def StartRecording(self) -> "":
            try:
                engine.start_recording()
            except InputEngineError as error:
                raise dbus_error(error) from error

        @method()
        def StopRecording(self) -> "s":
            try:
                return encode_payload(engine.stop_recording())
            except InputEngineError as error:
                raise dbus_error(error) from error

        @method()
        def CancelRecording(self) -> "":
            engine.cancel_recording()

        @method()
        async def PlayMacro(self, macro_id: "s") -> "":
            try:
                await engine.play_macro(macro_id)
            except InputEngineError as error:
                raise dbus_error(error) from error

        @method()
        def StopMacros(self) -> "":
            engine.stop_macros()

        @signal()
        def RecordingProgress(self, events_json: "s") -> "s":
            return events_json

    return InputInterface()


async def export_input(bus: object, engine: "InputEngine") -> object:
    """Export the input interface at the application object path.

    The well-known bus name is requested by the device-manager export, not here.
    """

    interface = create_input_interface(engine)
    bus.export(INPUT_OBJECT_PATH, interface)  # type: ignore[attr-defined]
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
    "INPUT_INTERFACE",
    "INPUT_OBJECT_PATH",
    "create_input_interface",
    "encode_payload",
    "export_input",
]
