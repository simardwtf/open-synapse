"""Boundary coverage for the ``net.it247.OpenSynapse.Lighting`` D-Bus interface."""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable

from dbus_next.errors import DBusError
from dbus_next.service import ServiceInterface

from open_synapse.lighting import LightingError, LightingTransportError
from open_synapse.lighting_ipc import (
    ERROR_FAILED,
    ERROR_INVALID,
    LIGHTING_INTERFACE,
    LIGHTING_OBJECT_PATH,
    create_lighting_interface,
    export_lighting,
)


class StubController:
    def __init__(self) -> None:
        self.listeners: list[Callable[[str], None]] = []
        self.effects: list[tuple[str, object]] = []
        self.brightness: list[tuple[str, object]] = []
        self.applied = 0
        self.error: Exception | None = None

    def add_change_listener(self, callback: Callable[[str], None]) -> None:
        self.listeners.append(callback)

    async def get_lighting(self, object_path: str) -> dict[str, object]:
        self._raise()
        return {"device_path": object_path, "brightness": 75, "effect": None,
                "effects": [], "matrix": None, "per_key": False}

    async def set_effect(self, object_path: str, effect: object) -> None:
        self._raise()
        self.effects.append((object_path, effect))

    async def set_brightness(self, object_path: str, percent: object) -> None:
        self._raise()
        self.brightness.append((object_path, percent))

    async def apply_all(self) -> None:
        self._raise()
        self.applied += 1

    def _raise(self) -> None:
        if self.error is not None:
            raise self.error


class FakeBus:
    def __init__(self) -> None:
        self.exported: list[tuple[str, object]] = []
        self.requested: list[str] = []

    def export(self, path: str, interface: object) -> None:
        self.exported.append((path, interface))

    async def request_name(self, name: str) -> None:
        self.requested.append(name)


class LightingInterfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.controller = StubController()
        self.interface = create_lighting_interface(self.controller)  # type: ignore[arg-type]
        self.methods = {m.name: m for m in ServiceInterface._get_methods(self.interface)}

    async def call(self, name: str, *arguments: object) -> object:
        return await self.methods[name].fn(self.interface, *arguments)

    def test_signatures_match_the_contract(self) -> None:
        self.assertEqual(self.interface.name, LIGHTING_INTERFACE)  # type: ignore[attr-defined]
        self.assertEqual(
            {name: (m.in_signature, m.out_signature) for name, m in self.methods.items()},
            {"GetLighting": ("s", "s"), "SetEffect": ("ss", ""), "SetBrightness": ("su", ""), "ApplyAll": ("", "")},
        )
        signals = {s.name: s.signature for s in ServiceInterface._get_signals(self.interface)}
        self.assertEqual(signals, {"LightingChanged": "s"})
        self.assertEqual(len(self.controller.listeners), 1)

    async def test_methods_forward_decoded_arguments(self) -> None:
        payload = await self.call("GetLighting", "/org/razer/device/A")
        self.assertEqual(json.loads(str(payload))["device_path"], "/org/razer/device/A")
        await self.call("SetEffect", "/org/razer/device/A", '{"type":"per_key","background":null,"cells":[]}')
        await self.call("SetBrightness", "/org/razer/device/A", 30)
        await self.call("ApplyAll")
        self.assertEqual(
            self.controller.effects,
            [("/org/razer/device/A", {"type": "per_key", "background": None, "cells": []})],
        )
        self.assertEqual(self.controller.brightness, [("/org/razer/device/A", 30)])
        self.assertEqual(self.controller.applied, 1)

    async def test_errors_become_readable_dbus_errors(self) -> None:
        with self.assertRaises(DBusError) as invalid_json:
            await self.call("SetEffect", "/org/razer/device/A", "{nope")
        self.assertEqual(invalid_json.exception.type, ERROR_INVALID)
        self.assertIn("not valid JSON", invalid_json.exception.text)

        self.controller.error = LightingError("effect.speed must be from 1 through 4; got 9")
        with self.assertRaises(DBusError) as invalid:
            await self.call("SetEffect", "/org/razer/device/A", "{}")
        self.assertEqual((invalid.exception.type, invalid.exception.text),
                         (ERROR_INVALID, "effect.speed must be from 1 through 4; got 9"))

        self.controller.error = LightingTransportError("OpenRazer setStatic failed: busy")
        with self.assertRaises(DBusError) as failed:
            await self.call("ApplyAll")
        self.assertEqual(failed.exception.type, ERROR_FAILED)

    async def test_export_uses_application_path_without_requesting_name(self) -> None:
        bus = FakeBus()
        interface = await export_lighting(bus, self.controller)  # type: ignore[arg-type]
        self.assertEqual(bus.exported, [(LIGHTING_OBJECT_PATH, interface)])
        self.assertEqual(LIGHTING_OBJECT_PATH, "/net/it247/OpenSynapse")
        self.assertEqual(bus.requested, [])


if __name__ == "__main__":
    unittest.main()
