"""Unprivileged background owner for device discovery state.

The daemon reads the upstream OpenRazer session-bus service and republishes
validated read-only snapshots on the application's own D-Bus interface. Future
phases add remapping, macros, profile switching, and synchronization here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from typing import Protocol, cast, runtime_checkable

from .audio import LeviathanAudio
from .camera import CameraController
from .ipc import DeviceManagerState, export_device_manager
from .config_service import ConfigService
from .input_engine import InputEngine
from .input_ipc import export_input
from .lighting import LightingController, OpenRazerLightingBackend
from .lighting_ipc import export_lighting
from .openrgb import OpenRgbClient
from .openrgb_lighting import (
    SPEAKER_PID,
    SPEAKER_VID,
    OpenRgbLightingBackend,
    OpenRgbSpeakerSource,
    find_usb_device,
)
from .profiles_ipc import export_profiles
from .openrazer import DBusNextTransport, DeviceWatcher, DiscoveredDevice
from .performance import LivePerformance, PerformanceController, PerformanceTransport
from .peripherals import PeripheralHub

LOG = logging.getLogger(__name__)


@runtime_checkable
class PowerStateReader(Protocol):
    """Optional read-only source for live battery information."""

    async def get_power_state(self, object_path: str) -> tuple[float | None, bool | None]:
        """Return battery percentage and charging state for one device."""


class OpenRazerDeviceProvider:
    """Adapt immutable OpenRazer snapshots to the application D-Bus contract."""

    def __init__(self, watcher: DeviceWatcher, transport: object) -> None:
        self._watcher = watcher
        self._transport = transport
        self._performance = PerformanceController(cast(PerformanceTransport, transport))

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Poll OpenRazer and produce complete, deterministic GUI snapshots."""

        await self._watcher.poll()
        devices = self._watcher.current_devices
        snapshots = await asyncio.gather(
            *(self._snapshot(device) for device in devices), return_exceptions=False
        )
        return tuple(snapshot for snapshot in snapshots if snapshot is not None)

    async def set_dpi(self, object_path: str, dpi_x: int, dpi_y: int) -> None:
        """Apply validated DPI to a currently discovered device."""

        device = self._device(object_path)
        current = await self._performance.snapshot(object_path, device.capabilities)
        await self._performance.set_dpi(object_path, dpi_x, dpi_y, current)

    async def set_poll_rate(self, object_path: str, rate: int) -> None:
        """Apply an advertised polling rate to a currently discovered device."""

        device = self._device(object_path)
        current = await self._performance.snapshot(object_path, device.capabilities)
        await self._performance.set_poll_rate(object_path, rate, current)

    async def _snapshot(self, device: DiscoveredDevice) -> Mapping[str, object] | None:
        # The application IPC contract is deliberately strict. A partial upstream
        # read is retried at the next poll rather than published as ambiguous state.
        if (
            not device.name
            or device.usb_vid is None
            or device.usb_pid is None
            or not device.serial
            or not device.firmware
        ):
            LOG.warning("withholding incomplete OpenRazer device %s", device.object_path)
            return None

        snapshot: dict[str, object] = {
            "path": device.object_path,
            "name": device.name,
            "vid": device.usb_vid,
            "pid": device.usb_pid,
            "serial": device.serial,
            "firmware": device.firmware,
            "capabilities": sorted(device.capabilities),
        }
        device_type = (device.device_type or "").strip()
        if device_type:
            snapshot["device_type"] = device_type
        if "battery" in device.capabilities and isinstance(
            self._transport, PowerStateReader
        ):
            try:
                battery_percent, is_charging = await self._transport.get_power_state(
                    device.object_path
                )
            except Exception as error:
                LOG.warning(
                    "could not read battery state for %s: %s", device.object_path, error
                )
            else:
                if battery_percent is not None:
                    snapshot["battery_percent"] = battery_percent
                if is_charging is not None:
                    snapshot["is_charging"] = is_charging

        performance = await self._performance.snapshot(
            device.object_path, device.capabilities
        )
        snapshot.update(_performance_fields(performance))
        return snapshot

    def _device(self, object_path: str) -> DiscoveredDevice:
        for device in self._watcher.current_devices:
            if device.object_path == object_path:
                return device
        raise ValueError("device is no longer connected")


_INPUT_TYPE_PRIORITY = {"mouse": 0, "keyboard": 1}


def resolve_input_path(devices: Sequence[DiscoveredDevice], usb_id: str) -> str | None:
    """Map an input USB id to one OpenRazer object path, deterministically.

    A docked mouse and its dock share one USB id; the input nodes belong to the
    mouse, so mouse and keyboard objects win over accessories, then path order.
    """

    matches = [
        device
        for device in devices
        if device.usb_vid is not None
        and device.usb_pid is not None
        and f"{device.usb_vid:04x}:{device.usb_pid:04x}" == usb_id
    ]
    if not matches:
        return None
    matches.sort(
        key=lambda device: (
            _INPUT_TYPE_PRIORITY.get(device.device_type or "", 2),
            device.object_path,
        )
    )
    return matches[0].object_path


async def serve(*, poll_interval: float = 1.0) -> None:
    """Serve D-Bus snapshots until cancelled or terminated by systemd."""

    transport = await DBusNextTransport.connect()
    watcher = DeviceWatcher(transport, poll_interval=poll_interval)
    provider = OpenRazerDeviceProvider(watcher, transport)
    openrgb_client = OpenRgbClient()
    speaker_source = OpenRgbSpeakerSource(
        openrgb_client, usb_state=lambda: find_usb_device(SPEAKER_VID, SPEAKER_PID)
    )
    peripherals = PeripheralHub(provider, CameraController(), LeviathanAudio(), openrgb=speaker_source)
    state = DeviceManagerState(peripherals)

    config_service = ConfigService()
    await config_service.start()
    lighting = LightingController(
        [
            OpenRazerLightingBackend(transport),
            OpenRgbLightingBackend(openrgb_client, speaker_source),
        ],
        config_service,
    )
    await lighting.start()

    def resolve_usb_path(usb_id: str) -> str | None:
        return resolve_input_path(watcher.current_devices, usb_id)

    def lighting_devices() -> tuple[DiscoveredDevice, ...]:
        # Sampled on every iteration: the source's list empties while OpenRGB rescans
        # and the saved lighting is re-applied when the speaker re-enters it.
        # An OpenRazer-listed Leviathan wins: tracking both would write the saved
        # effect through both stacks.
        native = tuple(watcher.current_devices)
        if any(device.usb_vid == SPEAKER_VID and device.usb_pid == SPEAKER_PID for device in native):
            return native
        return native + speaker_source.current_devices

    engine = InputEngine(config_service, path_resolver=resolve_usb_path)
    await engine.start()
    try:
        await speaker_source.start()  # returns at once; detection runs in the background
        await state.refresh()
        lighting.sync_devices(lighting_devices())
        await export_profiles(transport.bus, config_service)
        await export_lighting(transport.bus, lighting)
        await export_input(transport.bus, engine)
        await export_device_manager(transport.bus, state, provider, peripherals)
        LOG.info("serving OpenRazer, camera and audio devices, lighting, profiles and input")
        while True:
            await asyncio.sleep(poll_interval)
            await state.refresh()
            lighting.sync_devices(lighting_devices())
    finally:
        try:
            await engine.stop()
            await lighting.close()
            await speaker_source.close()  # also closes the OpenRGB client
        finally:
            transport.disconnect()


def main() -> int:
    """Start the service entry point used by the systemd user unit."""

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return 0
    return 0



def _performance_fields(performance: LivePerformance) -> dict[str, object]:
    fields: dict[str, object] = {}
    for name in (
        "dpi_x",
        "dpi_y",
        "max_dpi",
        "dpi_stages",
        "poll_rate",
        "supported_poll_rates",
    ):
        value = getattr(performance, name)
        if value is not None:
            fields[name] = value
    return fields
__all__ = [
    "OpenRazerDeviceProvider",
    "PowerStateReader",
    "main",
    "resolve_input_path",
    "serve",
]
