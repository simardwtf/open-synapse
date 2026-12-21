"""Command-line entry point for the OpenRazer desktop application."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from .ipc import APPLICATION_BUS_NAME, DEVICE_MANAGER_INTERFACE, DEVICE_MANAGER_OBJECT_PATH


class ApplicationDaemonError(RuntimeError):
    """Raised when the application-owned D-Bus service is unavailable or invalid."""


class ApplicationDBusDeviceProvider:
    """Read GUI device snapshots from the application's background daemon."""

    async def list_devices(self) -> Sequence[Mapping[str, object]]:
        """Return the latest validated daemon snapshot over the session bus."""

        try:
            from dbus_next import BusType
            from dbus_next.aio import MessageBus
        except ModuleNotFoundError as error:
            if error.name == "dbus_next" or error.name.startswith("dbus_next."):
                raise ApplicationDaemonError(
                    "OpenRazer requires dbus-next. Install the application dependencies."
                ) from error
            raise

        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        try:
            node = await bus.introspect(APPLICATION_BUS_NAME, DEVICE_MANAGER_OBJECT_PATH)
            proxy = bus.get_proxy_object(
                APPLICATION_BUS_NAME, DEVICE_MANAGER_OBJECT_PATH, node
            )
            interface = proxy.get_interface(DEVICE_MANAGER_INTERFACE)
            payload = await interface.call_list_devices()
        except Exception as error:
            raise ApplicationDaemonError(
                "open-synapse background service is unavailable. Start "
                "open-synapse.service with systemctl --user start "
                "open-synapse.service."
            ) from error
        finally:
            bus.disconnect()

        try:
            decoded = json.loads(payload)
        except json.JSONDecodeError as error:
            raise ApplicationDaemonError("open-synapse daemon returned malformed device data.") from error
        if not isinstance(decoded, list) or not all(isinstance(item, Mapping) for item in decoded):
            raise ApplicationDaemonError("open-synapse daemon returned an invalid device snapshot.")
        return tuple(dict(item) for item in decoded)

    async def set_dpi(self, object_path: str, dpi_x: int, dpi_y: int) -> None:
        """Request a validated DPI change through the application daemon."""

        await self._call_performance("set_dpi", object_path, dpi_x, dpi_y)

    async def set_poll_rate(self, object_path: str, rate: int) -> None:
        """Request a validated polling-rate change through the application daemon."""

        await self._call_performance("set_poll_rate", object_path, rate)

    async def _call_performance(self, method_name: str, object_path: str, *values: int) -> None:
        try:
            from dbus_next import BusType
            from dbus_next.aio import MessageBus

            bus = await MessageBus(bus_type=BusType.SESSION).connect()
            try:
                node = await bus.introspect(APPLICATION_BUS_NAME, DEVICE_MANAGER_OBJECT_PATH)
                proxy = bus.get_proxy_object(
                    APPLICATION_BUS_NAME, DEVICE_MANAGER_OBJECT_PATH, node
                )
                interface = proxy.get_interface(DEVICE_MANAGER_INTERFACE)
                await getattr(interface, f"call_{method_name}")(
                    object_path, *values
                )
            finally:
                bus.disconnect()
        except Exception as error:
            raise ApplicationDaemonError(
                "open-synapse could not apply the performance setting. Refresh the "
                "device and verify that the daemon is running."
            ) from error

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="open-synapse", description="open-synapse configuration application")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("daemon", help="run the background service in the foreground")
    commands.add_parser("gui", help="launch the device overview")
    commands.add_parser("devices", help="print the daemon's device snapshot as JSON")
    commands.add_parser("speaker-keepalive", help="keep the Leviathan speaker awake with an inaudible tone")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run a Phase 1 command."""

    arguments = _parser().parse_args(argv)
    if arguments.command == "daemon":
        from .daemon import main as daemon_main

        return daemon_main()
    if arguments.command == "gui":
        from .gui import main as gui_main

        return gui_main(provider=ApplicationDBusDeviceProvider())
    if arguments.command == "speaker-keepalive":
        from .keepalive import main as keepalive_main

        return keepalive_main()

    try:
        snapshots = asyncio.run(ApplicationDBusDeviceProvider().list_devices())
    except ApplicationDaemonError as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(snapshots, indent=2, sort_keys=True))
    return 0


__all__ = ["ApplicationDaemonError", "ApplicationDBusDeviceProvider", "main"]
