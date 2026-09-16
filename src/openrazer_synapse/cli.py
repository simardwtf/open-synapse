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
                "OpenRazer background service is unavailable. Start "
                "openrazer-synapse.service with systemctl --user start "
                "openrazer-synapse.service."
            ) from error
        finally:
            bus.disconnect()

        try:
            decoded = json.loads(payload)
        except json.JSONDecodeError as error:
            raise ApplicationDaemonError("OpenRazer daemon returned malformed device data.") from error
        if not isinstance(decoded, list) or not all(isinstance(item, Mapping) for item in decoded):
            raise ApplicationDaemonError("OpenRazer daemon returned an invalid device snapshot.")
        return tuple(dict(item) for item in decoded)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="openrazer-synapse", description="OpenRazer configuration application")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("daemon", help="run the background service in the foreground")
    commands.add_parser("gui", help="launch the device overview")
    commands.add_parser("devices", help="print the daemon's device snapshot as JSON")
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

    try:
        snapshots = asyncio.run(ApplicationDBusDeviceProvider().list_devices())
    except ApplicationDaemonError as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(snapshots, indent=2, sort_keys=True))
    return 0


__all__ = ["ApplicationDaemonError", "ApplicationDBusDeviceProvider", "main"]
