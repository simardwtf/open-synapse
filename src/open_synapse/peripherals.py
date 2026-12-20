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
  OpenRazer snapshot and exactly one audio endpoint match.  Anything else keeps
  the identities separate and says why; writes are never cross-routed.
* A failing, missing or busy backend only affects its own device.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from .audio import AudioError, AudioState
from .camera import CameraControl, CameraError, CameraValidationError
from .ipc import (
    CAPABILITY_AUDIO_CONTROLS,
    CAPABILITY_CAMERA_CONTROLS,
    DeviceSnapshotProvider,
    PeripheralArgumentError,
    PeripheralError,
)

LOG = logging.getLogger(__name__)

RAZER_VENDOR_ID = 0x1532
LEVIATHAN_PRODUCT_ID = 0x054A
NOT_REPORTED = "Not reported"
CAMERA_PATH_PREFIX = "/net/it247/OpenSynapse/camera/"
AUDIO_PATH_PREFIX = "/net/it247/OpenSynapse/audio/"

STATUS_AMBIGUOUS = (
    "More than one Razer Leviathan V2 X was found, so its sound controls are "
    "listed separately and are not linked to the lighting entry."
)
STATUS_NO_LIGHTING = (
    "Lighting is unavailable: OpenRazer does not list this speaker yet. "
    "Volume and mute work."
)
STATUS_NO_AUDIO = "Sound controls are unavailable: no matching sound output was found."

_KIND_ROUTE_CAMERA = "camera"
_KIND_ROUTE_AUDIO = "audio"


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


def _issued_path(prefix: str, backend_path: str) -> str:
    digest = hashlib.sha256(backend_path.encode("utf-8", "replace")).hexdigest()[:16]
    return f"{prefix}{digest}"


def _hex_id(value: object, default: int) -> int:
    try:
        parsed = int(str(value), 16)
    except ValueError:
        return default
    return parsed if 0 <= parsed <= 0xFFFF else default


def _is_leviathan(snapshot: Mapping[str, object]) -> bool:
    return (
        snapshot.get("vid") == RAZER_VENDOR_ID
        and snapshot.get("pid") == LEVIATHAN_PRODUCT_ID
    )


def merge_snapshots(
    razer: Sequence[Mapping[str, object]], backends: BackendSnapshot
) -> tuple[list[dict[str, object]], dict[str, Route]]:
    """Merge OpenRazer snapshots with camera and audio endpoints.

    Returns the combined snapshots and the routing table for the issued paths.
    """

    devices = [dict(snapshot) for snapshot in razer]
    routes: dict[str, Route] = {}
    speakers = [device for device in devices if _is_leviathan(device)]
    endpoints = [endpoint for endpoint in backends.audio if endpoint.get("path")]

    if len(speakers) == 1 and len(endpoints) == 1:
        speaker, endpoint = speakers[0], endpoints[0]
        capabilities = set(_capabilities(speaker))
        capabilities.add(CAPABILITY_AUDIO_CONTROLS)
        speaker["capabilities"] = sorted(capabilities)
        speaker["kind"] = "speaker"
        routes[str(speaker["path"])] = Route(
            _KIND_ROUTE_AUDIO, str(endpoint["path"]), str(speaker.get("name") or "Speaker")
        )
    elif not endpoints:
        reason = backends.audio_error or STATUS_NO_AUDIO
        for speaker in speakers:
            speaker["kind"] = "speaker"
            speaker["status"] = reason
    else:
        standalone = not speakers and len(endpoints) == 1
        for speaker in speakers:
            speaker["kind"] = "speaker"
            speaker["status"] = STATUS_AMBIGUOUS
        for endpoint in endpoints:
            name = str(endpoint.get("name") or "Razer Leviathan V2 X")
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
                    "status": STATUS_NO_LIGHTING if standalone else STATUS_AMBIGUOUS,
                }
            )

    for camera in backends.cameras:
        backend_path = camera.get("path")
        if not isinstance(backend_path, str) or not backend_path:
            continue
        name = str(camera.get("name") or "Razer Kiyo Pro")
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
            detail = camera.get("detail")
            entry["status"] = (
                f"Camera controls are unavailable: {detail}"
                if isinstance(detail, str) and detail
                else "Camera controls are unavailable."
            )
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


class PeripheralHub:
    """Device snapshot provider and camera/audio router for the daemon."""

    def __init__(
        self,
        razer: DeviceSnapshotProvider,
        camera: _CameraBackend | None = None,
        audio: _AudioBackend | None = None,
        *,
        discovery_interval: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._razer = razer
        self._camera = camera
        self._audio = audio
        self._interval = discovery_interval
        self._clock = clock
        self._backends = BackendSnapshot()
        self._discovered_at: float | None = None
        self._routes: dict[str, Route] = {}

    # -- snapshots ---------------------------------------------------------

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """OpenRazer devices plus camera and audio entries.

        OpenRazer errors propagate as before.  Camera and audio failures are
        contained: they never remove another device's entry.
        """

        razer = tuple(await self._razer.list_devices())
        now = self._clock()
        if self._discovered_at is None or now - self._discovered_at >= self._interval:
            self._backends = await self._discover()
            self._discovered_at = now
        devices, routes = merge_snapshots(razer, self._backends)
        self._routes = routes
        return devices

    async def _discover(self) -> BackendSnapshot:
        cameras: tuple[Mapping[str, object], ...] = ()
        if self._camera is not None:
            try:
                cameras = tuple(await self._camera.discover())
            except Exception:  # noqa: BLE001 - a broken camera must not hide other devices
                LOG.exception("camera discovery failed")
        audio: tuple[Mapping[str, object], ...] = ()
        audio_error: str | None = None
        if self._audio is not None:
            try:
                audio = tuple(await self._audio.discover())
            except AudioError as error:
                LOG.warning("audio discovery failed: %s", error)
                audio_error = f"Sound controls are unavailable: {error}"
            except Exception:  # noqa: BLE001
                LOG.exception("audio discovery failed")
                audio_error = "Sound controls are unavailable: audio discovery failed."
        return BackendSnapshot(cameras, audio, audio_error)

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
            raise PeripheralError(f"{route.name}: {error.message}") from error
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
            raise PeripheralError(f"{route.name}: {error}") from error
        except Exception as error:  # noqa: BLE001
            LOG.exception("unexpected audio failure")
            raise PeripheralError(f"{route.name}: sound request failed unexpectedly.") from error
        return {"percent": state.percent, "muted": state.muted}


__all__ = [
    "AUDIO_PATH_PREFIX",
    "BackendSnapshot",
    "CAMERA_PATH_PREFIX",
    "PeripheralHub",
    "Route",
    "STATUS_AMBIGUOUS",
    "STATUS_NO_AUDIO",
    "STATUS_NO_LIGHTING",
    "control_to_json",
    "merge_snapshots",
]
