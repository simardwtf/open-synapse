"""Unprivileged background owner for device discovery state.

The daemon reads the upstream OpenRazer session-bus service and republishes
validated read-only snapshots on the application's own D-Bus interface. Future
phases add remapping, macros, profile switching, and synchronization here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from contextlib import suppress
from typing import Protocol, runtime_checkable

from .ipc import DeviceManagerState, export_device_manager
from .openrazer import DBusNextTransport, DeviceWatcher, DiscoveredDevice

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

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Poll OpenRazer and produce complete, deterministic GUI snapshots."""

        await self._watcher.poll()
        devices = self._watcher.current_devices
        snapshots = await asyncio.gather(
            *(self._snapshot(device) for device in devices), return_exceptions=False
        )
        return tuple(snapshot for snapshot in snapshots if snapshot is not None)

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
        if "battery" not in device.capabilities:
            return snapshot

        reader = self._transport
        if not isinstance(reader, PowerStateReader):
            return snapshot
        try:
            battery_percent, is_charging = await reader.get_power_state(device.object_path)
        except Exception as error:
            LOG.warning("could not read battery state for %s: %s", device.object_path, error)
            return snapshot
        if battery_percent is not None:
            snapshot["battery_percent"] = battery_percent
        if is_charging is not None:
            snapshot["is_charging"] = is_charging
        return snapshot


async def serve(*, poll_interval: float = 1.0) -> None:
    """Serve D-Bus snapshots until cancelled or terminated by systemd."""

    transport = await DBusNextTransport.connect()
    watcher = DeviceWatcher(transport, poll_interval=poll_interval)
    provider = OpenRazerDeviceProvider(watcher, transport)
    state = DeviceManagerState(provider)
    await state.refresh()
    await export_device_manager(transport.bus, state)
    LOG.info("serving OpenRazer device snapshots")
    try:
        while True:
            await asyncio.sleep(poll_interval)
            await state.refresh()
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


__all__ = ["OpenRazerDeviceProvider", "PowerStateReader", "main", "serve"]
