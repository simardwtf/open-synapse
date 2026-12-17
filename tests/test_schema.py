"""Behavioral tests for the canonical configuration schema and its migrations."""

from __future__ import annotations

import copy
import json
import unittest

from open_synapse.schema import (
    SCHEMA_VERSION,
    AppRule,
    Binding,
    BindingLayer,
    Config,
    DelayEvent,
    DeviceAssociation,
    DeviceSettings,
    HardwareLightingEffect,
    KeyAction,
    KeyDownEvent,
    KeyUpEvent,
    Macro,
    MacroAction,
    MacroEvent,
    MigrationError,
    PerformanceSettings,
    Profile,
    RgbColor,
    SchemaValidationError,
    UnknownDiscriminatorError,
    UnsupportedSchemaVersionError,
    config_to_document,
    deserialize_config,
    migrate_document,
    parse_document,
    serialize_config,
)

# A complete schema v1 document as written by open-synapse 0.1.
GOLDEN_V1_DOCUMENT = """
{
  "schema_version": 1,
  "profiles": [
    {
      "id": "gaming",
      "name": "Gaming",
      "devices": [
        {
          "id": "naga-v2-pro",
          "association": {"model": "Razer Naga V2 Pro", "pid": 168},
          "performance": {"dpi": 1600, "polling_rate_hz": 1000, "idle_timeout_seconds": 300},
          "lighting": {"type": "hardware", "effect": "wave", "color": null, "speed": 32, "direction": "left"}
        },
        {
          "id": "blackwidow-v4-pro",
          "association": {"model": "Razer BlackWidow V4 Pro", "pid": 653},
          "performance": {"dpi": null, "polling_rate_hz": null, "idle_timeout_seconds": null},
          "lighting": {"type": "hardware", "effect": "static", "color": {"red": 0, "green": 255, "blue": 128}, "speed": null, "direction": null}
        }
      ],
      "layers": [
        {"id": "base", "name": "Base", "is_base": true},
        {"id": "hypershift", "name": "Hypershift", "is_base": false}
      ],
      "bindings": [
        {"id": "combo-binding", "layer_id": "base", "trigger": "1532:00a4/BTN_SIDE", "action": {"type": "macro", "macro_id": "combat-combo"}},
        {"id": "copy-binding", "layer_id": "hypershift", "trigger": "1532:028d/KEY_C", "action": {"type": "key", "keys": ["KEY_LEFTCTRL", "KEY_C"]}}
      ]
    }
  ],
  "macros": [
    {
      "id": "combat-combo",
      "name": "Combat combo",
      "events": [
        {"type": "key_down", "key": "KEY_LEFTCTRL"},
        {"type": "delay", "milliseconds": 25},
        {"type": "key_up", "key": "KEY_LEFTCTRL"}
      ]
    }
  ],
  "app_rules": [
    {"id": "game-rule", "application": "com.example.Game", "profile_id": "gaming"}
  ]
}
"""

# The exact v2 document the golden v1 document migrates to: the v1 content is
# unchanged; only the version and v2's explicit defaults are added.
GOLDEN_V2_DOCUMENT = """
{
  "schema_version": 2,
  "active_profile_id": null,
  "profiles": [
    {
      "id": "gaming",
      "name": "Gaming",
      "devices": [
        {
          "id": "naga-v2-pro",
          "association": {"model": "Razer Naga V2 Pro", "pid": 168},
          "performance": {"dpi": 1600, "polling_rate_hz": 1000, "idle_timeout_seconds": 300},
          "lighting": {"type": "hardware", "effect": "wave", "color": null, "secondary_color": null, "speed": 32, "direction": "left"},
          "brightness": null
        },
        {
          "id": "blackwidow-v4-pro",
          "association": {"model": "Razer BlackWidow V4 Pro", "pid": 653},
          "performance": {"dpi": null, "polling_rate_hz": null, "idle_timeout_seconds": null},
          "lighting": {"type": "hardware", "effect": "static", "color": {"red": 0, "green": 255, "blue": 128}, "secondary_color": null, "speed": null, "direction": null},
          "brightness": null
        }
      ],
      "layers": [
        {"id": "base", "name": "Base", "is_base": true},
        {"id": "hypershift", "name": "Hypershift", "is_base": false}
      ],
      "bindings": [
        {"id": "combo-binding", "layer_id": "base", "trigger": "1532:00a4/BTN_SIDE", "action": {"type": "macro", "macro_id": "combat-combo", "mode": "once"}},
        {"id": "copy-binding", "layer_id": "hypershift", "trigger": "1532:028d/KEY_C", "action": {"type": "key", "keys": ["KEY_LEFTCTRL", "KEY_C"]}}
      ]
    }
  ],
  "macros": [
    {
      "id": "combat-combo",
      "name": "Combat combo",
      "events": [
        {"type": "key_down", "key": "KEY_LEFTCTRL"},
        {"type": "delay", "milliseconds": 25},
        {"type": "key_up", "key": "KEY_LEFTCTRL"}
      ]
    }
  ],
  "app_rules": [
    {"id": "game-rule", "application": "com.example.Game", "profile_id": "gaming"}
  ]
}
"""


def make_config(*, dpi: int = 1_600) -> Config:
    """Build the configuration both golden documents describe."""

    macro = Macro(
        id="combat-combo",
        name="Combat combo",
        events=(
            KeyDownEvent("KEY_LEFTCTRL"),
            DelayEvent(25),
            KeyUpEvent("KEY_LEFTCTRL"),
        ),
    )
    profile = Profile(
        id="gaming",
        name="Gaming",
        devices=(
            DeviceSettings(
                id="naga-v2-pro",
                association=DeviceAssociation(model="Razer Naga V2 Pro", pid=0x00A8),
                performance=PerformanceSettings(
                    dpi=dpi,
                    polling_rate_hz=1_000,
                    idle_timeout_seconds=300,
                ),
                lighting=HardwareLightingEffect(effect="wave", speed=32, direction="left"),
            ),
            DeviceSettings(
                id="blackwidow-v4-pro",
                association=DeviceAssociation(model="Razer BlackWidow V4 Pro", pid=0x028D),
                lighting=HardwareLightingEffect(
                    effect="static",
                    color=RgbColor(red=0, green=255, blue=128),
                ),
            ),
        ),
        layers=(
            BindingLayer(id="base", name="Base", is_base=True),
            BindingLayer(id="hypershift", name="Hypershift"),
        ),
        bindings=(
            Binding(
                id="combo-binding",
                layer_id="base",
                trigger="1532:00a4/BTN_SIDE",
                action=MacroAction(macro_id=macro.id),
            ),
            Binding(
                id="copy-binding",
                layer_id="hypershift",
                trigger="1532:028d/KEY_C",
                action=KeyAction(keys=("KEY_LEFTCTRL", "KEY_C")),
            ),
        ),
    )
    return Config(
        profiles=(profile,),
        macros=(macro,),
        app_rules=(
            AppRule(
                id="game-rule",
                application="com.example.Game",
                profile_id=profile.id,
            ),
        ),
    )


def golden_v1() -> dict[str, object]:
    return json.loads(GOLDEN_V1_DOCUMENT)


def canonical(document: object) -> str:
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


class SchemaRoundTripTests(unittest.TestCase):
    def test_current_round_trip_is_identical_and_deterministic(self) -> None:
        configuration = make_config()

        encoded = serialize_config(configuration)

        self.assertEqual(deserialize_config(encoded), configuration)
        self.assertEqual(serialize_config(configuration), encoded)
        self.assertEqual(SCHEMA_VERSION, 2)

    def test_supported_v0_migration_does_not_mutate_source_document(self) -> None:
        historical = golden_v1()
        historical["schema_version"] = 0
        historical["application_rules"] = historical.pop("app_rules")
        source_before_migration = copy.deepcopy(historical)

        migrated = migrate_document(historical)

        self.assertEqual(historical, source_before_migration)
        self.assertEqual(migrated, json.loads(GOLDEN_V2_DOCUMENT))
        self.assertNotIn("application_rules", migrated)
        self.assertEqual(parse_document(migrated), make_config())

    def test_future_schema_version_fails_closed(self) -> None:
        future_document = config_to_document(make_config())
        future_document["schema_version"] = 3

        with self.assertRaises(UnsupportedSchemaVersionError):
            parse_document(future_document)


class GoldenV1MigrationTests(unittest.TestCase):
    def test_golden_v1_document_migrates_to_golden_v2_document(self) -> None:
        source = golden_v1()
        source_before_migration = copy.deepcopy(source)

        migrated = migrate_document(source)

        self.assertEqual(source, source_before_migration)
        self.assertEqual(migrated, json.loads(GOLDEN_V2_DOCUMENT))

    def test_golden_v1_text_loads_unchanged_apart_from_version(self) -> None:
        configuration = deserialize_config(GOLDEN_V1_DOCUMENT)

        self.assertEqual(configuration, make_config())
        self.assertIsNone(configuration.active_profile_id)
        self.assertEqual(configuration.schema_version, 2)
        self.assertEqual(
            serialize_config(configuration),
            canonical(json.loads(GOLDEN_V2_DOCUMENT)),
        )

    def test_v1_macro_action_without_mode_decodes_to_once(self) -> None:
        configuration = deserialize_config(GOLDEN_V1_DOCUMENT)

        action = configuration.profiles[0].bindings[0].action
        self.assertEqual(action, MacroAction(macro_id="combat-combo", mode="once"))

    def test_v1_trigger_without_device_id_fails_migration_with_reason(self) -> None:
        source = golden_v1()
        source["profiles"][0]["bindings"][1]["trigger"] = "KEY_F13"

        with self.assertRaises(MigrationError) as raised:
            migrate_document(source)

        message = str(raised.exception)
        self.assertIn("profiles[0].bindings[1].trigger", message)
        self.assertIn("'KEY_F13'", message)
        self.assertIn("1532:028d/KEY_F1", message)

    def test_v1_values_without_a_v2_representation_fail_migration(self) -> None:
        cases = {
            "unknown effect": ("effect", "rainbow-swirl"),
            "unknown direction": ("direction", "up"),
        }
        for label, (key, value) in cases.items():
            with self.subTest(label):
                source = golden_v1()
                source["profiles"][0]["devices"][0]["lighting"][key] = value
                with self.assertRaises(MigrationError):
                    migrate_document(source)

    def test_v1_document_using_v2_only_shapes_is_rejected(self) -> None:
        with self.subTest("v2 key in a v1 device"):
            source = golden_v1()
            source["profiles"][0]["devices"][0]["brightness"] = 50
            with self.assertRaises(SchemaValidationError):
                migrate_document(source)
        with self.subTest("v2 action in a v1 binding"):
            source = golden_v1()
            source["profiles"][0]["bindings"][1]["action"] = {"type": "disable"}
            with self.assertRaises(UnknownDiscriminatorError):
                migrate_document(source)
        with self.subTest("v2 macro event in a v1 macro"):
            source = golden_v1()
            source["macros"][0]["events"].append({"type": "mouse_down", "button": "left"})
            with self.assertRaises(UnknownDiscriminatorError):
                migrate_document(source)
        with self.subTest("v2 lighting effect in a v1 device"):
            source = golden_v1()
            source["profiles"][0]["devices"][0]["lighting"] = {
                "type": "per_key",
                "background": None,
                "cells": [],
            }
            with self.assertRaises(UnknownDiscriminatorError):
                migrate_document(source)


class SchemaRejectionTests(unittest.TestCase):
    def test_malformed_json_is_rejected_as_a_domain_error(self) -> None:
        with self.assertRaises(SchemaValidationError):
            deserialize_config('{"schema_version":')

    def test_decoder_limits_are_reported_as_domain_errors(self) -> None:
        with self.assertRaises(SchemaValidationError):
            deserialize_config("9" * 5_000)

    def test_duplicate_json_keys_are_rejected(self) -> None:
        with self.assertRaises(SchemaValidationError):
            deserialize_config('{"schema_version":2,"schema_version":2}')

    def test_unsupported_macro_event_is_rejected_at_construction(self) -> None:
        class UnsupportedMacroEvent(MacroEvent):
            @property
            def discriminator(self) -> str:
                return "unsupported"

        with self.assertRaises(SchemaValidationError):
            Macro(
                id="unsupported",
                name="Unsupported",
                events=(UnsupportedMacroEvent(),),
            )

    def test_unknown_keys_are_rejected(self) -> None:
        document = config_to_document(make_config())
        document["unexpected"] = True

        with self.assertRaises(SchemaValidationError):
            parse_document(document)

    def test_missing_v2_keys_are_rejected(self) -> None:
        document = config_to_document(make_config())
        del document["active_profile_id"]

        with self.assertRaises(SchemaValidationError):
            parse_document(document)

    def test_unknown_discriminator_is_rejected(self) -> None:
        document = config_to_document(make_config())
        document["profiles"][0]["devices"][0]["lighting"]["type"] = "software"

        with self.assertRaises(UnknownDiscriminatorError):
            parse_document(document)

    def test_duplicate_stable_id_is_rejected(self) -> None:
        document = config_to_document(make_config())
        document["macros"].append(copy.deepcopy(document["macros"][0]))

        with self.assertRaises(SchemaValidationError):
            parse_document(document)

    def test_invalid_numeric_range_is_rejected(self) -> None:
        document = config_to_document(make_config())
        document["profiles"][0]["devices"][0]["performance"]["dpi"] = 99

        with self.assertRaises(SchemaValidationError):
            parse_document(document)


if __name__ == "__main__":
    unittest.main()
