"""Boundary coverage for the ``net.it247.OpenSynapse.Input`` D-Bus interface."""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable

from dbus_next.errors import DBusError
from dbus_next.service import ServiceInterface

from open_synapse.input_engine import InputArgumentError, InputEngineError
from open_synapse.input_ipc import (
    ERROR_FAILED,
    ERROR_INVALID,
    INPUT_INTERFACE,
    INPUT_OBJECT_PATH,
    create_input_interface,
    export_input,
)


class StubEngine:
    def __init__(self) -> None:
        self.listeners: list[Callable[[list[dict[str, object]]], None]] = []
        self.calls: list[tuple[str, object]] = []
        self.error: Exception | None = None

    def add_recording_listener(self, callback: Callable[[list[dict[str, object]]], None]) -> Callable[[], None]:
        self.listeners.append(callback)
        return lambda: None

    def list_devices(self) -> list[dict[str, object]]:
        return [{"usb_id": "1532:028d", "name": "BlackWidow", "kind": "keyboard",
                 "device_path": "/org/razer/device/kbd", "triggers": ["KEY_A"], "grabbed": False}]

    def status(self) -> dict[str, object]:
        return {"enabled": True, "grabbed": [], "recording": False,
                "failsafe": {"chord": ["KEY_ESC"], "hold_seconds": 3}, "error": None}

    def set_enabled(self, enabled: bool) -> None:
        self.calls.append(("set_enabled", enabled))

    async def capture_next_trigger(self, timeout_ms: int) -> str:
        self._raise()
        self.calls.append(("capture", timeout_ms))
        return "1532:00a4/BTN_SIDE"

    def start_recording(self) -> None:
        self._raise()
        self.calls.append(("start_recording", None))

    def stop_recording(self) -> list[dict[str, object]]:
        self._raise()
        return [{"type": "key_down", "key": "KEY_A"}]

    def cancel_recording(self) -> None:
        self.calls.append(("cancel_recording", None))

    async def play_macro(self, macro_id: str) -> None:
        self._raise()
        self.calls.append(("play", macro_id))

    def stop_macros(self) -> None:
        self.calls.append(("stop_macros", None))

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


class InputInterfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.engine = StubEngine()
        self.interface = create_input_interface(self.engine)  # type: ignore[arg-type]
        self.methods = {m.name: m for m in ServiceInterface._get_methods(self.interface)}

    async def call(self, name: str, *arguments: object) -> object:
        result = self.methods[name].fn(self.interface, *arguments)
        if hasattr(result, "__await__"):
            result = await result
        return result

    def test_signatures_match_the_contract(self) -> None:
        self.assertEqual(self.interface.name, INPUT_INTERFACE)  # type: ignore[attr-defined]
        self.assertEqual(
            {name: (m.in_signature, m.out_signature) for name, m in self.methods.items()},
            {"ListInputDevices": ("", "s"), "GetEngineStatus": ("", "s"),
             "SetEngineEnabled": ("b", ""), "CaptureNextTrigger": ("u", "s"),
             "StartRecording": ("", ""), "StopRecording": ("", "s"), "CancelRecording": ("", ""),
             "PlayMacro": ("s", ""), "StopMacros": ("", "")},
        )
        signals = {s.name: s.signature for s in ServiceInterface._get_signals(self.interface)}
        self.assertEqual(signals, {"RecordingProgress": "s"})
        self.assertEqual(len(self.engine.listeners), 1)

    async def test_methods_forward_and_encode(self) -> None:
        devices = json.loads(str(await self.call("ListInputDevices")))
        self.assertEqual(devices[0]["device_path"], "/org/razer/device/kbd")
        self.assertEqual(json.loads(str(await self.call("GetEngineStatus")))["enabled"], True)
        await self.call("SetEngineEnabled", False)
        self.assertEqual(await self.call("CaptureNextTrigger", 5000), "1532:00a4/BTN_SIDE")
        await self.call("StartRecording")
        self.assertEqual(json.loads(str(await self.call("StopRecording"))),
                         [{"type": "key_down", "key": "KEY_A"}])
        await self.call("CancelRecording")
        await self.call("PlayMacro", "m1")
        await self.call("StopMacros")
        self.assertEqual(self.engine.calls, [
            ("set_enabled", False), ("capture", 5000), ("start_recording", None),
            ("cancel_recording", None), ("play", "m1"), ("stop_macros", None)])

    async def test_errors_become_readable_dbus_errors(self) -> None:
        self.engine.error = InputArgumentError("unknown macro 'x'")
        with self.assertRaises(DBusError) as invalid:
            await self.call("PlayMacro", "x")
        self.assertEqual((invalid.exception.type, invalid.exception.text),
                         (ERROR_INVALID, "unknown macro 'x'"))
        self.engine.error = InputEngineError("a macro recording is already in progress")
        with self.assertRaises(DBusError) as failed:
            await self.call("StartRecording")
        self.assertEqual(failed.exception.type, ERROR_FAILED)

    async def test_export_uses_application_path_without_requesting_name(self) -> None:
        bus = FakeBus()
        interface = await export_input(bus, self.engine)  # type: ignore[arg-type]
        self.assertEqual(bus.exported, [(INPUT_OBJECT_PATH, interface)])
        self.assertEqual(INPUT_OBJECT_PATH, "/net/it247/OpenSynapse")
        self.assertEqual(bus.requested, [])


if __name__ == "__main__":
    unittest.main()
