"""Behavioral tests for the canonical v1 configuration schema."""

from __future__ import annotations

import copy
import unittest

from openrazer_synapse.schema import (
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
    MacroEvent,
    MacroAction,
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


def make_config(*, dpi: int = 1_600) -> Config:
    """Build a configuration that exercises every v1 collection."""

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
                association=DeviceAssociation(
                    model="Razer Naga V2 Pro",
                    pid=0x00A8,
                ),
                performance=PerformanceSettings(
                    dpi=dpi,
                    polling_rate_hz=1_000,
                    idle_timeout_seconds=300,
                ),
                lighting=HardwareLightingEffect(
                    effect="static",
                    color=RgbColor(red=0, green=255, blue=128),
                    speed=32,
                ),
            ),
        ),
        layers=(
            BindingLayer(id="base", name="Base", is_base=True),
            BindingLayer(id="secondary", name="Secondary"),
        ),
        bindings=(
            Binding(
                id="combo-binding",
                layer_id="base",
                trigger="KEY_F13",
                action=MacroAction(macro_id=macro.id),
            ),
            Binding(
                id="key-binding",
                layer_id="secondary",
                trigger="KEY_F14",
                action=KeyAction(keys=("KEY_A", "KEY_B")),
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


class SchemaRoundTripTests(unittest.TestCase):
    def test_v1_round_trip_is_identical_and_deterministic(self) -> None:
        configuration = make_config()

        encoded = serialize_config(configuration)

        self.assertEqual(deserialize_config(encoded), configuration)
        self.assertEqual(serialize_config(configuration), encoded)

    def test_supported_v0_migration_does_not_mutate_source_document(self) -> None:
        configuration = make_config()
        historical = config_to_document(configuration)
        historical["schema_version"] = 0
        historical["application_rules"] = historical.pop("app_rules")
        source_before_migration = copy.deepcopy(historical)

        migrated = migrate_document(historical)

        self.assertEqual(historical, source_before_migration)
        self.assertEqual(migrated["schema_version"], 1)
        self.assertNotIn("application_rules", migrated)
        self.assertEqual(parse_document(migrated), configuration)

    def test_future_schema_version_fails_closed(self) -> None:
        future_document = config_to_document(make_config())
        future_document["schema_version"] = 2

        with self.assertRaises(UnsupportedSchemaVersionError):
            parse_document(future_document)


class SchemaRejectionTests(unittest.TestCase):
    def test_malformed_json_is_rejected_as_a_domain_error(self) -> None:
        with self.assertRaises(SchemaValidationError):
            deserialize_config('{"schema_version":')

    def test_decoder_limits_are_reported_as_domain_errors(self) -> None:
        with self.assertRaises(SchemaValidationError):
            deserialize_config("9" * 5_000)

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