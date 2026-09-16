
"""Pure page-state coverage for the optional OpenRazer Qt view."""

from __future__ import annotations

import unittest

from openrazer_synapse.gui import device_page_state


class DevicePageStateTests(unittest.TestCase):
    def test_unsupported_control_sections_are_omitted(self) -> None:
        state = device_page_state(
            {
                "path": "/org/razer/device/00001",
                "name": "Razer Naga Pro",
                "vid": 0x1532,
                "pid": 0x0078,
                "serial": "SN123",
                "firmware": "1.2.3",
                "capabilities": (),
                "battery_percent": 80,
                "is_charging": True,
            }
        )

        self.assertEqual(state.sections, ())
        self.assertIsNone(state.battery)

    def test_naga_capabilities_expose_status_and_read_only_sections(self) -> None:
        state = device_page_state(
            {
                "path": "/org/razer/device/00002",
                "name": "Razer Naga V2 Pro",
                "vid": 0x1532,
                "pid": 0x00A5,
                "serial": "NAGA-42",
                "firmware": "v1.0.8",
                "capabilities": (
                    "battery",
                    "charging",
                    "dpi",
                    "polling_rate",
                    "hardware_lighting",
                ),
                "battery_percent": 72,
                "is_charging": False,
            }
        )

        self.assertEqual(state.battery.percent if state.battery else None, 72)
        self.assertFalse(state.battery.is_charging if state.battery else True)
        self.assertEqual(
            [section.title for section in state.sections],
            ["DPI", "Polling rate", "Lighting"],
        )
        self.assertEqual(
            [(detail.label, detail.value) for detail in state.identity],
            [
                ("Model", "Razer Naga V2 Pro"),
                ("Vendor ID", "0x1532"),
                ("PID", "0x00A5"),
                ("Firmware", "v1.0.8"),
                ("Serial", "NAGA-42"),
                ("Device path", "/org/razer/device/00002"),
            ],
        )


if __name__ == "__main__":
    unittest.main()