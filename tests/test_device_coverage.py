"""Every OpenRazer-supported model must classify and expose the right tabs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import unittest

from open_synapse.gui.state import TAB_CUSTOMIZE, TAB_INFO, TAB_LIGHTING, device_kind, device_page_state
from open_synapse.openrazer import discover_devices

FIXTURE = Path(__file__).parent / "fixtures" / "openrazer_devices.json"
DEVICES = json.loads(FIXTURE.read_text(encoding="utf-8"))



def _is_laptop(entry: dict) -> bool:
    name = entry["name"].lower()
    return entry["device_type"] == "keyboard" and ("blade" in name or "book" in name)


# Models whose name carries no usable hint; only the OpenRazer device type
# classifies them (Task 2 passes it through the snapshot).
NAME_HINT_OUTLIERS = {
    "Razer Abyssus",
    "Razer Pro Click V2 accessed via the Mouse Dock Pro",
    "Razer Mouse Bungee V3 Chroma",
}


def _is_outlier(entry: dict) -> bool:
    return entry["name"] in NAME_HINT_OUTLIERS


class _FixtureTransport:
    """Introspection-only transport replaying one fixture entry."""

    def __init__(self, entry: dict) -> None:
        self.entry = entry

    async def list_device_paths(self) -> list[str]:
        return ["/org/razer/device/test"]

    async def get_interface_names(self, object_path: str) -> frozenset[str]:
        return frozenset(self.entry["interfaces"])

    async def call_misc(self, object_path: str, method: str) -> object:
        raise RuntimeError("not replayed")

    async def get_interface_methods(self, object_path: str) -> dict[str, frozenset[str]]:
        return {"razer.device.lighting.backlight": frozenset(self.entry.get("backlight_methods", ()))}


def _capabilities(entry: dict) -> list[str]:
    (device,) = asyncio.run(discover_devices(_FixtureTransport(entry)))
    return sorted(device.capabilities)


def _mapping(entry: dict) -> dict:
    capabilities = _capabilities(entry)
    return {
        "path": "/org/razer/device/test",
        "name": entry["name"],
        "vid": entry["vid"],
        "pid": entry["pid"],
        "capabilities": capabilities,
        "device_type": entry["device_type"],
    }


def _kind(entry: dict) -> str:
    mapping = _mapping(entry)
    return device_kind(mapping, mapping["capabilities"])


def _tabs(entry: dict) -> tuple[str, ...]:
    return device_page_state(_mapping(entry)).tabs


class DeviceCoverageTests(unittest.TestCase):
    def _of_type(self, *types: str) -> list[dict]:
        return [e for e in DEVICES if e["device_type"] in types]

    def test_fixture_is_complete_and_serial_free(self) -> None:
        self.assertEqual(len(DEVICES), 298)
        for entry in DEVICES:
            self.assertLessEqual(
                {"name", "device_type", "vid", "pid", "interfaces"}, set(entry)
            )
            self.assertLessEqual(set(entry), {"name", "device_type", "vid", "pid", "interfaces", "backlight_methods"})
            self.assertNotIn("serial", entry)

    def test_every_device_has_info_tab(self) -> None:
        for entry in DEVICES:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertIn(TAB_INFO, _tabs(entry))

    def test_backlight_devices_get_lighting_only_with_static(self) -> None:
        backlit = [e for e in DEVICES if "razer.device.lighting.backlight" in e["interfaces"]]
        with_static = [e for e in backlit if "setBacklightStatic" in e["backlight_methods"]]
        toggle_only = [e for e in backlit if "setBacklightStatic" not in e["backlight_methods"]]
        self.assertEqual((len(backlit), len(with_static), len(toggle_only)), (12, 9, 3))
        for entry in with_static:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertIn(TAB_LIGHTING, _tabs(entry))
        for entry in toggle_only:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertEqual(
                    entry["backlight_methods"], ["setBacklightNone", "setBacklightOn"]
                )
                self.assertNotIn(TAB_LIGHTING, _tabs(entry))

    def test_blade_15_2018_is_keyboard(self) -> None:
        entry = next(e for e in DEVICES if e["name"] == "Razer Blade 15 (2018)")
        self.assertEqual(_kind(entry), "keyboard")

    def test_desktop_keyboards_are_keyboards(self) -> None:
        for entry in self._of_type("keyboard"):
            if _is_laptop(entry):
                continue
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertEqual(_kind(entry), "keyboard")
                self.assertIn(TAB_CUSTOMIZE, _tabs(entry))

    def test_mice_are_mice(self) -> None:
        for entry in self._of_type("mouse"):
            if _is_outlier(entry):
                continue
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertEqual(_kind(entry), "mouse")
                self.assertIn(TAB_CUSTOMIZE, _tabs(entry))

    def test_keypads_are_keypads_with_customize(self) -> None:
        keypads = self._of_type("keypad")
        self.assertTrue(keypads)
        for entry in keypads:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertEqual(_kind(entry), "keypad")
                self.assertIn(TAB_CUSTOMIZE, _tabs(entry))

    def test_passive_devices_have_no_customize_tab(self) -> None:
        for entry in self._of_type("mousemat", "headset", "accessory"):
            if _is_outlier(entry):
                continue
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertNotIn(TAB_CUSTOMIZE, _tabs(entry))
                self.assertIn(TAB_INFO, _tabs(entry))

    def test_laptop_keyboards_are_keyboards(self) -> None:
        laptops = [e for e in self._of_type("keyboard") if _is_laptop(e)]
        self.assertEqual(len(laptops), 49)
        for entry in laptops:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertEqual(_kind(entry), "keyboard")
                self.assertIn(TAB_CUSTOMIZE, _tabs(entry))

    def test_name_hint_outliers_classify_by_device_type(self) -> None:
        outliers = [e for e in DEVICES if _is_outlier(e)]
        self.assertEqual(len(outliers), 3)
        for entry in outliers:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                if entry["device_type"] == "mouse":
                    self.assertEqual(_kind(entry), "mouse")
                else:
                    self.assertNotIn(TAB_CUSTOMIZE, _tabs(entry))


if __name__ == "__main__":
    unittest.main()
