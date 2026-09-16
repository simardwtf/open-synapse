"""Application-owned D-Bus device snapshot boundary.

The state engine in this module intentionally uses only the standard library.
The ``dbus-next`` dependency is imported only when callers create or export the
service interface, so discovery and snapshot validation remain usable before
optional runtime dependencies are installed.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
import json
import math
from typing import Protocol, runtime_checkable


APPLICATION_BUS_NAME = "net.it247.OpenRazerSynapse"
DEVICE_MANAGER_OBJECT_PATH = "/net/it247/OpenRazerSynapse"
DEVICE_MANAGER_INTERFACE = "net.it247.OpenRazerSynapse.DeviceManager"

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
_SNAPSHOT_FIELDS = (
    _REQUIRED_FIELDS | _OPTIONAL_BATTERY_FIELDS | _OPTIONAL_PERFORMANCE_FIELDS
)


class SnapshotValidationError(ValueError):
    """Raised when a provider returns an ambiguous device snapshot."""


class DBusDependencyError(RuntimeError):
    """Raised when a caller creates the service without ``dbus-next`` installed."""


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

    encoded.sort(key=lambda device: str(device["path"]))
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
    state: DeviceManagerState, performance: DevicePerformanceWriter | None = None
) -> object:
    """Create the lazily imported ``dbus-next`` service interface for ``state``."""

    ServiceInterface, method, signal = _load_dbus_next()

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

        @signal()
        def DevicesChanged(self, payload: "s") -> "s":
            return payload

    return DeviceManagerInterface(state)


async def export_device_manager(
    bus: object, state: DeviceManagerState, performance: DevicePerformanceWriter | None = None
) -> object:
    """Export the application interface and acquire its well-known bus name."""

    interface = create_device_manager_interface(state, performance)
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
    }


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