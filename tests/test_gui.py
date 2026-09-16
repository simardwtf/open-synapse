
"""Pure GUI state coverage for the optional OpenRazer Qt view."""

from __future__ import annotations

import unittest

from openrazer_synapse.gui import _ImportSourcesState, device_page_state


class DevicePageStateTests(unittest.TestCase):
    def test_unadvertised_features_do_not_create_pages_or_controls(self) -> None:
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
                "dpi_x": 1_600,
                "dpi_y": 1_800,
                "max_dpi": 30_000,
                "dpi_stages": ((400, 400),),
                "poll_rate": 1_000,
                "supported_poll_rates": (125, 500, 1_000),
            }
        )

        self.assertFalse(state.has_performance)
        self.assertIsNone(state.performance)
        self.assertIsNone(state.battery)
        self.assertEqual(state.sections, ())

    def test_dpi_capability_shows_performance_without_unadvertised_controls(
        self,
    ) -> None:
        state = device_page_state(
            {
                "path": "/org/razer/device/00002",
                "name": "Razer Basilisk V3",
                "device_type": "mouse",
                "capabilities": ("dpi",),
                "dpi_x": 1_600,
                "dpi_y": 1_800,
                "max_dpi": 30_000,
                "dpi_stages": ((400, 400), (1_600, 1_800)),
                "poll_rate": 1_000,
                "supported_poll_rates": (125, 500, 1_000),
            }
        )

        self.assertTrue(state.has_performance)
        self.assertEqual(state.category, "Mouse")
        self.assertIsNotNone(state.performance)
        assert state.performance is not None
        self.assertIsNotNone(state.performance.dpi)
        self.assertIsNone(state.performance.polling_rate)
        self.assertEqual(state.sections, ())

    def test_performance_state_preserves_current_values_and_advertised_presets(
        self,
    ) -> None:
        state = device_page_state(
            {
                "path": "/org/razer/device/00003",
                "name": "Razer Naga V2 Pro",
                "model": "Razer Naga V2 Pro Wireless",
                "device_type": "mouse",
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
                "dpi_x": 1_600,
                "dpi_y": 1_800,
                "max_dpi": 30_000,
                "dpi_stages": ((400, 400), (1_600, 1_800), (3_200, 3_200)),
                "poll_rate": 1_000,
                "supported_poll_rates": (125, 500, 1_000),
            }
        )

        self.assertTrue(state.has_performance)
        self.assertEqual(state.status, "72% battery")
        self.assertEqual(state.battery.percent if state.battery else None, 72)
        self.assertFalse(state.battery.is_charging if state.battery else True)
        self.assertEqual([section.title for section in state.sections], ["Lighting"])
        self.assertEqual(
            [(detail.label, detail.value) for detail in state.identity],
            [
                ("Model", "Razer Naga V2 Pro Wireless"),
                ("Vendor ID", "0x1532"),
                ("PID", "0x00A5"),
                ("Firmware", "v1.0.8"),
                ("Serial", "NAGA-42"),
                ("Device path", "/org/razer/device/00003"),
            ],
        )
        self.assertIsNotNone(state.performance)
        assert state.performance is not None
        self.assertEqual(
            (
                state.performance.dpi.dpi_x,
                state.performance.dpi.dpi_y,
                state.performance.dpi.max_dpi,
                state.performance.dpi.stages,
            )
            if state.performance.dpi is not None
            else None,
            (1_600, 1_800, 30_000, ((400, 400), (1_600, 1_800), (3_200, 3_200))),
        )
        self.assertEqual(
            (
                state.performance.polling_rate.poll_rate,
                state.performance.polling_rate.supported_rates,
            )
            if state.performance.polling_rate is not None
            else None,
            (1_000, (125, 500, 1_000)),
        )



class ImportSourcesStateTests(unittest.TestCase):
    def test_add_normalizes_paths_and_ignores_duplicates(self) -> None:
        state = _ImportSourcesState().add(
            (
                "/tmp/synapse/exports//profile/",
                "/tmp/synapse/exports/./profile",
                " /tmp/synapse/local-data/ ",
            )
        )

        self.assertEqual(
            state.sources,
            ("/tmp/synapse/exports/profile", "/tmp/synapse/local-data"),
        )

    def test_remove_normalizes_paths_without_affecting_other_sources(self) -> None:
        state = _ImportSourcesState().add(
            ("/tmp/synapse/exports/profile", "/tmp/synapse/local-data")
        )

        remaining = state.remove(("/tmp/synapse/exports/./profile",))

        self.assertEqual(remaining.sources, ("/tmp/synapse/local-data",))

if __name__ == "__main__":
    unittest.main()