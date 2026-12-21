"""Every OpenRazer-supported model must classify and expose the right tabs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import unittest

from open_synapse.gui.state import TAB_CUSTOMIZE, TAB_INFO, TAB_LIGHTING, device_kind, device_page_state
from open_synapse.lighting import derive_capabilities
from open_synapse.openrazer import discover_devices

FIXTURE = Path(__file__).parent / "fixtures" / "openrazer_devices.json"
DEVICES = json.loads(FIXTURE.read_text(encoding="utf-8"))



def _entry(name: str, pid: int | None = None) -> dict:
    """The one fixture entry with this name (and pid, for names shared by several models)."""

    found = [e for e in DEVICES if e["name"] == name and pid in (None, e["pid"])]
    if len(found) != 1:
        raise LookupError(f"{name!r} pid={pid}: {len(found)} fixture entries")
    return found[0]


def _is_laptop(entry: dict) -> bool:
    name = entry["name"].lower()
    return entry["device_type"] == "keyboard" and ("blade" in name or "book" in name)


# Models whose name carries no usable hint; only the OpenRazer device type
# classifies them (the snapshot carries it through).
NAME_HINT_OUTLIERS = {
    "Razer Abyssus",
    "Razer Pro Click V2 accessed via the Mouse Dock Pro",
    "Razer Mouse Bungee V3 Chroma",
}


def _is_outlier(entry: dict) -> bool:
    return entry["name"] in NAME_HINT_OUTLIERS


PREFIX = "razer.device.lighting."
ZONES = (("logo", "Logo"), ("scroll", "Scroll"), ("left", "Left"), ("right", "Right"), ("backlight", "Backlight"))


def _methods(entry: dict) -> dict[str, frozenset[str]]:
    return {PREFIX + name: frozenset(found) for name, found in entry["zone_methods"].items()}


def _matrix(entry: dict) -> tuple[int, int] | None:
    chroma = entry["zone_methods"].get("chroma", ())
    return (6, 22) if {"setKeyRow", "setCustom"} <= set(chroma) else None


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
        return _methods(self.entry)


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
        self.assertEqual(len(DEVICES), 297)
        keys = [(e["name"], e["pid"]) for e in DEVICES]
        self.assertEqual(len(keys), len(set(keys)))
        for entry in DEVICES:
            self.assertNotRegex(entry["name"], r"Class for|Base class")
            self.assertIsNotNone(entry["device_type"])
        for entry in DEVICES:
            self.assertLessEqual(
                {"name", "device_type", "vid", "pid", "interfaces"}, set(entry)
            )
            self.assertLessEqual(set(entry), {"name", "device_type", "vid", "pid", "interfaces", "zone_methods"})

    def test_every_device_has_info_tab(self) -> None:
        for entry in DEVICES:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                self.assertIn(TAB_INFO, _tabs(entry))

    def test_zone_devices_get_lighting_only_with_a_usable_zone(self) -> None:
        for entry in DEVICES:
            with self.subTest(device=entry["name"], pid=entry["pid"]):
                derived = derive_capabilities(_methods(entry), _matrix(entry))
                has_tab = TAB_LIGHTING in _tabs(entry)
                zone_static = any(
                    f"set{zone}Static" in entry["zone_methods"].get(short, ())
                    for short, zone in ZONES
                )
                if zone_static:
                    self.assertTrue(has_tab)
                    self.assertTrue(derived.effects)
                if has_tab and _matrix(entry) is None:
                    self.assertTrue(derived.effects)
                if derived.effects == ("none",):
                    # Allowed only when no zone offers anything else (Orbweaver: chroma setNone).
                    self.assertEqual(entry["zone_methods"].keys() & {n for n, _ in ZONES}, set())

    def test_toggle_only_zones_do_not_get_a_tab(self) -> None:
        for name in ("Razer Naga", "Razer Naga 2012", "Razer Naga 2014", "Razer DeathAdder 3.5G"):
            entry = _entry(name)
            with self.subTest(device=name):
                self.assertNotIn(TAB_LIGHTING, _tabs(entry))

    def test_pinned_offered_effects(self) -> None:
        full = (
            "static", "spectrum", "breathing_single", "breathing_dual", "breathing_random",
            "reactive", "none",
        )
        pinned = {
            "Razer Mamba Chroma (Wired)": (
                ("static", "spectrum", "wave", "breathing_single", "breathing_dual",
                 "breathing_random", "reactive", "none"), "Backlight", []),
            "Razer Orochi (Wired)": (full, "Backlight", []),
            "Razer Naga Epic Chroma (Wired)": (
                ("static", "spectrum", "breathing_single", "none"), "Scroll", ["Backlight"]),
            "Razer Naga Chroma": (full, "Logo", ["Scroll", "Backlight"]),
            "Razer Abyssus V2": (
                ("static", "spectrum", "breathing_single", "none"), "Logo", ["Scroll"]),
            # Hardware-tested devices: their effects and zones must not drift.
            "Razer BlackWidow V4 Pro": (
                ("static", "spectrum", "wave", "breathing_single", "breathing_dual",
                 "breathing_random", "reactive", "starlight_single", "starlight_dual",
                 "starlight_random", "ripple", "ripple_random", "none"), "", []),
            "Razer Naga V2 Pro (Wired)": (full, "", ["Logo"]),
            "Razer Mouse Dock Pro": (
                ("static", "spectrum", "wave", "breathing_single", "breathing_dual",
                 "breathing_random", "none"), "", []),
        }
        for name, (effects, primary, zones) in pinned.items():
            entry = _entry(name)
            with self.subTest(device=name):
                derived = derive_capabilities(_methods(entry), _matrix(entry))
                self.assertEqual(derived.effects, effects)
                self.assertEqual(derived.primary.zone if derived.primary else None, primary)
                self.assertEqual([z.zone for z in derived.zones], zones)

    def test_blade_15_2018_is_keyboard(self) -> None:
        entry = _entry("Razer Blade 15 (2018)")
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
