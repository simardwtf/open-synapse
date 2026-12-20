"""Combine OpenRazer devices with the Linux camera and audio backends.

OpenRazer owns the Razer lighting/input protocols.  The Leviathan V2 X speaker's
volume lives in the desktop sound server and the Kiyo Pro webcam is a UVC
device, so neither is an OpenRazer object (yet).  :class:`PeripheralHub` adds
them to the application's device snapshots and routes camera/audio requests to
the right backend.

Identity rules:

* Every camera and audio entry gets a stable, daemon-issued D-Bus-style path
  derived from the backend's own identifier.  Clients can only address paths the
  daemon handed out in the latest snapshot; backend paths never cross the bus.
* The Leviathan speaker is merged into an OpenRazer entry only when exactly one
  OpenRazer snapshot and exactly one audio endpoint match.  Anything else keeps the identities separate and
  says why; writes are never cross-routed.
* The speaker's lighting comes from OpenRazer when it lists a Leviathan, else from an optional OpenRGB snapshot source whose snapshots join the OpenRazer list before merging. An OpenRazer Leviathan always wins and the OpenRGB entry is then dropped. A speaker without lighting says why in its status.
* A failing, missing, busy or slow backend only affects its own device.  Backend
  discovery runs in a background task so it never delays OpenRazer snapshots.
* Raw helper/pactl output and device paths are logged, never sent to clients.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from .audio import AudioAmbiguousError, AudioError, AudioState
from .camera import (
    ERR_BUSY,
    ERR_DISCONNECTED,
    ERR_HELPER_MISSING,
    ERR_PERMISSION,
    ERR_TIMEOUT,
    CameraControl,
    CameraError,
    CameraValidationError,
)
from .ipc import (
    CAPABILITY_AUDIO_CONTROLS,
    CAPABILITY_CAMERA_CONTROLS,
    DeviceSnapshotProvider,
    PeripheralArgumentError,
    PeripheralError,
)
from .openrgb_lighting import STATUS_OPENRGB_SERVER_DOWN, STATUS_OPENRGB_SPEAKER_NOT_DETECTED

LOG = logging.getLogger(__name__)

RAZER_VENDOR_ID = 0x1532
LEVIATHAN_PRODUCT_ID = 0x054A
NOT_REPORTED = "Not reported"
SPEAKER_NAME = "Razer Leviathan V2 X"
CAMERA_NAME = "Razer Kiyo Pro"
MAX_NAME_CHARS = 80
CAMERA_PATH_PREFIX = "/net/it247/OpenSynapse/camera/"
AUDIO_PATH_PREFIX = "/net/it247/OpenSynapse/audio/"

STATUS_AMBIGUOUS = (
    "More than one Razer Leviathan V2 X entry or sound output was found, so sound "
    "controls are not linked to a lighting entry."
)
STATUS_AMBIGUOUS_OUTPUTS = (
    "More than one sound output matches the Leviathan V2 X; unplug or disable the "
    "extras so sound controls can be attached."
)
STATUS_NO_LIGHTING = (
    "Lighting is unavailable: OpenRazer does not list this speaker yet. "
    "Volume and mute work."
)
STATUS_OPENRGB_NOT_INSTALLED = (
    "OpenRGB is not installed, so the speaker lighting is unavailable. See the "
    '"Speaker lighting through OpenRGB" section of the README. Volume and mute work.'
)
STATUS_NO_AUDIO = "Sound controls are unavailable: no matching sound output was found."
STATUS_CAMERA_HELPER = (
    "Camera controls are unavailable: the CameraCtrls helper is missing or does not "
    "match the pinned version. Run scripts/install-user.sh."
)

MIN_FORCED_GAP = 1.0
_KIND_ROUTE_CAMERA = "camera"
_KIND_ROUTE_AUDIO = "audio"

_CAMERA_MESSAGES = {
    ERR_PERMISSION: "Permission denied opening the camera.",
    ERR_BUSY: "The camera is busy (in use by another application).",
    ERR_DISCONNECTED: "The camera was disconnected.",
    ERR_TIMEOUT: "The camera did not respond in time.",
    ERR_HELPER_MISSING: (
        "The CameraCtrls helper is missing or does not match the pinned version. "
        "Run scripts/install-user.sh."
    ),
}
_CAMERA_GENERIC = (
    "The camera helper reported an error. See the open-synapse daemon log for details "
    "(journalctl --user -u open-synapse)."
)


class OpenRgbSnapshotSource(Protocol):
    """The speaker lighting source: its current snapshots and why there are none."""

    @property
    def status(self) -> str | None: ...

    def snapshots(self) -> Sequence[Mapping[str, object]]: ...


class _CameraBackend(Protocol):
    async def discover(self) -> Sequence[Mapping[str, object]]: ...

    async def get_controls(self, path: str) -> Sequence[CameraControl]: ...

    async def set_control(
        self, path: str, control_id: str, value: int | bool | str
    ) -> CameraControl: ...


class _AudioBackend(Protocol):
    async def discover(self) -> Sequence[Mapping[str, object]]: ...

    async def get_audio(self, path: str) -> AudioState: ...

    async def set_volume(self, path: str, percent: int) -> AudioState: ...

    async def set_muted(self, path: str, muted: bool) -> AudioState: ...


@dataclass(frozen=True, slots=True)
class Route:
    """Where a daemon-issued path leads: one backend path and a display name."""

    kind: str
    backend_path: str
    name: str


@dataclass(frozen=True, slots=True)
class BackendSnapshot:
    """Latest camera and audio discovery results."""

    cameras: tuple[Mapping[str, object], ...] = ()
    audio: tuple[Mapping[str, object], ...] = ()
    audio_error: str | None = None
    audio_ambiguous: bool = False


def _issued_path(prefix: str, backend_path: str) -> str:
    digest = hashlib.sha256(backend_path.encode("utf-8", "replace")).hexdigest()[:16]
    return f"{prefix}{digest}"


def _hex_id(value: object, default: int) -> int:
    try:
        parsed = int(str(value), 16)
    except ValueError:
        return default
    return parsed if 0 <= parsed <= 0xFFFF else default


def clean_name(value: object, default: str) -> str:
    """A displayable device name: stripped, bounded, never empty."""

    if isinstance(value, str):
        text = " ".join(value.split())[:MAX_NAME_CHARS].strip()
        if text:
            return text
    return default


def _is_leviathan(snapshot: Mapping[str, object]) -> bool:
    return (
        snapshot.get("vid") == RAZER_VENDOR_ID
        and snapshot.get("pid") == LEVIATHAN_PRODUCT_ID
    )


def _openrgb_installed() -> bool:
    return shutil.which("openrgb") is not None


def merge_snapshots(
    razer: Sequence[Mapping[str, object]],
    backends: BackendSnapshot,
    no_lighting_status: str = STATUS_NO_LIGHTING,
) -> tuple[list[dict[str, object]], dict[str, Route]]:
    """Merge OpenRazer snapshots with camera and audio endpoints.

    Returns the combined snapshots (OpenRazer entries first) and the routing
    table for the issued paths.

    ``no_lighting_status`` is the status of a speaker endpoint that has no lighting entry.
    """

    devices = [dict(snapshot) for snapshot in razer]
    routes: dict[str, Route] = {}
    speakers = [device for device in devices if _is_leviathan(device)]
    endpoints = [endpoint for endpoint in backends.audio if endpoint.get("path")]

    def standalone(endpoint: Mapping[str, object], status: str) -> None:
        name = clean_name(endpoint.get("name"), SPEAKER_NAME)
        path = _issued_path(AUDIO_PATH_PREFIX, str(endpoint["path"]))
        routes[path] = Route(_KIND_ROUTE_AUDIO, str(endpoint["path"]), name)
        devices.append(
            {
                "path": path,
                "name": name,
                "vid": RAZER_VENDOR_ID,
                "pid": LEVIATHAN_PRODUCT_ID,
                "serial": NOT_REPORTED,
                "firmware": NOT_REPORTED,
                "capabilities": [CAPABILITY_AUDIO_CONTROLS],
                "kind": "speaker",
                "status": status,
            }
        )

    if backends.audio_ambiguous:
        for speaker in speakers:
            speaker["kind"] = "speaker"
            speaker["status"] = STATUS_AMBIGUOUS_OUTPUTS
        if not speakers:
            devices.append(
                {
                    "path": _issued_path(AUDIO_PATH_PREFIX, "ambiguous-outputs"),
                    "name": SPEAKER_NAME,
                    "vid": RAZER_VENDOR_ID,
                    "pid": LEVIATHAN_PRODUCT_ID,
                    "serial": NOT_REPORTED,
                    "firmware": NOT_REPORTED,
                    "capabilities": [],
                    "kind": "speaker",
                    "status": STATUS_AMBIGUOUS_OUTPUTS,
                }
            )
    elif not endpoints:
        reason = backends.audio_error or STATUS_NO_AUDIO
        for speaker in speakers:
            speaker["kind"] = "speaker"
            speaker["status"] = reason
    elif len(speakers) == 1 and len(endpoints) == 1:
        speaker, endpoint = speakers[0], endpoints[0]
        speaker["kind"] = "speaker"
        capabilities = set(_capabilities(speaker))
        capabilities.add(CAPABILITY_AUDIO_CONTROLS)
        speaker["capabilities"] = sorted(capabilities)
        routes[str(speaker["path"])] = Route(
            _KIND_ROUTE_AUDIO, str(endpoint["path"]), clean_name(speaker.get("name"), SPEAKER_NAME)
        )
    else:
        alone = not speakers and len(endpoints) == 1
        for speaker in speakers:
            speaker["kind"] = "speaker"
            speaker["status"] = STATUS_AMBIGUOUS
        for endpoint in endpoints:
            standalone(endpoint, no_lighting_status if alone else STATUS_AMBIGUOUS)

    for camera in backends.cameras:
        backend_path = camera.get("path")
        if not isinstance(backend_path, str) or not backend_path:
            continue
        name = clean_name(camera.get("name"), CAMERA_NAME)
        path = _issued_path(CAMERA_PATH_PREFIX, backend_path)
        available = camera.get("available") is True
        entry: dict[str, object] = {
            "path": path,
            "name": name,
            "vid": _hex_id(camera.get("vendor_id"), RAZER_VENDOR_ID),
            "pid": _hex_id(camera.get("product_id"), 0),
            "serial": NOT_REPORTED,
            "firmware": NOT_REPORTED,
            "capabilities": [CAPABILITY_CAMERA_CONTROLS] if available else [],
            "kind": "webcam",
        }
        if available:
            routes[path] = Route(_KIND_ROUTE_CAMERA, backend_path, name)
        else:
            entry["status"] = STATUS_CAMERA_HELPER
        devices.append(entry)
    return devices, routes


def _capabilities(snapshot: Mapping[str, object]) -> list[str]:
    value = snapshot.get("capabilities")
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [item for item in value if isinstance(item, str)]
    return []


def control_to_json(control: CameraControl) -> dict[str, object]:
    return {
        "id": control.id,
        "label": control.label,
        "type": control.type,
        "value": control.value,
        "default": control.default,
        "min": control.min,
        "max": control.max,
        "step": control.step,
        "choices": list(control.choices),
        "read_only": control.read_only,
        "inactive": control.inactive,
        "value_source": control.value_source,
    }


def audio_message(error: Exception) -> str:
    """Client-safe text for an audio failure; raw pactl output stays in the log."""

    text = str(error)
    if text.startswith("pactl failed"):
        return "The sound server rejected the request."
    if text.startswith("cannot run pactl"):
        return "pactl could not be run."
    return text


class PeripheralHub:
    """Device snapshot provider and camera/audio router for the daemon."""

    def __init__(
        self,
        razer: DeviceSnapshotProvider,
        camera: _CameraBackend | None = None,
        audio: _AudioBackend | None = None,
        *,
        discovery_interval: float = 5.0,
        first_wait: float = 2.0,
        openrgb: OpenRgbSnapshotSource | None = None,
        openrgb_installed: Callable[[], bool] = _openrgb_installed,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._razer = razer
        self._camera = camera
        self._audio = audio
        self._interval = discovery_interval
        self._first_wait = first_wait
        self._clock = clock
        self._openrgb = openrgb
        self._openrgb_installed = openrgb_installed
        self._backends = BackendSnapshot()
        self._discovered_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._waited_first = False
        self._generation = 0
        self._forced: asyncio.Task[None] | None = None
        self._routes: dict[str, Route] = {}

    # -- snapshots ---------------------------------------------------------

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """OpenRazer devices plus camera and audio entries.

        OpenRazer errors propagate as before.  Backend discovery runs in the
        background: only the very first call waits (briefly) for it, and a slow
        or failing camera/audio backend never delays or removes another device.
        """

        razer = tuple(await self._razer.list_devices())
        no_lighting_status = STATUS_NO_LIGHTING
        if self._openrgb is not None:
            # Sampled on every listing: the source's list empties while OpenRGB rescans.
            # An OpenRazer Leviathan wins; two speaker entries would be ambiguous.
            if not any(_is_leviathan(device) for device in razer):
                razer += tuple(self._openrgb.snapshots())
            no_lighting_status = self._lighting_status(self._openrgb.status)
        now = self._clock()
        stale = self._discovered_at is None or now - self._discovered_at >= self._interval
        if stale and (self._task is None or self._task.done()):
            self._start_discovery()
        if not self._waited_first and self._task is not None:
            self._waited_first = True
            await asyncio.wait({self._task}, timeout=self._first_wait)
        devices, routes = merge_snapshots(razer, self._backends, no_lighting_status)
        self._routes = routes
        return devices

    def _start_discovery(self) -> asyncio.Task[None]:
        # Results of an older discovery are discarded once a newer one has started.
        self._generation += 1
        self._task = asyncio.ensure_future(self._discover(self._generation))
        return self._task

    def _lighting_status(self, reason: str | None) -> str:
        if reason == STATUS_OPENRGB_SERVER_DOWN and not self._openrgb_installed():
            return STATUS_OPENRGB_NOT_INSTALLED
        return reason or STATUS_OPENRGB_SPEAKER_NOT_DETECTED

    async def rediscover(self, timeout: float = 8.0) -> None:
        """Run a fresh camera/audio discovery now and wait for it (bounded).

        Concurrent callers share one in-flight forced scan, and a scan that
        finished under ``MIN_FORCED_GAP`` seconds ago is not repeated.
        """

        self._waited_first = True
        forced = self._forced
        if forced is None or forced.done():
            if (
                self._discovered_at is not None
                and self._clock() - self._discovered_at < MIN_FORCED_GAP
                and (self._task is None or self._task.done())
            ):
                return
            forced = self._forced = self._start_discovery()
        await asyncio.wait({forced}, timeout=timeout)

    async def _discover(self, generation: int) -> None:
        await asyncio.gather(self._discover_cameras(generation), self._discover_audio(generation))
        if generation == self._generation:
            self._discovered_at = self._clock()

    async def _discover_cameras(self, generation: int) -> None:
        cameras: tuple[Mapping[str, object], ...] = ()
        if self._camera is not None:
            try:
                cameras = tuple(await self._camera.discover())
            except Exception:  # noqa: BLE001 - a broken camera must not hide other devices
                LOG.exception("camera discovery failed")
        if generation != self._generation:
            return
        self._backends = BackendSnapshot(
            cameras, self._backends.audio, self._backends.audio_error, self._backends.audio_ambiguous
        )

    async def _discover_audio(self, generation: int) -> None:
        audio: tuple[Mapping[str, object], ...] = ()
        error_text: str | None = None
        ambiguous = False
        if self._audio is not None:
            try:
                audio = tuple(await self._audio.discover())
            except AudioAmbiguousError as error:
                LOG.warning("audio discovery: %s", error)
                ambiguous = True
            except AudioError as error:
                LOG.warning("audio discovery failed: %s", error)
                error_text = f"Sound controls are unavailable: {audio_message(error)}"
            except Exception:  # noqa: BLE001
                LOG.exception("audio discovery failed")
                error_text = "Sound controls are unavailable: audio discovery failed."
        if generation != self._generation:
            return
        self._backends = BackendSnapshot(self._backends.cameras, audio, error_text, ambiguous)

    def _route(self, path: str, kind: str) -> Route:
        route = self._routes.get(path)
        if route is None or route.kind != kind:
            label = "camera" if kind == _KIND_ROUTE_CAMERA else "speaker"
            raise PeripheralArgumentError(
                f"Unknown or disconnected {label}. Refresh the device list and try again."
            )
        return route

    # -- camera --------------------------------------------------------------

    async def get_camera_controls(self, path: str) -> Sequence[Mapping[str, object]]:
        route = self._route(path, _KIND_ROUTE_CAMERA)
        controls = await self._camera_call(route, self._camera_backend().get_controls(route.backend_path))
        return [control_to_json(control) for control in controls]

    async def set_camera_control(
        self, path: str, control_id: str, value: int | bool | str
    ) -> Mapping[str, object]:
        route = self._route(path, _KIND_ROUTE_CAMERA)
        control = await self._camera_call(
            route, self._camera_backend().set_control(route.backend_path, control_id, value)
        )
        return control_to_json(control)

    def _camera_backend(self) -> _CameraBackend:
        if self._camera is None:
            raise PeripheralError("Camera controls are not available in this daemon.")
        return self._camera

    @staticmethod
    async def _camera_call(route: Route, call):  # type: ignore[no-untyped-def]
        try:
            return await call
        except CameraValidationError as error:
            raise PeripheralArgumentError(f"{route.name}: {error.message}") from error
        except CameraError as error:
            LOG.warning("camera request failed (%s): %s", error.code, error.message)
            message = _CAMERA_MESSAGES.get(error.code, _CAMERA_GENERIC)
            raise PeripheralError(f"{route.name}: {message}") from error
        except Exception as error:  # noqa: BLE001
            LOG.exception("unexpected camera failure")
            raise PeripheralError(f"{route.name}: camera request failed unexpectedly.") from error

    # -- audio ---------------------------------------------------------------

    async def get_audio(self, path: str) -> Mapping[str, object]:
        route = self._route(path, _KIND_ROUTE_AUDIO)
        backend = self._audio_backend()
        return await self._audio_call(route, backend.get_audio(route.backend_path))

    async def set_audio_volume(self, path: str, percent: int) -> Mapping[str, object]:
        route = self._route(path, _KIND_ROUTE_AUDIO)
        backend = self._audio_backend()
        return await self._audio_call(route, backend.set_volume(route.backend_path, percent))

    async def set_audio_muted(self, path: str, muted: bool) -> Mapping[str, object]:
        route = self._route(path, _KIND_ROUTE_AUDIO)
        backend = self._audio_backend()
        return await self._audio_call(route, backend.set_muted(route.backend_path, muted))

    def _audio_backend(self) -> _AudioBackend:
        if self._audio is None:
            raise PeripheralError("Sound controls are not available in this daemon.")
        return self._audio

    @staticmethod
    async def _audio_call(route: Route, call) -> Mapping[str, object]:  # type: ignore[no-untyped-def]
        try:
            state = await call
        except AudioError as error:
            LOG.warning("audio request failed: %s", error)
            raise PeripheralError(f"{route.name}: {audio_message(error)}") from error
        except Exception as error:  # noqa: BLE001
            LOG.exception("unexpected audio failure")
            raise PeripheralError(f"{route.name}: sound request failed unexpectedly.") from error
        return {"percent": state.percent, "muted": state.muted}


__all__ = [
    "AUDIO_PATH_PREFIX",
    "BackendSnapshot",
    "CAMERA_PATH_PREFIX",
    "OpenRgbSnapshotSource",
    "PeripheralHub",
    "Route",
    "STATUS_AMBIGUOUS",
    "STATUS_CAMERA_HELPER",
    "STATUS_NO_AUDIO",
    "STATUS_NO_LIGHTING",
    "STATUS_OPENRGB_NOT_INSTALLED",
    "STATUS_AMBIGUOUS_OUTPUTS",
    "audio_message",
    "clean_name",
    "control_to_json",
    "merge_snapshots",
]
