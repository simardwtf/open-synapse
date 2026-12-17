"""Behavioral tests for the serialized runtime configuration service."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from open_synapse.config import ConfigStore
from open_synapse.config_service import (
    ConfigService,
    ConfigServiceError,
    default_config,
)
from open_synapse.schema import (
    MacroAction,
    SchemaValidationError,
    UnsupportedSchemaVersionError,
    config_to_document,
    serialize_config,
)

COMBO_EVENTS = [
    {"type": "key_down", "key": "KEY_A"},
    {"type": "delay", "milliseconds": 20},
    {"type": "key_up", "key": "KEY_A"},
]
STATIC_RED = {
    "type": "hardware",
    "effect": "static",
    "color": {"red": 255, "green": 0, "blue": 0},
    "secondary_color": None,
    "speed": None,
    "direction": None,
}
PER_KEY = {
    "type": "per_key",
    "background": {"red": 0, "green": 0, "blue": 0},
    "cells": [{"row": 0, "col": 2, "color": {"red": 0, "green": 255, "blue": 0}}],
}


async def settle() -> None:
    """Let callbacks scheduled with ``loop.call_soon`` run."""

    await asyncio.sleep(0)
    await asyncio.sleep(0)


class ConfigServiceTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config" / "config.json"
        self.service = ConfigService(self.path)

    def stored(self):
        return ConfigStore(self.path).load()


class StartupTests(ConfigServiceTestCase):
    async def test_missing_file_creates_and_saves_the_default_profile(self) -> None:
        await self.service.start()

        self.assertEqual(self.stored(), default_config())
        self.assertEqual(
            self.service.active_state(),
            {
                "active_profile_id": "default",
                "profiles": [{"id": "default", "name": "Default"}],
                "layers": [
                    {"id": "base", "name": "Base", "is_base": True},
                    {"id": "hypershift", "name": "Hypershift", "is_base": False},
                ],
                "bindings": [],
                "macros": [],
            },
        )
        self.assertEqual(
            json.loads(self.service.active_state_json()),
            self.service.active_state(),
        )

    async def test_existing_v1_file_is_loaded_without_rewriting(self) -> None:
        document = {
            "schema_version": 1,
            "profiles": [
                {
                    "id": "desk",
                    "name": "Desk",
                    "devices": [
                        {
                            "id": "keyboard",
                            "association": {"model": "Razer BlackWidow V4 Pro", "pid": 653},
                            "performance": {
                                "dpi": None,
                                "polling_rate_hz": None,
                                "idle_timeout_seconds": None,
                            },
                            "lighting": None,
                        }
                    ],
                    "layers": [{"id": "base", "name": "Base", "is_base": True}],
                    "bindings": [],
                }
            ],
            "macros": [],
            "app_rules": [],
        }
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps(document), encoding="utf-8")
        before = self.path.read_bytes()

        await self.service.start()

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.service.active_state()["active_profile_id"], "desk")
        self.assertEqual(self.service.config.schema_version, 2)

    async def test_invalid_file_is_reported_and_never_overwritten(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"schema_version": 99}', encoding="utf-8")

        with self.assertRaises(UnsupportedSchemaVersionError) as raised:
            await self.service.start()

        self.assertIn("schema_version", str(raised.exception))
        self.assertEqual(self.path.read_text(encoding="utf-8"), '{"schema_version": 99}')
        with self.assertRaises(RuntimeError):
            self.service.active_state()


class MutationTests(ConfigServiceTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.start()

    async def test_concurrent_mutations_do_not_lose_updates(self) -> None:
        macro_ids = await asyncio.gather(
            *(
                self.service.save_macro({"id": "", "name": f"Macro {index}", "events": COMBO_EVENTS})
                for index in range(20)
            )
        )
        await asyncio.gather(
            *(
                self.service.set_binding(
                    "base",
                    f"1532:028d/KEY_F{index + 1}",
                    {"type": "macro", "macro_id": macro_id, "mode": "once"},
                )
                for index, macro_id in enumerate(macro_ids)
            ),
            self.service.save_lighting("Razer BlackWidow V4 Pro", 0x028D, STATIC_RED, 80),
            self.service.create_profile("Work"),
        )

        self.assertEqual(len(set(macro_ids)), 20)
        stored = self.stored()
        self.assertEqual(stored, self.service.config)
        self.assertEqual({macro.id for macro in stored.macros}, set(macro_ids))
        self.assertEqual(len(stored.profiles[0].bindings), 20)
        self.assertEqual(len(stored.profiles[0].devices), 1)
        self.assertEqual([profile.name for profile in stored.profiles], ["Default", "Work"])

    async def test_set_binding_replaces_existing_trigger_and_clear_removes_it(self) -> None:
        trigger = "1532:00a4/BTN_SIDE"
        await self.service.set_binding("base", trigger, {"type": "key", "keys": ["KEY_A"]})
        binding_id = self.service.active_state()["bindings"][0]["id"]

        await self.service.set_binding("base", trigger, {"type": "disable"})
        await self.service.set_binding(
            "hypershift",
            trigger,
            {"type": "mouse_button", "button": "back"},
        )

        bindings = self.service.active_state()["bindings"]
        self.assertEqual(
            [(item["layer_id"], item["action"]) for item in bindings],
            [("base", {"type": "disable"}), ("hypershift", {"type": "mouse_button", "button": "back"})],
        )
        self.assertEqual(bindings[0]["id"], binding_id)

        await self.service.clear_binding("base", trigger)

        self.assertEqual(
            [item["layer_id"] for item in self.service.active_state()["bindings"]],
            ["hypershift"],
        )
        self.assertEqual(self.stored(), self.service.config)

    async def test_invalid_binding_requests_leave_the_config_unchanged(self) -> None:
        before = serialize_config(self.service.config)
        cases = {
            "unknown layer": ("missing", "1532:028d/KEY_F1", {"type": "disable"}),
            "bad trigger": ("base", "KEY_F1", {"type": "disable"}),
            "unknown macro": (
                "base",
                "1532:028d/KEY_F1",
                {"type": "macro", "macro_id": "nope", "mode": "once"},
            ),
            "unknown target layer": (
                "base",
                "1532:028d/KEY_F1",
                {"type": "layer", "layer_id": "fn", "mode": "hold"},
            ),
            "unknown action": ("base", "1532:028d/KEY_F1", {"type": "shell"}),
        }
        for label, (layer, trigger, action) in cases.items():
            with self.subTest(label), self.assertRaises((ConfigServiceError, SchemaValidationError)):
                await self.service.set_binding(layer, trigger, action)
        self.assertEqual(serialize_config(self.service.config), before)
        self.assertEqual(serialize_config(self.stored()), before)

    async def test_hypershift_layer_binding_is_accepted(self) -> None:
        await self.service.set_binding(
            "base",
            "1532:028d/KEY_CAPSLOCK",
            {"type": "layer", "layer_id": "hypershift", "mode": "hold"},
        )

        self.assertEqual(
            self.service.active_state()["bindings"][0]["action"],
            {"type": "layer", "layer_id": "hypershift", "mode": "hold"},
        )

    async def test_delete_referenced_macro_is_refused_with_readable_reason(self) -> None:
        macro_id = await self.service.save_macro(
            {"id": "", "name": "Combo", "events": COMBO_EVENTS}
        )
        await self.service.set_binding(
            "hypershift",
            "1532:028d/KEY_F5",
            {"type": "macro", "macro_id": macro_id, "mode": "toggle_repeat"},
        )

        with self.assertRaises(ConfigServiceError) as raised:
            await self.service.delete_macro(macro_id)

        message = str(raised.exception)
        self.assertIn("'Combo'", message)
        self.assertIn("1532:028d/KEY_F5", message)
        self.assertIn("'Default'", message)
        self.assertEqual([macro.id for macro in self.stored().macros], [macro_id])

        await self.service.clear_binding("hypershift", "1532:028d/KEY_F5")
        await self.service.delete_macro(macro_id)

        self.assertEqual(self.stored().macros, ())
        with self.assertRaises(ConfigServiceError):
            await self.service.delete_macro(macro_id)

    async def test_save_macro_updates_in_place_and_rejects_unknown_ids(self) -> None:
        macro_id = await self.service.save_macro(
            {"id": "", "name": "Combo", "events": COMBO_EVENTS}
        )

        returned = await self.service.save_macro(
            {"id": macro_id, "name": "Renamed", "events": COMBO_EVENTS[:1]}
        )

        self.assertEqual(returned, macro_id)
        self.assertEqual(
            self.service.active_state()["macros"],
            [{"id": macro_id, "name": "Renamed", "events": COMBO_EVENTS[:1]}],
        )
        with self.assertRaises(ConfigServiceError):
            await self.service.save_macro({"id": "missing", "name": "X", "events": COMBO_EVENTS})
        with self.assertRaises(SchemaValidationError):
            await self.service.save_macro({"id": "", "name": "X", "events": []})

    async def test_profile_crud_rules(self) -> None:
        work_id = await self.service.create_profile("  Work  ")
        copy_id = await self.service.create_profile("Work", "default")

        names = {item["id"]: item["name"] for item in self.service.active_state()["profiles"]}
        self.assertEqual(names[work_id], "Work")
        self.assertEqual(names[copy_id], "Work (2)")

        with self.assertRaises(ConfigServiceError):
            await self.service.rename_profile(copy_id, "Work")
        with self.assertRaises(ConfigServiceError):
            await self.service.create_profile("Copy", "missing")
        with self.assertRaises(ConfigServiceError):
            await self.service.create_profile("   ")

        await self.service.rename_profile(copy_id, "Streaming")
        await self.service.activate_profile(copy_id)
        await self.service.delete_profile(copy_id)

        self.assertEqual(self.service.active_state()["active_profile_id"], "default")
        await self.service.delete_profile(work_id)
        with self.assertRaises(ConfigServiceError):
            await self.service.delete_profile("default")
        self.assertEqual(self.stored(), default_config())

    async def test_copied_profile_keeps_layers_and_bindings(self) -> None:
        await self.service.set_binding("base", "1532:028d/KEY_F1", {"type": "disable"})

        copy_id = await self.service.create_profile("Copy", "default")
        fresh_id = await self.service.create_profile("Fresh")

        profiles = {profile.id: profile for profile in self.service.config.profiles}
        self.assertEqual(profiles[copy_id].bindings, profiles["default"].bindings)
        self.assertEqual(profiles[fresh_id].bindings, ())
        self.assertEqual(
            [layer.id for layer in profiles[fresh_id].layers],
            ["base", "hypershift"],
        )


class NotificationTests(ConfigServiceTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.start()
        await settle()
        self.events: list[str] = []
        self.unsubscribe = self.service.subscribe_profile_changes(
            lambda: self.events.append(str(self.service.active_state()["active_profile_id"]))
        )

    async def test_profile_switch_notifies_subscribers(self) -> None:
        work_id = await self.service.create_profile("Work")
        await settle()
        self.events.clear()

        await self.service.activate_profile(work_id)
        await settle()

        self.assertEqual(self.events, [work_id])
        self.assertEqual(self.stored().active_profile_id, work_id)

    async def test_binding_and_macro_changes_notify_but_lighting_and_noops_do_not(self) -> None:
        await self.service.save_lighting("Razer Mouse Dock Pro", 0x00A4, STATIC_RED, 40)
        await self.service.clear_binding("base", "1532:028d/KEY_F1")
        await self.service.activate_profile("default")
        await settle()
        self.assertEqual(self.events, [])

        await self.service.set_binding("base", "1532:028d/KEY_F1", {"type": "disable"})
        await settle()
        self.assertEqual(self.events, ["default"])

        await self.service.save_macro({"id": "", "name": "M", "events": COMBO_EVENTS})
        await settle()
        self.assertEqual(self.events, ["default", "default"])

    async def test_unsubscribe_stops_notifications(self) -> None:
        self.unsubscribe()

        await self.service.create_profile("Work")
        await settle()

        self.assertEqual(self.events, [])

    async def test_failed_mutation_does_not_notify(self) -> None:
        with self.assertRaises(ConfigServiceError):
            await self.service.activate_profile("missing")
        await settle()

        self.assertEqual(self.events, [])


class LightingStoreTests(ConfigServiceTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.start()

    async def test_lighting_is_saved_and_loaded_per_active_profile(self) -> None:
        keyboard = ("Razer BlackWidow V4 Pro", 0x028D)
        self.assertEqual(await self.service.load_lighting(*keyboard), (None, None))

        await self.service.save_lighting(*keyboard, PER_KEY, 60)
        work_id = await self.service.create_profile("Work")
        await self.service.activate_profile(work_id)

        self.assertEqual(await self.service.load_lighting(*keyboard), (None, None))
        await self.service.save_lighting(*keyboard, STATIC_RED, None)
        self.assertEqual(await self.service.load_lighting(*keyboard), (STATIC_RED, None))

        await self.service.activate_profile("default")
        self.assertEqual(await self.service.load_lighting(*keyboard), (PER_KEY, 60))

        reloaded = ConfigService(self.path)
        await reloaded.start()
        self.assertEqual(await reloaded.load_lighting(*keyboard), (PER_KEY, 60))
        device = reloaded.config.profiles[0].devices[0]
        self.assertEqual(device.id, "device-028d")

    async def test_invalid_lighting_is_rejected_without_saving(self) -> None:
        before = serialize_config(self.service.config)
        bad_effect = dict(STATIC_RED, effect="plasma")
        duplicate_cells = dict(PER_KEY, cells=PER_KEY["cells"] * 2)
        for label, args in {
            "unknown effect": (bad_effect, 50),
            "duplicate cells": (duplicate_cells, 50),
            "brightness above 100": (STATIC_RED, 101),
            "boolean brightness": (STATIC_RED, True),
        }.items():
            with self.subTest(label), self.assertRaises(SchemaValidationError):
                await self.service.save_lighting("Razer BlackWidow V4 Pro", 0x028D, *args)
        self.assertEqual(serialize_config(self.stored()), before)


class ExportImportTests(ConfigServiceTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.start()
        self.macro_id = await self.service.save_macro(
            {"id": "", "name": "Combo", "events": COMBO_EVENTS}
        )
        await self.service.save_macro({"id": "", "name": "Unused", "events": COMBO_EVENTS})
        await self.service.set_binding(
            "base",
            "1532:00a4/BTN_EXTRA",
            {"type": "macro", "macro_id": self.macro_id, "mode": "repeat_while_held"},
        )
        await self.service.save_lighting("Razer BlackWidow V4 Pro", 0x028D, PER_KEY, 90)

    async def test_export_contains_profile_and_only_referenced_macros(self) -> None:
        document = json.loads(self.service.export_profile("default"))

        self.assertEqual(set(document), {"format", "version", "profile", "macros"})
        self.assertEqual((document["format"], document["version"]), ("osprofile", 2))
        self.assertEqual(
            document["profile"],
            config_to_document(self.service.config)["profiles"][0],
        )
        self.assertEqual([macro["name"] for macro in document["macros"]], ["Combo"])
        with self.assertRaises(ConfigServiceError):
            self.service.export_profile("missing")

    async def test_export_import_round_trip_into_a_fresh_config(self) -> None:
        exported = self.service.export_profile("default")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        other = ConfigService(Path(directory.name) / "config.json")
        await other.start()

        imported_id = await other.import_profile(exported)
        await other.activate_profile(imported_id)

        source_profile = self.service.config.profiles[0]
        imported = next(p for p in other.config.profiles if p.id == imported_id)
        self.assertEqual(imported.name, "Default (2)")
        self.assertEqual(imported.devices, source_profile.devices)
        self.assertEqual(imported.layers, source_profile.layers)
        self.assertEqual(imported.bindings, source_profile.bindings)
        self.assertEqual(
            [(macro.id, macro.name, macro.events) for macro in other.config.macros],
            [(m.id, m.name, m.events) for m in self.service.config.macros if m.id == self.macro_id],
        )
        self.assertEqual(
            await other.load_lighting("Razer BlackWidow V4 Pro", 0x028D),
            (PER_KEY, 90),
        )
        self.assertNotEqual(imported_id, "default")
        self.assertEqual(other.active_state()["active_profile_id"], imported_id)

    async def test_reimport_regenerates_colliding_ids_and_reuses_identical_macros(self) -> None:
        exported = self.service.export_profile("default")

        first_id = await self.service.import_profile(exported)
        await self.service.save_macro({"id": self.macro_id, "name": "Combo", "events": COMBO_EVENTS[:1]})
        second_id = await self.service.import_profile(exported)

        profiles = {profile.id: profile for profile in self.service.config.profiles}
        self.assertEqual(len({"default", first_id, second_id}), 3)
        self.assertEqual(profiles[first_id].name, "Default (2)")
        self.assertEqual(profiles[second_id].name, "Default (3)")
        first_action = profiles[first_id].bindings[0].action
        second_action = profiles[second_id].bindings[0].action
        assert isinstance(first_action, MacroAction) and isinstance(second_action, MacroAction)
        self.assertEqual(first_action.macro_id, self.macro_id)
        self.assertNotEqual(second_action.macro_id, self.macro_id)
        self.assertEqual(second_action.mode, "repeat_while_held")
        macros = {macro.id: macro for macro in self.service.config.macros}
        self.assertEqual(macros[second_action.macro_id].name, "Combo (2)")
        self.assertEqual(len(macros), 3)
        self.assertEqual(self.stored(), self.service.config)

    async def test_invalid_documents_are_rejected_without_changes(self) -> None:
        before = serialize_config(self.service.config)
        exported = json.loads(self.service.export_profile("default"))
        broken = dict(exported, macros=[])
        for label, payload in {
            "not json": "{",
            "missing macro": json.dumps(broken),
            "bad trigger": self.service.export_profile("default").replace(
                "1532:00a4/BTN_EXTRA", "BTN_EXTRA"
            ),
        }.items():
            with self.subTest(label), self.assertRaises(SchemaValidationError):
                await self.service.import_profile(payload)
        self.assertEqual(serialize_config(self.stored()), before)


if __name__ == "__main__":
    unittest.main()
