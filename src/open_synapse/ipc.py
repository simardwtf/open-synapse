"""Application-owned D-Bus device snapshot boundary.

The state engine in this module intentionally uses only the standard library.
The ``dbus-next`` dependency is imported only when callers create or export the
service interface, so discovery and snapshot validation remain usable before
optional runtime dependencies are installed.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
import json
import math
import re
from typing import Protocol, runtime_checkable


APPLICATION_BUS_NAME = "net.it247.OpenSynapse"
DEVICE_MANAGER_OBJECT_PATH = "/net/it247/OpenSynapse"
DEVICE_MANAGER_INTERFACE = "net.it247.OpenSynapse.DeviceManager"
ERROR_INVALID = f"{DEVICE_MANAGER_INTERFACE}.Error.InvalidArgument"
ERROR_FAILED = f"{DEVICE_MANAGER_INTERFACE}.Error.Failed"
CAPABILITY_CAMERA_CONTROLS = "camera_controls"
CAPABILITY_AUDIO_CONTROLS = "audio_controls"
PERIPHERAL_PATH_PREFIX = "/net/it247/"
DEVICE_KINDS = frozenset({"speaker", "webcam"})
MAX_CONTROL_VALUE_CHARS = 256
MAX_CONTROL_TEXT_CHARS = 64
_CONTROL_ID = re.compile(r"^[A-Za-z0-9_.+-]{1,64}$")

_IDENTITY_FIELDS = frozenset({"path", "name", "vid", "pid", "serial", "firmware"})
_REQUIRED_FIELDS = _IDENTITY_FIELDS | frozenset({"capabilities"})
_OPTIONAL_BATTERY_FIELDS = frozenset({"battery_percent", "is_charging"})
_OPTIONAL_PERFORMANCE_FIELDS = frozenset(
    {
        "dpi_x",
        "dpi_y",
        "max_dpi",
        "dpi_stages",
        "poll_rate",
        "supported_poll_rates",
    }
)
_OPTIONAL_PERIPHERAL_FIELDS = frozenset({"kind", "status", "device_type"})
_SNAPSHOT_FIELDS = (
    _REQUIRED_FIELDS
    | _OPTIONAL_BATTERY_FIELDS
    | _OPTIONAL_PERFORMANCE_FIELDS
    | _OPTIONAL_PERIPHERAL_FIELDS
)


class SnapshotValidationError(ValueError):
    """Raised when a provider returns an ambiguous device snapshot."""


class DBusDependencyError(RuntimeError):
    """Raised when a caller creates the service without ``dbus-next`` installed."""


class PeripheralError(RuntimeError):
    """A camera or audio request failed; the message names the device and is safe to show."""


class PeripheralArgumentError(PeripheralError, ValueError):
    """A camera or audio request was rejected before reaching a backend."""


@runtime_checkable
class DeviceSnapshotProvider(Protocol):
    """Read-only asynchronous source of GUI-contract device snapshots."""

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Return the current device mappings."""

@runtime_checkable
class DevicePerformanceWriter(Protocol):
    """Validated performance mutations owned by the background daemon."""

    async def set_dpi(self, object_path: str, dpi_x: int, dpi_y: int) -> None:
        """Apply one validated DPI pair."""

    async def set_poll_rate(self, object_path: str, rate: int) -> None:
        """Apply one validated polling rate."""


@runtime_checkable
class PeripheralControls(Protocol):
    """Validated camera and audio operations owned by the background daemon."""

    async def get_camera_controls(self, path: str) -> Sequence[Mapping[str, object]]:
        """Return the controls of one issued camera path."""

    async def set_camera_control(
        self, path: str, control_id: str, value: int | bool | str
    ) -> Mapping[str, object]:
        """Write one camera control and return its resulting state."""

    async def get_audio(self, path: str) -> Mapping[str, object]:
        """Return volume and mute state of one issued speaker path."""

    async def set_audio_volume(self, path: str, percent: int) -> Mapping[str, object]:
        """Set speaker volume and return the resulting state."""

    async def set_audio_muted(self, path: str, muted: bool) -> Mapping[str, object]:
        """Set speaker mute and return the resulting state."""


def encode_json(payload: object) -> str:
    """Encode a peripheral reply as canonical JSON."""

    return json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def validate_peripheral_path(path: object) -> str:
    """Accept only well-formed device identifiers; issuance is checked by the daemon."""

    try:
        return _required_path(path, "device path")
    except SnapshotValidationError as error:
        raise PeripheralArgumentError("device path is not a valid device identifier") from error


def validate_control_id(control_id: object) -> str:
    if not isinstance(control_id, str) or _CONTROL_ID.fullmatch(control_id) is None:
        raise PeripheralArgumentError("control id is not valid")
    return control_id


def _reject_constant(name: str) -> object:
    raise ValueError(name)


def decode_control_value(value_json: object) -> int | bool | str:
    """Decode one control value; only booleans, whole numbers and short text pass."""

    if not isinstance(value_json, str) or len(value_json) > MAX_CONTROL_VALUE_CHARS:
        raise PeripheralArgumentError("control value is not valid JSON")
    try:
        value = json.loads(value_json, parse_constant=_reject_constant)
    except ValueError as error:
        raise PeripheralArgumentError("control value is not valid JSON") from error
    if isinstance(value, bool) or (
        isinstance(value, str)
        and len(value) <= MAX_CONTROL_TEXT_CHARS
        and "\x00" not in value
    ):
        return value
    if isinstance(value, int):
        return value
    raise PeripheralArgumentError("control value must be a boolean, whole number or text")


def validate_percent(percent: object) -> int:
    if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
        raise PeripheralArgumentError("volume must be a whole number from 0 through 100")
    return percent


def validate_muted(muted: object) -> bool:
    if not isinstance(muted, bool):
        raise PeripheralArgumentError("muted must be true or false")
    return muted


def encode_device_snapshots(snapshots: Sequence[Mapping[str, object]]) -> str:
    """Validate and encode device snapshots as canonical JSON.

    Every identity field is required.  The output retains only the GUI
    contract's known fields, normalizes capabilities to a sorted array, and
    orders device entries by their D-Bus path.
    """

    if not isinstance(snapshots, Sequence) or isinstance(
        snapshots, (str, bytes, bytearray)
    ):
        raise SnapshotValidationError("snapshots must be a sequence of mappings")

    encoded: list[dict[str, object]] = []
    paths: set[str] = set()
    for index, snapshot in enumerate(snapshots):
        device = _validate_snapshot(snapshot, index)
        path = device["path"]
        assert isinstance(path, str)
        if path in paths:
            raise SnapshotValidationError(
                f"snapshot[{index}].path is duplicated: {path!r}"
            )
        paths.add(path)
        encoded.append(device)

    # OpenRazer devices first, then daemon-issued camera/audio entries, each by path.
    encoded.sort(key=lambda device: (str(device["path"]).startswith(PERIPHERAL_PATH_PREFIX), str(device["path"])))
    return json.dumps(
        encoded,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


class DeviceManagerState:
    """Provider-backed, D-Bus-independent current device snapshot state."""

    def __init__(self, provider: DeviceSnapshotProvider) -> None:
        self._provider = provider
        self._payload = "[]"
        self._has_refreshed = False
        self._listeners: list[Callable[[str], None]] = []

    @property
    def payload(self) -> str:
        """Return the most recently published canonical device JSON."""

        return self._payload

    def add_change_listener(self, listener: Callable[[str], None]) -> None:
        """Register a synchronous observer for changed refresh payloads."""

        self._listeners.append(listener)

    async def refresh(self) -> str:
        """Read, validate, and publish the provider's latest snapshot.

        The initial refresh always publishes its result, including an empty
        device list. Later refreshes publish only a distinct canonical payload.
        """

        payload = encode_device_snapshots(await self._provider.list_devices())
        changed = not self._has_refreshed or payload != self._payload
        self._payload = payload
        self._has_refreshed = True
        if changed:
            for listener in tuple(self._listeners):
                listener(payload)
        return payload


def create_device_manager_interface(
    state: DeviceManagerState,
    performance: DevicePerformanceWriter | None = None,
    peripherals: PeripheralControls | None = None,
) -> object:
    """Create the lazily imported ``dbus-next`` service interface for ``state``."""

    ServiceInterface, method, signal = _load_dbus_next()
    from dbus_next.errors import DBusError

    async def guarded(operation):  # type: ignore[no-untyped-def]
        if peripherals is None:
            raise DBusError(ERROR_FAILED, "Camera and audio controls are unavailable")
        try:
            return await operation()
        except PeripheralArgumentError as error:
            raise DBusError(ERROR_INVALID, str(error)) from error
        except PeripheralError as error:
            raise DBusError(ERROR_FAILED, str(error)) from error

    class DeviceManagerInterface(ServiceInterface):
        def __init__(self, manager_state: DeviceManagerState) -> None:
            super().__init__(DEVICE_MANAGER_INTERFACE)
            self._manager_state = manager_state
            manager_state.add_change_listener(self.DevicesChanged)

        @method()
        def ListDevices(self) -> "s":
            return self._manager_state.payload

        @method()
        async def SetDpi(self, object_path: "s", dpi_x: "u", dpi_y: "u") -> "":
            if performance is None:
                raise RuntimeError("Performance controls are unavailable")
            await performance.set_dpi(object_path, dpi_x, dpi_y)
            await self._manager_state.refresh()

        @method()
        async def SetPollRate(self, object_path: "s", rate: "u") -> "":
            if performance is None:
                raise RuntimeError("Performance controls are unavailable")
            await performance.set_poll_rate(object_path, rate)
            await self._manager_state.refresh()

        @method()
        async def RefreshDevices(self) -> "s":
            rediscover = getattr(peripherals, "rediscover", None)
            if rediscover is not None:
                await rediscover()
            return await self._manager_state.refresh()

        @method()
        async def GetCameraControls(self, path: "s") -> "s":
            async def run() -> str:
                return encode_json(
                    list(await peripherals.get_camera_controls(validate_peripheral_path(path)))
                )

            return await guarded(run)

        @method()
        async def SetCameraControl(self, path: "s", control_id: "s", value_json: "s") -> "s":
            async def run() -> str:
                checked = (
                    validate_peripheral_path(path),
                    validate_control_id(control_id),
                    decode_control_value(value_json),
                )
                return encode_json(await peripherals.set_camera_control(*checked))

            return await guarded(run)

        @method()
        async def GetAudio(self, path: "s") -> "s":
            async def run() -> str:
                return encode_json(await peripherals.get_audio(validate_peripheral_path(path)))

            return await guarded(run)

        @method()
        async def SetAudioVolume(self, path: "s", percent: "u") -> "s":
            async def run() -> str:
                checked = (validate_peripheral_path(path), validate_percent(percent))
                return encode_json(await peripherals.set_audio_volume(*checked))

            return await guarded(run)

        @method()
        async def SetAudioMuted(self, path: "s", muted: "b") -> "s":
            async def run() -> str:
                checked = (validate_peripheral_path(path), validate_muted(muted))
                return encode_json(await peripherals.set_audio_muted(*checked))

            return await guarded(run)

        @signal()
        def DevicesChanged(self, payload: "s") -> "s":
            return payload

    return DeviceManagerInterface(state)


async def export_device_manager(
    bus: object,
    state: DeviceManagerState,
    performance: DevicePerformanceWriter | None = None,
    peripherals: PeripheralControls | None = None,
) -> object:
    """Export the application interface and acquire its well-known bus name."""

    interface = create_device_manager_interface(state, performance, peripherals)
    bus.export(DEVICE_MANAGER_OBJECT_PATH, interface)  # type: ignore[attr-defined]
    await bus.request_name(APPLICATION_BUS_NAME)  # type: ignore[attr-defined]
    return interface


def _validate_snapshot(snapshot: Mapping[str, object], index: int) -> dict[str, object]:
    if not isinstance(snapshot, Mapping):
        raise SnapshotValidationError(f"snapshot[{index}] must be a mapping")

    fields = frozenset(snapshot)
    if any(not isinstance(field, str) for field in fields):
        raise SnapshotValidationError(f"snapshot[{index}] has a non-text field name")

    missing = _REQUIRED_FIELDS - fields
    unknown = fields - _SNAPSHOT_FIELDS
    if missing:
        raise SnapshotValidationError(
            f"snapshot[{index}] is missing required field(s): {', '.join(sorted(missing))}"
        )
    if unknown:
        raise SnapshotValidationError(
            f"snapshot[{index}] has unknown field(s): {', '.join(sorted(unknown))}"
        )

    path = _required_path(snapshot["path"], f"snapshot[{index}].path")
    return {
        "path": path,
        "name": _required_text(snapshot["name"], f"snapshot[{index}].name"),
        "vid": _usb_id(snapshot["vid"], f"snapshot[{index}].vid"),
        "pid": _usb_id(snapshot["pid"], f"snapshot[{index}].pid"),
        "serial": _required_text(snapshot["serial"], f"snapshot[{index}].serial"),
        "firmware": _required_text(snapshot["firmware"], f"snapshot[{index}].firmware"),
        "capabilities": _capabilities(
            snapshot["capabilities"], f"snapshot[{index}].capabilities"
        ),
        **_battery_fields(snapshot, index),
        **_performance_fields(snapshot, index),
        **_peripheral_fields(snapshot, index),
    }


def _peripheral_fields(snapshot: Mapping[str, object], index: int) -> dict[str, object]:
    fields: dict[str, object] = {}
    if "kind" in snapshot:
        kind = snapshot["kind"]
        if not isinstance(kind, str) or kind not in DEVICE_KINDS:
            raise SnapshotValidationError(
                f"snapshot[{index}].kind must be one of: {', '.join(sorted(DEVICE_KINDS))}"
            )
        fields["kind"] = kind
    if "device_type" in snapshot:
        fields["device_type"] = _required_text(
            snapshot["device_type"], f"snapshot[{index}].device_type"
        )
    if "status" in snapshot:
        fields["status"] = _required_text(snapshot["status"], f"snapshot[{index}].status")
    return fields


def _required_path(value: object, field: str) -> str:
    path = _required_text(value, field)
    segments = path.split("/")
    if (
        path == "/"
        or not path.startswith("/")
        or any(
            not segment
            or any(
                not character.isascii()
                or not (character.isalnum() or character == "_")
                for character in segment
            )
            for segment in segments[1:]
        )
    ):
        raise SnapshotValidationError(f"{field} must be a non-root D-Bus object path")
    return path


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SnapshotValidationError(f"{field} must be non-empty text")
    return value


def _usb_id(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFF:
        raise SnapshotValidationError(f"{field} must be an integer from 0 through 65535")
    return value


def _capabilities(value: object, field: str) -> list[str]:
    if not isinstance(value, Collection) or isinstance(
        value, (str, bytes, bytearray, Mapping)
    ):
        raise SnapshotValidationError(f"{field} must be a collection of capability names")
    if any(not isinstance(capability, str) or not capability.strip() for capability in value):
        raise SnapshotValidationError(f"{field} must contain non-empty text values")
    return sorted(set(value))


def _battery_fields(snapshot: Mapping[str, object], index: int) -> dict[str, object]:
    battery: dict[str, object] = {}
    field = f"snapshot[{index}].battery_percent"
    if "battery_percent" in snapshot:
        percent = snapshot["battery_percent"]
        if (
            isinstance(percent, bool)
            or not isinstance(percent, int | float)
            or not math.isfinite(percent)
            or not 0 <= percent <= 100
        ):
            raise SnapshotValidationError(
                f"{field} must be a finite number from 0 through 100"
            )
        battery["battery_percent"] = percent

    field = f"snapshot[{index}].is_charging"
    if "is_charging" in snapshot:
        charging = snapshot["is_charging"]
        if not isinstance(charging, bool):
            raise SnapshotValidationError(f"{field} must be a boolean")
        battery["is_charging"] = charging
    return battery


def _performance_fields(snapshot: Mapping[str, object], index: int) -> dict[str, object]:
    fields: dict[str, object] = {}
    for name in ("dpi_x", "dpi_y", "max_dpi"):
        if name in snapshot:
            fields[name] = _performance_int(snapshot[name], f"snapshot[{index}].{name}", 65535)
    if "poll_rate" in snapshot:
        fields["poll_rate"] = _performance_int(
            snapshot["poll_rate"], f"snapshot[{index}].poll_rate", None
        )
    if "dpi_stages" in snapshot:
        stages = snapshot["dpi_stages"]
        if not isinstance(stages, Collection) or isinstance(stages, (str, bytes, bytearray, Mapping)):
            raise SnapshotValidationError(f"snapshot[{index}].dpi_stages must be a sequence")
        fields["dpi_stages"] = [
            [
                _performance_int(pair[0], f"snapshot[{index}].dpi_stages[{stage}][0]", 65535),
                _performance_int(pair[1], f"snapshot[{index}].dpi_stages[{stage}][1]", 65535),
            ]
            for stage, pair in enumerate(stages)
            if isinstance(pair, Sequence) and not isinstance(pair, (str, bytes, bytearray)) and len(pair) == 2
        ]
        if len(fields["dpi_stages"]) != len(stages):
            raise SnapshotValidationError(f"snapshot[{index}].dpi_stages must contain DPI pairs")
    if "supported_poll_rates" in snapshot:
        rates = snapshot["supported_poll_rates"]
        if not isinstance(rates, Collection) or isinstance(rates, (str, bytes, bytearray, Mapping)):
            raise SnapshotValidationError(f"snapshot[{index}].supported_poll_rates must be a sequence")
        fields["supported_poll_rates"] = [
            _performance_int(rate, f"snapshot[{index}].supported_poll_rates", None)
            for rate in rates
        ]
    return fields


def _performance_int(value: object, field: str, maximum: int | None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SnapshotValidationError(f"{field} must be a positive integer")
    if maximum is not None and value > maximum:
        raise SnapshotValidationError(f"{field} must not exceed {maximum}")
    return value


def _load_dbus_next() -> tuple[object, object, object]:
    try:
        from dbus_next.service import ServiceInterface, method, signal
    except ModuleNotFoundError as error:
        if error.name == "dbus_next":
            raise DBusDependencyError(
                "dbus-next is required to create the D-Bus service interface"
            ) from error
        raise
    return ServiceInterface, method, signal