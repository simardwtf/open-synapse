"""Behavioral coverage for the daemon's discovery-to-IPC adapter."""

from __future__ import annotations

import unittest

from openrazer_synapse.daemon import OpenRazerDeviceProvider
from openrazer_synapse.openrazer import DiscoveredDevice


class _Watcher:
    def __init__(self, devices: tuple[DiscoveredDevice, ...]) -> None:
        self.current_devices = devices
        self.polls = 0

    async def poll(self) -> tuple[object, ...]:
        self.polls += 1
        return ()


class _PowerReader:
    async def get_power_state(self, object_path: str) -> tuple[float | None, bool | None]:
        if object_path.endswith("mouse"):
            return 87.5, True
        return None, None


class DaemonDeviceProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_publishes_complete_identity_and_available_battery_state(self) -> None:
        device = DiscoveredDevice(
            object_path="/org/razer/device/mouse",
            name="Razer Naga V2 Pro",
            usb_vid=0x1532,
            usb_pid=0x00A8,
            serial="serial",
            firmware="v1.2.3",
            capabilities=frozenset({"battery", "charging", "dpi"}),
        )
        watcher = _Watcher((device,))

        snapshots = await OpenRazerDeviceProvider(watcher, _PowerReader()).list_devices()

        self.assertEqual(watcher.polls, 1)
        self.assertEqual(
            snapshots,
            (
                {
                    "path": "/org/razer/device/mouse",
                    "name": "Razer Naga V2 Pro",
                    "vid": 0x1532,
                    "pid": 0x00A8,
                    "serial": "serial",
                    "firmware": "v1.2.3",
                    "capabilities": ["battery", "charging", "dpi"],
                    "battery_percent": 87.5,
                    "is_charging": True,
                },
            ),
        )

    async def test_withholds_incomplete_upstream_device_until_next_poll(self) -> None:
        partial = DiscoveredDevice(
            object_path="/org/razer/device/partial",
            name="Razer device",
            usb_vid=0x1532,
            usb_pid=1,
            serial=None,
            firmware="v1",
        )

        snapshots = await OpenRazerDeviceProvider(_Watcher((partial,)), object()).list_devices()

        self.assertEqual(snapshots, ())


if __name__ == "__main__":
    unittest.main()
