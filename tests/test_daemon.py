"""Behavioral coverage for the daemon's discovery-to-IPC adapter."""

from __future__ import annotations

import unittest

from open_synapse.daemon import OpenRazerDeviceProvider, resolve_input_path
from open_synapse.openrazer import DiscoveredDevice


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

    async def _exported(self, device_type: str | None) -> dict[str, object]:
        device = DiscoveredDevice(
            object_path="/org/razer/device/mouse",
            name="Razer Naga V2 Pro",
            usb_vid=0x1532,
            usb_pid=0x00A8,
            serial="serial",
            firmware="v1.2.3",
            device_type=device_type,
        )
        snapshots = await OpenRazerDeviceProvider(_Watcher((device,)), object()).list_devices()
        return dict(snapshots[0])

    async def test_exports_device_type_when_present(self) -> None:
        self.assertEqual((await self._exported("mouse"))["device_type"], "mouse")
        self.assertEqual((await self._exported("  keypad "))["device_type"], "keypad")

    async def test_omits_device_type_when_missing_or_blank(self) -> None:
        for value in (None, "", "  "):
            with self.subTest(value=value):
                self.assertNotIn("device_type", await self._exported(value))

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


class ResolveInputPathTests(unittest.TestCase):
    @staticmethod
    def _device(path: str, device_type: str, pid: int = 0x00A4) -> DiscoveredDevice:
        return DiscoveredDevice(
            object_path=path, name=path, usb_vid=0x1532, usb_pid=pid, device_type=device_type
        )

    def test_docked_mouse_wins_over_dock_in_either_order(self) -> None:
        dock = self._device("/org/razer/device/A_DOCK", "accessory")
        mouse = self._device("/org/razer/device/Z_MOUSE", "mouse")

        for devices in ((dock, mouse), (mouse, dock)):
            self.assertEqual(
                resolve_input_path(devices, "1532:00a4"), "/org/razer/device/Z_MOUSE"
            )

    def test_falls_back_to_the_only_match_and_none_for_unknown_ids(self) -> None:
        dock = self._device("/org/razer/device/DOCK", "accessory")

        self.assertEqual(resolve_input_path((dock,), "1532:00a4"), "/org/razer/device/DOCK")
        self.assertIsNone(resolve_input_path((dock,), "1532:028d"))


if __name__ == "__main__":
    unittest.main()
