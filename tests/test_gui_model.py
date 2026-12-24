"""Pure model coverage: layouts, lighting payloads, summaries and client parsing."""

from __future__ import annotations

import asyncio
import json
import unittest

from open_synapse.client import ClientError, FakeClient, parse_engine_status, parse_lighting, parse_profile_state
from open_synapse.gui import device_page_state
from open_synapse.gui.layouts import (
    KEYBOARD_KEYS,
    describe_action,
    extra_led_cells,
    keyboard_layout,
    keypad_layout,
    lightable_cells,
    mouse_layout,
    split_extras,
)
from open_synapse.gui.lighting_model import (
    available_cards,
    hardware_effect,
    per_key_cells,
    per_key_effect,
    slider_to_speed,
    speed_to_slider,
)


class DeviceTypeKindTests(unittest.TestCase):
    def _kind(self, name: str, device_type: object = None) -> str:
        from open_synapse.gui.state import device_kind

        device: dict[str, object] = {"name": name}
        if device_type is not None:
            device["device_type"] = device_type
        return device_kind(device, ())

    def test_is_laptop_matches_blade_and_book_names_only(self) -> None:
        from open_synapse.gui.state import is_laptop

        for name, expected in (
            ("Razer Blade 15 (2018)", True),
            ("Razer Book (2020)", True),
            ("Razer Blade Stealth (Late 2016)", True),
            ("razer blade pro", True),
            ("Razer BlackWidow V4 Pro", False),
            ("Razer Bladeless Mouse", False),
            ("Razer Bookworm", False),
            ("Razer Huntsman Blade Edition", False),
            ("", False),
        ):
            with self.subTest(name=name):
                self.assertEqual(is_laptop(name), expected)

    def test_device_type_is_normalised_and_wins_over_unhinted_name(self) -> None:
        self.assertEqual(self._kind("Razer Blade 15", " Keyboard "), "keyboard")
        self.assertEqual(self._kind("Razer Tartarus", "keypad"), "keypad")
        self.assertEqual(self._kind("Razer Firefly", "mousemat"), "mousemat")
        self.assertEqual(self._kind("Razer Kraken", "headset"), "headset")
        self.assertEqual(self._kind("Razer Base", "accessory"), "accessory")

    def test_unknown_type_falls_back_to_name_hints(self) -> None:
        self.assertEqual(self._kind("Razer Naga V2 Pro", "gizmo"), "mouse")
        self.assertEqual(self._kind("Razer Naga V2 Pro", "  "), "mouse")

    def test_hardware_tested_devices_keep_their_kind_with_openrazer_types(self) -> None:
        cases = {
            "Razer BlackWidow V4 Pro": ("keyboard", "keyboard"),
            "Razer Naga V2 Pro (Docked)": ("mouse", "mouse"),
            "Razer Mouse Dock Pro": ("accessory", "dock"),
            "Razer Leviathan V2 X": ("accessory", "speaker"),
            "Razer Kiyo Pro": ("accessory", "webcam"),
        }
        for name, (device_type, kind) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self._kind(name, device_type), kind)


class KeyboardLayoutTests(unittest.TestCase):
    def test_matrix_cells_follow_openrazer_key_mapping(self) -> None:
        cells = {key.code: key.matrix for key in KEYBOARD_KEYS if key.code}
        self.assertEqual(cells["KEY_ESC"], (0, 1))
        self.assertEqual(cells["KEY_F1"], (0, 3))
        self.assertEqual(cells["KEY_GRAVE"], (1, 1))
        self.assertEqual(cells["KEY_Q"], (2, 2))
        self.assertEqual(cells["KEY_ENTER"], (3, 14))
        self.assertEqual(cells["KEY_SPACE"], (5, 7))
        self.assertEqual(cells["KEY_KPENTER"], (4, 21))
        self.assertEqual(cells["KEY_F13"], (5, 0))  # M1 is at the bottom
        self.assertIsNone(cells["KEY_MUTE"])

    def test_matrix_cells_are_unique_and_inside_the_key_rows(self) -> None:
        matrix = [key.matrix for key in KEYBOARD_KEYS if key.matrix is not None]
        self.assertEqual(len(matrix), len(set(matrix)))
        self.assertTrue(all(0 <= row < 6 and 0 <= col < 23 for row, col in matrix))

    def test_extra_leds_cover_underglow_rows(self) -> None:
        extras = extra_led_cells(8, 23)
        self.assertIn(("LOGO", (0, 20)), extras)
        self.assertEqual(sum(1 for _label, cell in extras if cell[0] >= 6), 46)
        self.assertIn((7, 22), lightable_cells(8, 23))
        self.assertNotIn((7, 22), lightable_cells(6, 22))

    def test_unknown_triggers_go_to_extra_cluster(self) -> None:
        _keys, extras = keyboard_layout(["KEY_A", "KEY_F13", "KEY_MACRO1", "KEY_VOLUMEUP"])
        self.assertEqual(extras, ("KEY_MACRO1", "KEY_VOLUMEUP"))
        _top, _grid, mouse_extras = mouse_layout(["BTN_LEFT", "KEY_1", "BTN_TASK"])
        self.assertEqual(mouse_extras, ("BTN_TASK",))

    def test_keypad_layout_is_a_stable_non_overlapping_grid(self) -> None:
        codes = [f"KEY_{n}" for n in "1234567890"] + [f"KEY_F{n}" for n in range(1, 11)]
        keys, extras = keypad_layout(list(reversed(codes)))
        self.assertEqual(len(keys), 20)
        self.assertEqual(extras, ())
        self.assertLessEqual(len({key.x for key in keys}), 5)
        cells = {(key.x, key.y) for key in keys}
        self.assertEqual(len(cells), 20)
        self.assertEqual([key.code for key in keys], [key.code for key in keypad_layout(codes)[0]])
        self.assertEqual(keys[0].label, "1")

    def test_keypad_arrows_do_not_share_labels_with_mouse_buttons(self) -> None:
        keys, _extras = keypad_layout(["KEY_LEFT", "BTN_LEFT", "KEY_RIGHT", "BTN_RIGHT", "KEY_UP"])
        labels = [key.label for key in keys]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertIn("ARROW LEFT", labels)

    def test_keypad_with_a_full_key_bitmap_draws_the_keys_keypads_carry(self) -> None:
        try:
            from evdev import ecodes

            names = sorted(
                {name for name, code in ecodes.ecodes.items() if name.startswith("KEY_") and 1 <= code <= 248}
            )
        except ImportError:
            names = (
                [f"KEY_{c}" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890"]
                + [f"KEY_F{n}" for n in range(1, 25)]
                + ["KEY_ESC", "KEY_TAB", "KEY_CAPSLOCK", "KEY_SPACE", "KEY_ENTER", "KEY_BACKSPACE",
                   "KEY_LEFTSHIFT", "KEY_RIGHTSHIFT", "KEY_LEFTALT", "KEY_RIGHTALT", "KEY_LEFTCTRL",
                   "KEY_UP", "KEY_DOWN", "KEY_LEFT", "KEY_RIGHT", "KEY_HOME", "KEY_END", "KEY_INSERT"]
                + [f"KEY_KP{n}" for n in range(10)]
            )
        self.assertGreater(len(names), 100)
        keys, extras = keypad_layout(names + ["BTN_LEFT", "BTN_RIGHT"])
        self.assertEqual(
            [key.code for key in keys],
            ["KEY_1", "KEY_2", "KEY_3", "KEY_4", "KEY_5", "KEY_TAB", "KEY_Q", "KEY_W", "KEY_E", "KEY_R",
             "KEY_CAPSLOCK", "KEY_A", "KEY_S", "KEY_D", "KEY_F", "KEY_LEFTSHIFT", "KEY_Z", "KEY_X", "KEY_C",
             "KEY_SPACE", "KEY_LEFTALT", "KEY_UP", "KEY_LEFT", "KEY_DOWN", "KEY_RIGHT",
             "KEY_B", "KEY_G", "KEY_H", "KEY_I", "KEY_J"],
        )
        self.assertIn("KEY_RIGHTSHIFT", extras)
        self.assertNotIn("KEY_TAB", extras)

    def test_keypad_layout_small_modifiers_and_empty(self) -> None:
        keys, _extras = keypad_layout(["KEY_A", "BTN_LEFT", "KEY_TAB"])
        self.assertEqual([key.label for key in keys], ["TAB", "A", "LEFT"])
        keys, extras = keypad_layout(["KEY_A", "KEY_LEFTSHIFT", "KEY_RIGHTMETA", "KEY_KATAKANA"])
        self.assertEqual([key.code for key in keys], ["KEY_A", "KEY_LEFTSHIFT"])
        self.assertEqual(extras, ("KEY_RIGHTMETA", "KEY_KATAKANA"))
        self.assertEqual(keypad_layout([]), ((), ()))
        wide, rest = keypad_layout([f"KEY_F{n}" for n in range(1, 25)] + list("KEY_" + c for c in "ABCDEFGH"))
        self.assertEqual(len(wide), 30)
        self.assertEqual(len(rest), 2)

    def test_extra_chips_are_curated_from_the_advertised_bitmap(self) -> None:
        extras = ("KEY_F13", "KEY_MACRO1", "BTN_SIDE", "KEY_KATAKANA", "KEY_VOLUMEUP")
        self.assertEqual(
            split_extras(extras),
            (("KEY_F13", "KEY_MACRO1", "BTN_SIDE", "KEY_VOLUMEUP"), ("KEY_KATAKANA",)),
        )
        self.assertEqual(
            split_extras(extras, buttons_only=True),
            (("BTN_SIDE",), ("KEY_F13", "KEY_MACRO1", "KEY_KATAKANA", "KEY_VOLUMEUP")),
        )


class LightingModelTests(unittest.TestCase):
    def info(self, effect_id: str, colors: int = 0, speed: bool = False, direction: bool = False) -> object:
        return parse_lighting(
            json.dumps(
                {
                    "device_path": "/d",
                    "effects": [{"id": effect_id, "label": effect_id, "colors": colors, "speed": speed, "direction": direction}],
                    "brightness": None,
                    "effect": None,
                    "matrix": None,
                    "per_key": False,
                }
            )
        ).effects[0]

    def test_hardware_payload_nulls_unused_fields(self) -> None:
        wave = hardware_effect(self.info("wave", direction=True), primary=(1, 2, 3), secondary=(4, 5, 6), speed=None, direction="left")
        self.assertEqual(
            wave,
            {"type": "hardware", "effect": "wave", "color": None, "secondary_color": None, "speed": None, "direction": "left"},
        )
        dual = hardware_effect(self.info("starlight_dual", 2, speed=True), primary=(1, 2, 3), secondary=(4, 5, 6), speed=1, direction="left")
        self.assertEqual(dual["secondary_color"], {"red": 4, "green": 5, "blue": 6})
        self.assertEqual(dual["speed"], 1)
        self.assertIsNone(dual["direction"])

    def test_speed_slider_is_inverted_native_speed(self) -> None:
        self.assertEqual(slider_to_speed("reactive", 4), 1)
        self.assertEqual(slider_to_speed("reactive", 1), 4)
        self.assertEqual(slider_to_speed("starlight_single", 3), 1)
        self.assertEqual(speed_to_slider("starlight_random", None), 2)

    def test_per_key_round_trip_sorted(self) -> None:
        payload = per_key_effect({(2, 3): (9, 9, 9), (0, 1): (1, 1, 1)}, None)
        self.assertEqual([(cell["row"], cell["col"]) for cell in payload["cells"]], [(0, 1), (2, 3)])
        cells, background = per_key_cells(payload)
        self.assertEqual(cells, {(0, 1): (1, 1, 1), (2, 3): (9, 9, 9)})
        self.assertIsNone(background)

    def test_cards_only_for_advertised_effects(self) -> None:
        info = parse_lighting(
            json.dumps(
                {
                    "device_path": "/d",
                    "effects": [
                        {"id": "static", "label": "Static", "colors": 1, "speed": False, "direction": False},
                        {"id": "breathing_random", "label": "B", "colors": 0, "speed": False, "direction": False},
                    ],
                    "brightness": 10,
                    "effect": None,
                    "matrix": {"rows": 1, "cols": 3},
                    "per_key": True,
                }
            )
        )
        cards = available_cards(info.effects)
        self.assertEqual([card.key for card in cards], ["static", "breathing"])
        self.assertEqual(cards[1].variants, (("breathing_random", "RANDOM"),))
        self.assertEqual(info.matrix, (1, 3))


class SummaryTests(unittest.TestCase):
    def test_actions_are_described(self) -> None:
        self.assertEqual(describe_action({"type": "key", "keys": ["KEY_LEFTCTRL", "KEY_C"]}), "Ctrl + C")
        self.assertEqual(describe_action({"type": "macro", "macro_id": "m", "mode": "once"}, {"m": "Combo"}), "Macro: Combo")
        self.assertEqual(describe_action({"type": "layer", "layer_id": "hypershift", "mode": "hold"}), "Hypershift")
        self.assertEqual(describe_action({"type": "launch", "argv": ["/usr/bin/firefox", "-p"]}), "Launch: firefox")
        self.assertEqual(describe_action({"type": "mouse_button", "button": "back"}), "Mouse Back")

    def test_dock_is_not_classified_as_mouse(self) -> None:
        state = device_page_state({"name": "Razer Mouse Dock Pro", "path": "/d", "capabilities": ["brightness"]})
        self.assertEqual(state.kind, "dock")
        self.assertEqual(state.tabs, ("LIGHTING", "INFO"))


class ClientParsingTests(unittest.TestCase):
    def test_malformed_payloads_raise_client_error(self) -> None:
        with self.assertRaises(ClientError):
            parse_lighting("not json")
        with self.assertRaises(ClientError):
            parse_lighting(json.dumps({"device_path": "/d", "effects": [{"id": "x", "label": "x", "colors": 3, "speed": False, "direction": False}]}))
        with self.assertRaises(ClientError):
            parse_profile_state(json.dumps({"active_profile_id": "a", "profiles": "nope"}))

    def test_engine_status(self) -> None:
        status = parse_engine_status(
            json.dumps(
                {
                    "enabled": False,
                    "grabbed": [],
                    "recording": False,
                    "failsafe": {"chord": ["KEY_ESC"], "hold_seconds": 3},
                    "error": "failsafe triggered",
                }
            )
        )
        self.assertEqual(status.failsafe_chord, ("KEY_ESC",))
        self.assertEqual(status.error, "failsafe triggered")

    def test_fake_client_enforces_backend_rules(self) -> None:
        async def scenario() -> None:
            client = FakeClient()
            await client.delete_profile("fps")
            with self.assertRaises(ClientError):
                await client.delete_profile("default")
            with self.assertRaises(ClientError):
                await client.delete_macro("copy-paste")
            unavailable = FakeClient(available=set())
            with self.assertRaises(ClientError):
                await unavailable.get_state()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
