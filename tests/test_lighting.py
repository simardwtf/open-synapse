"""Fake-transport coverage for lighting capabilities, validation, and restore flow."""

from __future__ import annotations

import asyncio
import copy
import unittest
from collections.abc import Callable, Collection, Mapping

from open_synapse.lighting import (
    RIPPLE_REFRESH_RATE,
    EFFECTS_BY_ID,
    LightingCapabilities,
    LightingController,
    LightingError,
    OpenRazerLightingBackend,
    build_frame,
    decode_daemon_effect,
    derive_capabilities,
    effect_call,
    validate_effect,
)
from open_synapse.openrazer import DiscoveredDevice
from open_synapse.schema import HARDWARE_EFFECT_IDS

CHROMA = "razer.device.lighting.chroma"
BRIGHTNESS = "razer.device.lighting.brightness"
CUSTOM = "razer.device.lighting.custom"
LOGO = "razer.device.lighting.logo"
BACKLIGHT = "razer.device.lighting.backlight"
MISC = "razer.device.misc"

KEYBOARD_METHODS: dict[str, frozenset[str]] = {
    CHROMA: frozenset(
        {
            "getEffect", "getEffectColors", "getEffectSpeed", "getWaveDir",
            "setBreathDual", "setBreathRandom", "setBreathSingle", "setCustom",
            "setKeyRow", "setNone", "setReactive", "setSpectrum", "setStarlightDual",
            "setStarlightRandom", "setStarlightSingle", "setStatic", "setWave", "setWheel",
        }
    ),
    BRIGHTNESS: frozenset({"getBrightness", "setBrightness"}),
    CUSTOM: frozenset({"setRipple", "setRippleRandomColour"}),
    MISC: frozenset({"getMatrixDimensions", "getDeviceName", "getVidPid"}),
}
NAGA_METHODS: dict[str, frozenset[str]] = {
    CHROMA: frozenset(
        {
            "getEffect", "getEffectColors", "getEffectSpeed", "getWaveDir",
            "setBreathDual", "setBreathRandom", "setBreathSingle", "setCustom",
            "setKeyRow", "setReactive", "setSpectrum", "setStatic",
        }
    ),
    BRIGHTNESS: frozenset({"getBrightness", "setBrightness"}),
    LOGO: frozenset(
        {
            "getLogoBrightness", "getLogoEffect", "getLogoEffectColors",
            "setLogoBreathDual", "setLogoBreathRandom", "setLogoBreathSingle",
            "setLogoBrightness", "setLogoNone", "setLogoReactive", "setLogoSpectrum",
            "setLogoStatic", "setLogoWave",
        }
    ),
    MISC: frozenset({"getMatrixDimensions"}),
}
DOCK_METHODS: dict[str, frozenset[str]] = {
    CHROMA: frozenset(
        {
            "getEffect", "getEffectColors", "getEffectSpeed", "getWaveDir",
            "setBreathDual", "setBreathRandom", "setBreathSingle", "setCustom",
            "setKeyRow", "setNone", "setSpectrum", "setStatic", "setWave",
        }
    ),
    BRIGHTNESS: frozenset({"getBrightness", "setBrightness"}),
    MISC: frozenset({"getMatrixDimensions"}),
}

KB = "/org/razer/device/KB1"
NAGA = "/org/razer/device/NAGA1"
DOCK = "/org/razer/device/DOCK1"
RED = {"red": 255, "green": 0, "blue": 0}
BLUE = {"red": 0, "green": 0, "blue": 255}


def hardware(effect: str, **fields: object) -> dict[str, object]:
    document: dict[str, object] = {
        "type": "hardware",
        "effect": effect,
        "color": None,
        "secondary_color": None,
        "speed": None,
        "direction": None,
    }
    document.update(fields)
    return document


def device(path: str, name: str, pid: int) -> DiscoveredDevice:
    return DiscoveredDevice(object_path=path, name=name, usb_vid=0x1532, usb_pid=pid)


class FakeTransport:
    def __init__(self) -> None:
        self.methods: dict[str, dict[str, frozenset[str]]] = {
            KB: KEYBOARD_METHODS,
            NAGA: NAGA_METHODS,
            DOCK: DOCK_METHODS,
        }
        self.matrix = {KB: [8, 23], NAGA: [1, 3], DOCK: [1, 8]}
        self.reads: dict[tuple[str, str], object] = {}
        self.calls: list[tuple[object, ...]] = []
        self.failing: set[str] = set()
        self.effect_sync = True

    async def get_interface_methods(self, object_path: str) -> Mapping[str, Collection[str]]:
        return self.methods[object_path]

    async def call_misc(self, object_path: str, method: str) -> object:
        assert method == "getMatrixDimensions"
        return self.matrix[object_path]

    async def call_lighting(
        self, object_path: str, interface_name: str, method: str, *arguments: object
    ) -> object:
        if method.startswith("get"):
            key = (object_path, method)
            if key not in self.reads:
                raise RuntimeError(f"Traceback (most recent call last):\nOSError: {method} unreadable")
            return self.reads[key]
        if object_path in self.failing:
            raise RuntimeError("Traceback (most recent call last):\n  ...\nOSError: [Errno 16] Device or resource busy")
        self.calls.append((object_path, interface_name, method, *arguments))
        return None

    async def get_effect_sync(self) -> bool:
        return self.effect_sync

    async def set_effect_sync(self, enabled: bool) -> None:
        self.calls.append(("sync", enabled))
        self.effect_sync = enabled

    def writes(self, object_path: str) -> list[tuple[object, ...]]:
        return [call[1:] for call in self.calls if call[0] == object_path]


class FakeStore:
    def __init__(self) -> None:
        self.data: dict[tuple[str, int], tuple[Mapping[str, object] | None, int | None]] = {}
        self.saves: list[tuple[object, ...]] = []
        self.callbacks: list[Callable[[], None]] = []

    async def load_lighting(
        self, model: str, pid: int
    ) -> tuple[Mapping[str, object] | None, int | None]:
        effect, brightness = self.data.get((model, pid), (None, None))
        return copy.deepcopy(effect), brightness

    async def save_lighting(
        self, model: str, pid: int, effect: Mapping[str, object] | None, brightness: int | None
    ) -> None:
        self.saves.append((model, pid, effect, brightness))
        self.data[(model, pid)] = (copy.deepcopy(effect), brightness)

    def subscribe_profile_changes(self, callback: Callable[[], None]) -> Callable[[], None]:
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)

    def fire(self) -> None:
        for callback in tuple(self.callbacks):
            callback()


DEVICES = (
    device(KB, "Razer BlackWidow V4 Pro", 0x028D),
    device(NAGA, "Razer Naga V2 Pro (Docked)", 0x00A8),
    device(DOCK, "Razer Mouse Dock Pro", 0x00A4),
)


class CapabilityTests(unittest.TestCase):
    def test_keyboard_offers_every_advertised_effect_and_per_key(self) -> None:
        capabilities = derive_capabilities(KEYBOARD_METHODS, (8, 23))
        self.assertEqual(
            capabilities.effects,
            (
                "static", "spectrum", "wave", "breathing_single", "breathing_dual",
                "breathing_random", "reactive", "starlight_single", "starlight_dual",
                "starlight_random", "ripple", "ripple_random", "none",
            ),
        )
        self.assertTrue(capabilities.per_key)
        self.assertTrue(capabilities.brightness)
        self.assertEqual(capabilities.matrix, (8, 23))
        self.assertEqual(capabilities.zones, ())

    def test_docked_naga_omits_effects_its_matrix_does_not_expose(self) -> None:
        capabilities = derive_capabilities(NAGA_METHODS, (1, 3))
        self.assertEqual(
            capabilities.effects,
            ("static", "spectrum", "breathing_single", "breathing_dual", "breathing_random", "reactive"),
        )
        self.assertEqual([zone.zone for zone in capabilities.zones], ["Logo"])
        self.assertTrue(capabilities.per_key)
        entry = next(e for e in capabilities.effect_entries() if e["id"] == "reactive")
        self.assertEqual(
            entry, {"id": "reactive", "label": "Reactive", "colors": 1, "speed": True, "direction": False}
        )

    def test_dock_has_wave_and_off_but_no_reactive_or_ripple(self) -> None:
        capabilities = derive_capabilities(DOCK_METHODS, (1, 8))
        self.assertIn("wave", capabilities.effects)
        self.assertIn("none", capabilities.effects)
        self.assertNotIn("reactive", capabilities.effects)
        self.assertNotIn("ripple", capabilities.effects)
        self.assertTrue(capabilities.per_key)

    def test_zone_only_device_uses_zone_and_has_no_per_key(self) -> None:
        capabilities = derive_capabilities({LOGO: NAGA_METHODS[LOGO]}, None)
        self.assertEqual(capabilities.primary.zone if capabilities.primary else None, "Logo")
        self.assertIn("wave", capabilities.effects)
        self.assertFalse(capabilities.per_key)
        self.assertTrue(capabilities.brightness)

    def test_ripple_requires_a_matrix_and_no_lighting_means_nothing(self) -> None:
        self.assertNotIn("ripple", derive_capabilities(KEYBOARD_METHODS, None).effects)
        empty = derive_capabilities({MISC: frozenset({"getSerial"})}, None)
        self.assertEqual((empty.effects, empty.per_key, empty.brightness), ((), False, False))


class ValidationTests(unittest.TestCase):
    def test_effect_ids_match_the_schema(self) -> None:
        self.assertEqual(frozenset(EFFECTS_BY_ID), HARDWARE_EFFECT_IDS)

    def test_rejects_cells_the_store_cannot_persist(self) -> None:
        with self.assertRaises(LightingError):
            validate_effect({"type": "per_key", "background": None, "cells": [{"row": 0, "col": 64, "color": RED}]})

    def test_accepts_and_canonicalizes_valid_effects(self) -> None:
        self.assertEqual(validate_effect(hardware("wave", direction="left"))["direction"], "left")
        self.assertEqual(
            validate_effect(hardware("starlight_dual", color=RED, secondary_color=BLUE, speed=3))["speed"], 3
        )
        per_key = {"type": "per_key", "background": None, "cells": [{"row": 0, "col": 1, "color": RED}]}
        self.assertEqual(validate_effect(per_key), per_key)

    def test_rejects_invalid_documents(self) -> None:
        cases = {
            "unknown id": hardware("rainbow"),
            "missing key": {"type": "hardware", "effect": "static", "color": RED},
            "extra key": hardware("spectrum", brightness=3),
            "unknown type": {"type": "audio"},
            "color required": hardware("static"),
            "color forbidden": hardware("spectrum", color=RED),
            "color out of range": hardware("static", color={"red": 256, "green": 0, "blue": 0}),
            "color boolean": hardware("static", color={"red": True, "green": 0, "blue": 0}),
            "color extra key": hardware("static", color={**RED, "alpha": 1}),
            "secondary required": hardware("breathing_dual", color=RED),
            "speed required": hardware("reactive", color=RED),
            "speed above native range": hardware("reactive", color=RED, speed=5),
            "starlight speed range": hardware("starlight_random", speed=4),
            "speed zero": hardware("starlight_random", speed=0),
            "speed forbidden": hardware("static", color=RED, speed=2),
            "direction invalid": hardware("wave", direction="up"),
            "direction missing": hardware("wave"),
            "direction forbidden": hardware("static", color=RED, direction="left"),
            "cells not list": {"type": "per_key", "background": None, "cells": "abc"},
            "duplicate cell": {
                "type": "per_key",
                "background": None,
                "cells": [{"row": 0, "col": 0, "color": RED}, {"row": 0, "col": 0, "color": BLUE}],
            },
            "negative cell": {"type": "per_key", "background": None, "cells": [{"row": -1, "col": 0, "color": RED}]},
        }
        for label, document in cases.items():
            with self.subTest(label), self.assertRaises(LightingError):
                validate_effect(document)

    def test_rejects_unsupported_effects_and_cells_outside_matrix(self) -> None:
        dock = derive_capabilities(DOCK_METHODS, (1, 8))
        with self.assertRaisesRegex(LightingError, "does not support effect 'reactive'"):
            validate_effect(hardware("reactive", color=RED, speed=2), dock)
        with self.assertRaisesRegex(LightingError, "outside the 1x8 matrix"):
            validate_effect(
                {"type": "per_key", "background": None, "cells": [{"row": 1, "col": 0, "color": RED}]}, dock
            )
        no_matrix = derive_capabilities(DOCK_METHODS, None)
        with self.assertRaisesRegex(LightingError, "per-key"):
            validate_effect({"type": "per_key", "background": None, "cells": []}, no_matrix)


class FrameAndCallTests(unittest.TestCase):
    def test_frame_rows_carry_index_span_and_background(self) -> None:
        frame = build_frame(2, 3, [{"row": 1, "col": 2, "color": RED}], {"red": 1, "green": 2, "blue": 3})
        self.assertEqual(
            frame,
            bytes([0, 0, 2, 1, 2, 3, 1, 2, 3, 1, 2, 3, 1, 0, 2, 1, 2, 3, 1, 2, 3, 255, 0, 0]),
        )
        self.assertEqual(build_frame(1, 2, [], None), bytes([0, 0, 1, 0, 0, 0, 0, 0, 0]))

    def test_effect_calls_use_daemon_argument_order(self) -> None:
        keyboard = derive_capabilities(KEYBOARD_METHODS, (8, 23))
        naga = derive_capabilities(NAGA_METHODS, (1, 3))
        primary = keyboard.primary
        assert primary is not None
        self.assertEqual(effect_call(hardware("wave", direction="right"), primary), (CHROMA, "setWave", (1,)))
        self.assertEqual(effect_call(hardware("wave", direction="left"), primary), (CHROMA, "setWave", (2,)))
        self.assertEqual(
            effect_call(hardware("starlight_dual", color=RED, secondary_color=BLUE, speed=2), primary),
            (CHROMA, "setStarlightDual", (255, 0, 0, 0, 0, 255, 2)),
        )
        self.assertEqual(
            effect_call(hardware("ripple", color=BLUE), primary),
            (CUSTOM, "setRipple", (0, 0, 255, RIPPLE_REFRESH_RATE)),
        )
        logo = naga.zones[0]
        self.assertEqual(
            effect_call(hardware("reactive", color=RED, speed=4), logo),
            (LOGO, "setLogoReactive", (255, 0, 0, 4)),
        )
        self.assertIsNone(effect_call(hardware("starlight_random", speed=1), logo))

    def test_backlight_zone_follows_chroma_with_backlight_method_names(self) -> None:
        methods = {
            **KEYBOARD_METHODS,
            BACKLIGHT: frozenset(
                {"setBacklightStatic", "setBacklightSpectrum", "setBacklightNone", "setBacklightBrightness"}
            ),
        }
        capabilities = derive_capabilities(methods, (8, 23))
        self.assertEqual([zone.zone for zone in capabilities.zones], ["Backlight"])
        backlight = capabilities.zones[0]
        self.assertEqual(
            effect_call(hardware("static", color=RED), backlight),
            (BACKLIGHT, "setBacklightStatic", (255, 0, 0)),
        )
        self.assertEqual(effect_call(hardware("none"), backlight), (BACKLIGHT, "setBacklightNone", ()))
        self.assertIsNone(effect_call(hardware("wave", direction="right"), backlight))

    def test_backlight_without_static_is_not_a_zone(self) -> None:
        for methods in ({"setBacklightNone", "setBacklightOn"}, {"setBacklightBrightness"}):
            capabilities = derive_capabilities({BACKLIGHT: frozenset(methods)}, None)
            self.assertIsNone(capabilities.primary)
            self.assertEqual(capabilities.effects, ())

    def test_effectless_chroma_does_not_hide_zone_effects(self) -> None:
        methods = {
            CHROMA: frozenset({"setCustom", "setKeyRow"}),
            LOGO: NAGA_METHODS[LOGO],
        }
        capabilities = derive_capabilities(methods, (1, 3))
        self.assertEqual(capabilities.primary.zone if capabilities.primary else None, "Logo")
        self.assertIn("static", capabilities.effects)
        self.assertEqual(capabilities.zones, ())

    def test_effectless_chroma_stays_primary_when_no_zone_has_effects(self) -> None:
        methods = {CHROMA: frozenset({"setCustom", "setKeyRow"})}
        capabilities = derive_capabilities(methods, (1, 3))
        self.assertEqual(capabilities.primary.interface if capabilities.primary else None, CHROMA)
        self.assertTrue(capabilities.per_key)

    def test_primary_prefers_a_zone_offering_static(self) -> None:
        methods = {CHROMA: frozenset({"setSpectrum", "setNone"}), LOGO: NAGA_METHODS[LOGO]}
        capabilities = derive_capabilities(methods, None)
        self.assertEqual(capabilities.primary.zone if capabilities.primary else None, "Logo")
        self.assertIn("static", capabilities.effects)
        self.assertEqual([t.interface for t in capabilities.zones], [CHROMA])

    def test_zone_without_static_is_never_a_target(self) -> None:
        zone = {"razer.device.lighting.scroll": frozenset({"setScrollSpectrum", "setScrollNone"})}
        self.assertIsNone(derive_capabilities(zone, None).primary)

    def test_power_interface_is_not_a_lighting_zone(self) -> None:
        power = {"razer.device.lighting.power": frozenset({"setChargeEffect", "setChargeColour"})}
        self.assertEqual(derive_capabilities({**NAGA_METHODS, **power}, (1, 3)).zones[0].zone, "Logo")
        self.assertEqual(len(derive_capabilities({**NAGA_METHODS, **power}, (1, 3)).zones), 1)

    def test_decodes_daemon_read_back(self) -> None:
        self.assertEqual(
            decode_daemon_effect("breathDual", bytes([1, 2, 3, 4, 5, 6, 0, 0, 0]), 1, 1),
            hardware(
                "breathing_dual",
                color={"red": 1, "green": 2, "blue": 3},
                secondary_color={"red": 4, "green": 5, "blue": 6},
            ),
        )
        self.assertEqual(decode_daemon_effect("wave", b"", 1, 2), hardware("wave", direction="left"))
        self.assertIsNone(decode_daemon_effect("wheel", b"", 1, 1))
        self.assertIsNone(decode_daemon_effect("reactive", bytes(9), 9, 1))


class _RecordingBackend:
    """Backend owning exactly one device path and recording its writes."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.effects: list[tuple[str, dict[str, object]]] = []

    def owns(self, device: DiscoveredDevice) -> bool:
        return device.object_path == self.path

    async def capabilities(self, device: DiscoveredDevice) -> LightingCapabilities:
        return derive_capabilities(KEYBOARD_METHODS, None)

    async def prepare_write(self) -> None:
        return None

    def forget(self, object_path: str) -> None:
        return None

    async def apply_effect(self, device, capabilities, effect) -> None:  # type: ignore[no-untyped-def]
        self.effects.append((device.object_path, effect))

    async def apply_brightness(self, device, capabilities, brightness) -> None:  # type: ignore[no-untyped-def]
        return None

    async def read_effect(self, device, capabilities):  # type: ignore[no-untyped-def]
        return None

    async def read_brightness(self, device, capabilities):  # type: ignore[no-untyped-def]
        return None


class BackendRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_is_written_only_by_the_backend_that_owns_it(self) -> None:
        first, second = "/org/razer/device/A", "/net/it247/OpenSynapse/Speaker/B"
        backend_a, backend_b = _RecordingBackend(first), _RecordingBackend(second)
        controller = LightingController([backend_a, backend_b], FakeStore())
        controller.sync_devices([device(first, "Device A", 0x0001), device(second, "Device B", 0x0002)])
        await controller.wait_idle()

        await controller.set_effect(first, hardware("spectrum"))
        await controller.set_effect(second, hardware("spectrum"))
        self.assertEqual([path for path, _ in backend_a.effects], [first])
        self.assertEqual([path for path, _ in backend_b.effects], [second])

        controller.sync_devices([device("/org/razer/device/C", "Device C", 0x0003)])
        with self.assertRaisesRegex(LightingError, "/org/razer/device/C"):
            await controller.set_effect("/org/razer/device/C", hardware("spectrum"))
        await controller.close()

    async def test_when_two_backends_own_a_device_the_first_one_writes(self) -> None:
        path = "/org/razer/device/A"
        first, second = _RecordingBackend(path), _RecordingBackend(path)
        controller = LightingController([first, second], FakeStore())
        controller.sync_devices([device(path, "Device A", 0x0001)])
        await controller.wait_idle()

        await controller.set_effect(path, hardware("spectrum"))
        self.assertEqual([p for p, _ in first.effects], [path])
        self.assertEqual(second.effects, [])
        await controller.close()


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.transport = FakeTransport()
        self.store = FakeStore()
        self.sleeps: list[float] = []
        self.release = asyncio.Event()

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            await self.release.wait()

        self.controller = LightingController(
            [OpenRazerLightingBackend(self.transport)], self.store, debounce=0.5, sleep=sleep
        )
        self.changes: list[str] = []
        self.controller.add_change_listener(self.changes.append)
        await self.controller.start()

    async def asyncTearDown(self) -> None:
        await self.controller.close()

    async def connect(self, *devices: DiscoveredDevice) -> None:
        self.controller.sync_devices(devices)
        await self.controller.wait_idle()

    async def test_set_effect_disables_daemon_sync_applies_zones_and_persists(self) -> None:
        self.store.data[("Razer Naga V2 Pro (Docked)", 0x00A8)] = (None, 60)
        await self.connect(*DEVICES)
        self.transport.calls.clear()
        self.transport.effect_sync = True  # the daemon re-enables it for re-attached devices

        await self.controller.set_effect(NAGA, hardware("static", color=RED))

        self.assertEqual(self.transport.calls[0], ("sync", False))
        self.assertEqual(
            self.transport.writes(NAGA),
            [(CHROMA, "setStatic", 255, 0, 0), (LOGO, "setLogoStatic", 255, 0, 0)],
        )
        self.assertEqual(
            self.store.saves[-1], ("Razer Naga V2 Pro (Docked)", 0x00A8, hardware("static", color=RED), 60)
        )
        self.assertEqual(self.changes[-1], NAGA)

    async def test_rejected_effect_writes_and_saves_nothing(self) -> None:
        await self.connect(*DEVICES)
        self.transport.calls.clear()
        with self.assertRaises(LightingError):
            await self.controller.set_effect(DOCK, hardware("reactive", color=RED, speed=2))
        with self.assertRaisesRegex(LightingError, "not connected"):
            await self.controller.set_effect("/org/razer/device/GONE", hardware("spectrum"))
        self.assertEqual((self.transport.calls, self.store.saves), ([], []))

    async def test_per_key_sends_frame_then_commits_and_reads_back(self) -> None:
        await self.connect(*DEVICES)
        self.transport.reads[(DOCK, "getEffect")] = "spectrum"
        self.transport.calls.clear()
        effect = {"type": "per_key", "background": BLUE, "cells": [{"row": 0, "col": 7, "color": RED}]}

        await self.controller.set_effect(DOCK, effect)

        frame = bytes([0, 0, 7]) + bytes([0, 0, 255]) * 7 + bytes([255, 0, 0])
        self.assertEqual(
            self.transport.writes(DOCK), [(CHROMA, "setKeyRow", frame), (CHROMA, "setCustom")]
        )
        lighting = await self.controller.get_lighting(DOCK)
        self.assertEqual(lighting["effect"], effect)
        self.assertEqual(lighting["matrix"], {"rows": 1, "cols": 8})
        self.assertTrue(lighting["per_key"])

        # Another client switching the daemon effect invalidates the remembered frame.
        self.transport.reads[(DOCK, "getEffect")] = "static"
        self.transport.reads[(DOCK, "getEffectColors")] = bytes([9, 8, 7, 0, 0, 0, 0, 0, 0])
        lighting = await self.controller.get_lighting(DOCK)
        self.assertEqual(lighting["effect"], hardware("static", color={"red": 9, "green": 8, "blue": 7}))

    async def test_brightness_is_validated_applied_as_double_and_persisted(self) -> None:
        await self.connect(*DEVICES)
        self.transport.calls.clear()
        with self.assertRaises(LightingError):
            await self.controller.set_brightness(KB, 101)
        await self.controller.set_brightness(NAGA, 40)
        self.assertEqual(
            self.transport.writes(NAGA),
            [(BRIGHTNESS, "setBrightness", 40.0), (LOGO, "setLogoBrightness", 40.0)],
        )
        self.assertEqual(self.store.saves[-1][2:], (None, 40))

    async def test_get_lighting_reads_daemon_state(self) -> None:
        await self.connect(*DEVICES)
        self.transport.reads.update(
            {
                (KB, "getEffect"): "reactive",
                (KB, "getEffectColors"): bytes([0, 255, 0, 0, 0, 0, 0, 0, 0]),
                (KB, "getEffectSpeed"): 3,
                (KB, "getWaveDir"): 1,
                (KB, "getBrightness"): 74.6,
            }
        )
        lighting = await self.controller.get_lighting(KB)
        self.assertEqual(lighting["brightness"], 75)
        self.assertEqual(lighting["effect"], hardware("reactive", color={"red": 0, "green": 255, "blue": 0}, speed=3))
        self.assertEqual(lighting["matrix"], {"rows": 8, "cols": 23})
        self.assertEqual(len(lighting["effects"]), 13)

    async def test_get_lighting_falls_back_to_stored_values(self) -> None:
        self.store.data[("Razer Mouse Dock Pro", 0x00A4)] = (hardware("wave", direction="right"), 30)
        await self.connect(*DEVICES)
        lighting = await self.controller.get_lighting(DOCK)
        self.assertEqual((lighting["effect"], lighting["brightness"]), (hardware("wave", direction="right"), 30))

    async def test_connect_restores_stored_lighting_and_a_failing_device_does_not_block(self) -> None:
        self.store.data[("Razer BlackWidow V4 Pro", 0x028D)] = (hardware("static", color=RED), 50)
        self.store.data[("Razer Mouse Dock Pro", 0x00A4)] = (hardware("spectrum"), None)
        self.transport.failing.add(KB)

        with self.assertLogs("open_synapse.lighting", "WARNING") as logs:
            await self.connect(*DEVICES)

        self.assertEqual(self.transport.writes(DOCK), [(CHROMA, "setSpectrum")])
        self.assertEqual(self.transport.writes(NAGA), [])
        self.assertIn("Device or resource busy", "\n".join(logs.output))
        self.assertNotIn("Traceback", "\n".join(logs.output))
        self.assertEqual(self.store.saves, [])

    async def test_reconnect_reapplies_and_unchanged_poll_does_not(self) -> None:
        self.store.data[("Razer Mouse Dock Pro", 0x00A4)] = (hardware("none"), 20)
        await self.connect(*DEVICES)
        await self.connect(*DEVICES)
        expected = [(CHROMA, "setNone"), (BRIGHTNESS, "setBrightness", 20.0)]
        self.assertEqual(self.transport.writes(DOCK), expected)

        await self.connect(DEVICES[0], DEVICES[1])
        await self.connect(*DEVICES)
        self.assertEqual(self.transport.writes(DOCK), expected * 2)

    async def test_invalid_stored_effect_still_restores_brightness(self) -> None:
        self.store.data[("Razer Mouse Dock Pro", 0x00A4)] = (hardware("reactive", color=RED, speed=1), 10)
        with self.assertLogs("open_synapse.lighting", "WARNING"):
            await self.connect(DEVICES[2])
        self.assertEqual(self.transport.writes(DOCK), [(BRIGHTNESS, "setBrightness", 10.0)])

    async def test_profile_changes_are_debounced_into_one_reapply(self) -> None:
        await self.connect(*DEVICES)
        self.store.data[("Razer BlackWidow V4 Pro", 0x028D)] = (hardware("spectrum"), None)
        self.store.data[("Razer Mouse Dock Pro", 0x00A4)] = (hardware("breathing_random"), None)
        self.transport.calls.clear()

        for _ in range(3):
            self.store.fire()
        for _ in range(5):
            await asyncio.sleep(0)
        self.assertEqual(self.sleeps, [0.5, 0.5, 0.5])
        self.assertEqual(self.transport.calls, [])

        self.release.set()
        await self.controller.wait_idle()
        self.assertEqual(self.transport.writes(KB), [(CHROMA, "setSpectrum")])
        self.assertEqual(self.transport.writes(DOCK), [(CHROMA, "setBreathRandom")])

    async def test_apply_all_attempts_every_device_then_reports_failures(self) -> None:
        await self.connect(*DEVICES)
        self.store.data[("Razer BlackWidow V4 Pro", 0x028D)] = (hardware("spectrum"), None)
        self.store.data[("Razer Mouse Dock Pro", 0x00A4)] = (hardware("spectrum"), None)
        self.transport.failing.add(KB)
        with self.assertLogs("open_synapse.lighting", "WARNING"):
            with self.assertRaisesRegex(LightingError, f"{KB}: .*Device or resource busy"):
                await self.controller.apply_all()
        self.assertEqual(self.transport.writes(DOCK), [(CHROMA, "setSpectrum")])

    async def test_device_without_identity_cannot_be_saved(self) -> None:
        anonymous = DiscoveredDevice(object_path=DOCK)
        await self.connect(anonymous)
        with self.assertRaisesRegex(LightingError, "cannot be saved"):
            await self.controller.set_effect(DOCK, hardware("spectrum"))
        self.assertEqual(self.transport.calls, [])

    async def test_close_unsubscribes(self) -> None:
        await self.controller.close()
        self.assertEqual(self.store.callbacks, [])


if __name__ == "__main__":
    unittest.main()
