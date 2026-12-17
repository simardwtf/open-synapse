"""Round trips and rejections for the types added in schema version 2."""

from __future__ import annotations

import copy
import json
import unittest

from open_synapse.schema import (
    MAX_LED_CELLS,
    Binding,
    BindingLayer,
    Config,
    DelayEvent,
    DeviceAssociation,
    DeviceSettings,
    DisableAction,
    HardwareLightingEffect,
    KeyAction,
    KeyDownEvent,
    KeyUpEvent,
    LaunchAction,
    LayerAction,
    LedCell,
    Macro,
    MacroAction,
    MouseButtonAction,
    MouseDownEvent,
    MouseUpEvent,
    PerKeyLightingEffect,
    Profile,
    RgbColor,
    SchemaValidationError,
    TextAction,
    UnknownDiscriminatorError,
    UnsupportedSchemaVersionError,
    config_to_document,
    deserialize_config,
    deserialize_profile_document,
    lighting_to_document,
    parse_binding_action,
    parse_document,
    parse_lighting,
    serialize_config,
    serialize_profile_document,
)

RED = RgbColor(red=255, green=0, blue=0)
TEAL = RgbColor(red=0, green=200, blue=180)

ALL_ACTIONS = {
    "key": KeyAction(keys=("KEY_LEFTCTRL", "KEY_C")),
    "macro-once": MacroAction(macro_id="combo"),
    "macro-repeat": MacroAction(macro_id="combo", mode="repeat_while_held"),
    "macro-toggle": MacroAction(macro_id="combo", mode="toggle_repeat"),
    "disable": DisableAction(),
    "mouse": MouseButtonAction(button="forward"),
    "text": TextAction(text="gg wp\n\tsee you"),
    "launch": LaunchAction(argv=("/usr/bin/env", "firefox", "--new-window")),
    "layer-hold": LayerAction(layer_id="hypershift"),
    "layer-toggle": LayerAction(layer_id="base", mode="toggle"),
}


def make_v2_config() -> Config:
    """Build a configuration that uses every v2 type."""

    macro = Macro(
        id="combo",
        name="Combo",
        events=(
            KeyDownEvent("KEY_A"),
            MouseDownEvent("left"),
            DelayEvent(30),
            MouseUpEvent("left"),
            KeyUpEvent("KEY_A"),
        ),
    )
    keys = (
        "KEY_F1",
        "KEY_F2",
        "KEY_F3",
        "KEY_F4",
        "KEY_F5",
        "KEY_F6",
        "KEY_F7",
        "KEY_F8",
        "KEY_F9",
        "KEY_F10",
    )
    bindings = tuple(
        Binding(
            id=f"binding-{index}",
            layer_id="base" if index % 2 else "hypershift",
            trigger=f"1532:028d/{key}",
            action=action,
        )
        for index, (key, action) in enumerate(zip(keys, ALL_ACTIONS.values(), strict=True))
    )
    profile = Profile(
        id="default",
        name="Default",
        devices=(
            DeviceSettings(
                id="keyboard",
                association=DeviceAssociation(model="Razer BlackWidow V4 Pro", pid=0x028D),
                lighting=PerKeyLightingEffect(
                    background=TEAL,
                    cells=(
                        LedCell(row=0, col=1, color=RED),
                        LedCell(row=31, col=63, color=TEAL),
                    ),
                ),
                brightness=75,
            ),
            DeviceSettings(
                id="dock",
                association=DeviceAssociation(model="Razer Mouse Dock Pro", pid=0x00A4),
                lighting=HardwareLightingEffect(
                    effect="breathing_dual",
                    color=RED,
                    secondary_color=TEAL,
                    speed=2,
                    direction="right",
                ),
                brightness=0,
            ),
        ),
        layers=(
            BindingLayer(id="base", name="Base", is_base=True),
            BindingLayer(id="hypershift", name="Hypershift"),
        ),
        bindings=bindings,
    )
    second = Profile(
        id="empty",
        name="Empty",
        devices=(),
        layers=(BindingLayer(id="base", name="Base", is_base=True),),
    )
    return Config(profiles=(profile, second), macros=(macro,), active_profile_id="empty")


class V2RoundTripTests(unittest.TestCase):
    def test_every_v2_type_round_trips(self) -> None:
        configuration = make_v2_config()

        encoded = serialize_config(configuration)

        self.assertEqual(deserialize_config(encoded), configuration)
        self.assertEqual(serialize_config(deserialize_config(encoded)), encoded)

    def test_every_action_round_trips_through_its_contract_document(self) -> None:
        documents = config_to_document(make_v2_config())["profiles"][0]["bindings"]
        for (label, action), binding in zip(ALL_ACTIONS.items(), documents, strict=True):
            with self.subTest(label):
                self.assertEqual(parse_binding_action(binding["action"]), action)
        self.assertEqual(
            [binding["action"] for binding in documents],
            [
                {"type": "key", "keys": ["KEY_LEFTCTRL", "KEY_C"]},
                {"type": "macro", "macro_id": "combo", "mode": "once"},
                {"type": "macro", "macro_id": "combo", "mode": "repeat_while_held"},
                {"type": "macro", "macro_id": "combo", "mode": "toggle_repeat"},
                {"type": "disable"},
                {"type": "mouse_button", "button": "forward"},
                {"type": "text", "text": "gg wp\n\tsee you"},
                {"type": "launch", "argv": ["/usr/bin/env", "firefox", "--new-window"]},
                {"type": "layer", "layer_id": "hypershift", "mode": "hold"},
                {"type": "layer", "layer_id": "base", "mode": "toggle"},
            ],
        )

    def test_lighting_documents_match_the_contract_shapes(self) -> None:
        devices = make_v2_config().profiles[0].devices
        per_key = lighting_to_document(devices[0].lighting)
        hardware = lighting_to_document(devices[1].lighting)

        self.assertEqual(
            per_key,
            {
                "type": "per_key",
                "background": {"red": 0, "green": 200, "blue": 180},
                "cells": [
                    {"row": 0, "col": 1, "color": {"red": 255, "green": 0, "blue": 0}},
                    {"row": 31, "col": 63, "color": {"red": 0, "green": 200, "blue": 180}},
                ],
            },
        )
        self.assertEqual(
            hardware,
            {
                "type": "hardware",
                "effect": "breathing_dual",
                "color": {"red": 255, "green": 0, "blue": 0},
                "secondary_color": {"red": 0, "green": 200, "blue": 180},
                "speed": 2,
                "direction": "right",
            },
        )
        self.assertEqual(parse_lighting(per_key), devices[0].lighting)
        self.assertEqual(parse_lighting(hardware), devices[1].lighting)
        self.assertIsNone(parse_lighting(None))

    def test_macro_events_and_v2_device_fields_are_encoded(self) -> None:
        document = config_to_document(make_v2_config())

        self.assertEqual(document["active_profile_id"], "empty")
        self.assertEqual(document["profiles"][0]["devices"][0]["brightness"], 75)
        self.assertEqual(document["profiles"][1]["devices"], [])
        self.assertEqual(
            document["macros"][0]["events"][1:4],
            [
                {"type": "mouse_down", "button": "left"},
                {"type": "delay", "milliseconds": 30},
                {"type": "mouse_up", "button": "left"},
            ],
        )

    def test_profile_document_round_trips_with_referenced_macros(self) -> None:
        configuration = make_v2_config()
        profile = configuration.profiles[0]

        payload = serialize_profile_document(profile, configuration.macros)
        document = json.loads(payload)

        self.assertEqual(document["format"], "osprofile")
        self.assertEqual(document["version"], 2)
        self.assertEqual(
            deserialize_profile_document(payload),
            (profile, configuration.macros),
        )


class V2RejectionTests(unittest.TestCase):
    def assert_document_rejected(
        self,
        mutate: object,
        error: type[Exception] = SchemaValidationError,
    ) -> None:
        document = config_to_document(make_v2_config())
        mutate(document)  # type: ignore[operator]
        with self.assertRaises(error):
            parse_document(document)

    def test_bad_colors_are_rejected(self) -> None:
        def cell_color(value: object) -> object:
            def mutate(document: dict) -> None:
                document["profiles"][0]["devices"][0]["lighting"]["cells"][0]["color"] = value

            return mutate

        def secondary(value: object) -> object:
            def mutate(document: dict) -> None:
                document["profiles"][0]["devices"][1]["lighting"]["secondary_color"] = value

            return mutate

        cases = {
            "channel above 255": cell_color({"red": 256, "green": 0, "blue": 0}),
            "negative channel": cell_color({"red": 0, "green": -1, "blue": 0}),
            "boolean channel": cell_color({"red": True, "green": 0, "blue": 0}),
            "missing channel": cell_color({"red": 0, "green": 0}),
            "hex string": cell_color("#ff0000"),
            "bad secondary color": secondary({"red": 0, "green": 0, "blue": 300}),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                self.assert_document_rejected(mutate)
        with self.assertRaises(SchemaValidationError):
            LedCell(row=0, col=0, color=(255, 0, 0))  # type: ignore[arg-type]

    def test_duplicate_and_out_of_range_cells_are_rejected(self) -> None:
        with self.assertRaises(SchemaValidationError):
            PerKeyLightingEffect(
                cells=(LedCell(row=1, col=2, color=RED), LedCell(row=1, col=2, color=TEAL))
            )

        def duplicate(document: dict) -> None:
            cells = document["profiles"][0]["devices"][0]["lighting"]["cells"]
            cells.append(copy.deepcopy(cells[0]))

        self.assert_document_rejected(duplicate)
        for row, col in ((32, 0), (0, 64), (-1, 0)):
            with self.subTest(row=row, col=col), self.assertRaises(SchemaValidationError):
                LedCell(row=row, col=col, color=RED)

    def test_cell_count_is_bounded(self) -> None:
        cells = tuple(
            LedCell(row=index // 64, col=index % 64, color=RED) for index in range(MAX_LED_CELLS)
        )
        self.assertEqual(len(PerKeyLightingEffect(cells=cells).cells), MAX_LED_CELLS)

        def too_many(document: dict) -> None:
            document["profiles"][0]["devices"][0]["lighting"]["cells"] = [
                {"row": 0, "col": 0, "color": {"red": 0, "green": 0, "blue": 0}}
            ] * (MAX_LED_CELLS + 1)

        self.assert_document_rejected(too_many)

    def test_layer_action_to_unknown_layer_is_rejected(self) -> None:
        with self.assertRaises(SchemaValidationError) as raised:
            Profile(
                id="p",
                name="P",
                devices=(),
                layers=(BindingLayer(id="base", name="Base", is_base=True),),
                bindings=(
                    Binding(
                        id="b",
                        layer_id="base",
                        trigger="1532:028d/KEY_CAPSLOCK",
                        action=LayerAction(layer_id="hypershift"),
                    ),
                ),
            )
        self.assertIn("'hypershift'", str(raised.exception))

        def unknown_layer(document: dict) -> None:
            document["profiles"][0]["bindings"][8]["action"]["layer_id"] = "missing"

        self.assert_document_rejected(unknown_layer)

    def test_bad_triggers_are_rejected(self) -> None:
        for trigger in (
            "KEY_F1",
            "1532:028D/KEY_F1",
            "1532:28d/KEY_F1",
            "1532:028d/key_f1",
            "1532:028d/",
            "1532:028d/KEY_F1\n",
            "1532-028d/KEY_F1",
        ):
            with self.subTest(trigger=trigger), self.assertRaises(SchemaValidationError):
                Binding(id="b", layer_id="base", trigger=trigger, action=DisableAction())

    def test_unknown_effects_and_directions_are_rejected(self) -> None:
        for effect in ("rainbow", "Static", ""):
            with self.subTest(effect=effect), self.assertRaises(SchemaValidationError):
                HardwareLightingEffect(effect=effect)
        for direction in ("up", "LEFT", ""):
            with self.subTest(direction=direction), self.assertRaises(SchemaValidationError):
                HardwareLightingEffect(effect="wave", direction=direction)

        def unknown_effect(document: dict) -> None:
            document["profiles"][0]["devices"][1]["lighting"]["effect"] = "rainbow"

        def unknown_direction(document: dict) -> None:
            document["profiles"][0]["devices"][1]["lighting"]["direction"] = "up"

        self.assert_document_rejected(unknown_effect)
        self.assert_document_rejected(unknown_direction)

    def test_brightness_and_active_profile_are_validated(self) -> None:
        for brightness in (-1, 101, True, 50.0):
            with self.subTest(brightness=brightness), self.assertRaises(SchemaValidationError):
                DeviceSettings(
                    id="d",
                    association=DeviceAssociation(model="Razer", pid=1),
                    brightness=brightness,  # type: ignore[arg-type]
                )

        def unknown_profile(document: dict) -> None:
            document["active_profile_id"] = "missing"

        self.assert_document_rejected(unknown_profile)

    def test_invalid_action_payloads_are_rejected(self) -> None:
        cases = {
            "empty text": lambda: TextAction(text=""),
            "long text": lambda: TextAction(text="x" * 501),
            "control character": lambda: TextAction(text="a\x1bb"),
            "empty argv": lambda: LaunchAction(argv=()),
            "too many arguments": lambda: LaunchAction(argv=("x",) * 33),
            "blank argument": lambda: LaunchAction(argv=("firefox", "")),
            "NUL in argument": lambda: LaunchAction(argv=("fire\x00fox",)),
            "unknown mouse button": lambda: MouseButtonAction(button="side"),
            "unknown macro mode": lambda: MacroAction(macro_id="m", mode="forever"),
            "unknown layer mode": lambda: LayerAction(layer_id="l", mode="latch"),
            "unknown event button": lambda: MouseDownEvent(button="BTN_LEFT"),
        }
        for label, build in cases.items():
            with self.subTest(label), self.assertRaises(SchemaValidationError):
                build()
        self.assertEqual(len(TextAction(text="x" * 500).text), 500)
        self.assertEqual(len(LaunchAction(argv=("x",) * 32).argv), 32)

    def test_invalid_action_documents_are_rejected(self) -> None:
        cases = {
            "macro without mode": {"type": "macro", "macro_id": "combo"},
            "disable with payload": {"type": "disable", "keys": []},
            "argv as string": {"type": "launch", "argv": "firefox"},
            "text as number": {"type": "text", "text": 5},
            "layer without mode": {"type": "layer", "layer_id": "base"},
        }
        for label, document in cases.items():
            with self.subTest(label), self.assertRaises(SchemaValidationError):
                parse_binding_action(document)
        with self.assertRaises(UnknownDiscriminatorError):
            parse_binding_action({"type": "shell", "command": "rm -rf ~"})

    def test_profile_document_must_be_self_contained_and_versioned(self) -> None:
        configuration = make_v2_config()
        payload = serialize_profile_document(configuration.profiles[0], configuration.macros)

        without_macros = json.loads(payload)
        without_macros["macros"] = []
        with self.assertRaises(SchemaValidationError):
            deserialize_profile_document(json.dumps(without_macros))

        wrong_format = json.loads(payload)
        wrong_format["format"] = "synapse"
        with self.assertRaises(SchemaValidationError):
            deserialize_profile_document(json.dumps(wrong_format))

        old_version = json.loads(payload)
        old_version["version"] = 1
        with self.assertRaises(UnsupportedSchemaVersionError):
            deserialize_profile_document(json.dumps(old_version))

        with self.assertRaises(SchemaValidationError):
            deserialize_profile_document("[]")


if __name__ == "__main__":
    unittest.main()
