"""Tests for the ``net.it247.OpenSynapse.Profiles`` D-Bus boundary."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from open_synapse.config import ConfigStorageError
from open_synapse.config_service import ConfigService, ConfigServiceError
from open_synapse.profiles_ipc import (
    INVALID_ARGUMENT_ERROR,
    PROFILES_INTERFACE,
    PROFILES_OBJECT_PATH,
    STORAGE_ERROR,
    ProfilesEndpoint,
    create_profiles_interface,
    dbus_error_name,
    export_profiles,
)
from open_synapse.schema import SchemaValidationError

COMBO = {
    "id": "",
    "name": "Combo",
    "events": [
        {"type": "key_down", "key": "KEY_A"},
        {"type": "key_up", "key": "KEY_A"},
    ],
}

CONTRACT_METHODS = {
    "GetState": ("", "s"),
    "CreateProfile": ("ss", "s"),
    "RenameProfile": ("ss", ""),
    "DeleteProfile": ("s", ""),
    "ActivateProfile": ("s", ""),
    "SetBinding": ("sss", ""),
    "ClearBinding": ("ss", ""),
    "SaveMacro": ("s", "s"),
    "DeleteMacro": ("s", ""),
    "ExportProfile": ("s", "s"),
    "ImportProfile": ("s", "s"),
}


class ServiceTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.service = ConfigService(self.directory / "config.json")
        await self.service.start()


class ProfilesEndpointTests(ServiceTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.endpoint = ProfilesEndpoint(self.service)

    async def test_methods_exchange_contract_json(self) -> None:
        macro_id = await self.endpoint.save_macro(json.dumps(COMBO))
        await self.endpoint.set_binding(
            "hypershift",
            "1532:00a4/BTN_SIDE",
            json.dumps({"type": "macro", "macro_id": macro_id, "mode": "once"}),
        )
        work_id = await self.endpoint.create_profile("Work", "default")
        await self.endpoint.activate_profile(work_id)

        state = json.loads(self.endpoint.get_state())

        self.assertEqual(state["active_profile_id"], work_id)
        self.assertEqual(
            state["profiles"],
            [{"id": "default", "name": "Default"}, {"id": work_id, "name": "Work"}],
        )
        self.assertEqual(
            [(b["layer_id"], b["trigger"], b["action"]) for b in state["bindings"]],
            [
                (
                    "hypershift",
                    "1532:00a4/BTN_SIDE",
                    {"type": "macro", "macro_id": macro_id, "mode": "once"},
                )
            ],
        )
        self.assertEqual(state["macros"], [dict(COMBO, id=macro_id)])

    async def test_export_then_import_creates_a_deduplicated_profile(self) -> None:
        document = self.endpoint.export_profile("default")

        imported_id = await self.endpoint.import_profile(document)
        await self.endpoint.rename_profile(imported_id, "Imported")
        await self.endpoint.delete_profile("default")

        state = json.loads(self.endpoint.get_state())
        self.assertEqual(state["profiles"], [{"id": imported_id, "name": "Imported"}])
        self.assertEqual(state["active_profile_id"], imported_id)

    async def test_malformed_json_arguments_are_rejected_readably(self) -> None:
        cases = {
            "truncated": "{",
            "array": "[]",
            "duplicate keys": '{"type":"disable","type":"disable"}',
            "NaN": '{"type":"text","text":NaN}',
        }
        for label, payload in cases.items():
            with self.subTest(label), self.assertRaises(SchemaValidationError) as raised:
                await self.endpoint.set_binding("base", "1532:028d/KEY_F1", payload)
            self.assertIn("action", str(raised.exception))
        with self.assertRaises(SchemaValidationError):
            await self.endpoint.save_macro("null")
        self.assertEqual(json.loads(self.endpoint.get_state())["bindings"], [])

    async def test_refusals_propagate_as_configuration_errors(self) -> None:
        macro_id = await self.endpoint.save_macro(json.dumps(COMBO))
        await self.endpoint.set_binding(
            "base",
            "1532:028d/KEY_F2",
            json.dumps({"type": "macro", "macro_id": macro_id, "mode": "once"}),
        )

        with self.assertRaises(ConfigServiceError):
            await self.endpoint.delete_macro(macro_id)
        with self.assertRaises(ConfigServiceError):
            await self.endpoint.delete_profile("default")
        with self.assertRaises(ConfigServiceError):
            await self.endpoint.clear_binding("fn", "1532:028d/KEY_F2")


class DBusTranslationTests(unittest.TestCase):
    def test_error_names(self) -> None:
        self.assertEqual(dbus_error_name(SchemaValidationError("x")), INVALID_ARGUMENT_ERROR)
        self.assertEqual(dbus_error_name(ConfigServiceError("x")), INVALID_ARGUMENT_ERROR)
        self.assertEqual(dbus_error_name(ConfigStorageError("x")), STORAGE_ERROR)

    def test_interface_matches_the_contract(self) -> None:
        service = ConfigService(Path(tempfile.gettempdir()) / "unused-open-synapse.json")

        introspection = create_profiles_interface(service).introspect()  # type: ignore[attr-defined]

        self.assertEqual(introspection.name, PROFILES_INTERFACE)
        methods = {
            method.name: (
                "".join(arg.signature for arg in method.in_args),
                "".join(arg.signature for arg in method.out_args),
            )
            for method in introspection.methods
        }
        self.assertEqual(methods, CONTRACT_METHODS)
        self.assertEqual(
            [(signal.name, signal.args) for signal in introspection.signals],
            [("ProfileChanged", [])],
        )


_BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={directory}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


@unittest.skipUnless(shutil.which("dbus-daemon"), "dbus-daemon is not installed")
class PrivateBusTests(ServiceTestCase):
    """Exercise the exported interface over an isolated, private dbus-daemon."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from dbus_next.aio import MessageBus
        from dbus_next.errors import DBusError

        # dbus-next 0.2.3 sends the error reply, then re-raises the DBusError out
        # of its reply callback; keep that already-replied error out of the log.
        loop = asyncio.get_running_loop()

        def ignore_replied_errors(
            event_loop: asyncio.AbstractEventLoop,
            context: dict[str, object],
        ) -> None:
            if not isinstance(context.get("exception"), DBusError):
                event_loop.default_exception_handler(context)

        loop.set_exception_handler(ignore_replied_errors)

        config = self.directory / "bus.conf"
        config.write_text(_BUS_CONFIG.format(directory=self.directory), encoding="utf-8")
        self.daemon = await asyncio.create_subprocess_exec(
            "dbus-daemon",
            f"--config-file={config}",
            "--nofork",
            "--print-address",
            stdout=asyncio.subprocess.PIPE,
        )
        self.addAsyncCleanup(self._stop_daemon)
        assert self.daemon.stdout is not None
        address = (await asyncio.wait_for(self.daemon.stdout.readline(), 10)).decode().strip()
        self.server = await MessageBus(bus_address=address).connect()
        self.client = await MessageBus(bus_address=address).connect()
        self.addAsyncCleanup(self._disconnect)

        await export_profiles(self.server, self.service)
        introspection = await self.client.introspect(
            self.server.unique_name,
            PROFILES_OBJECT_PATH,
        )
        proxy = self.client.get_proxy_object(
            self.server.unique_name,
            PROFILES_OBJECT_PATH,
            introspection,
        )
        self.profiles = proxy.get_interface(PROFILES_INTERFACE)

    async def _disconnect(self) -> None:
        for bus in (self.client, self.server):
            bus.disconnect()
            await bus.wait_for_disconnect()

    async def _stop_daemon(self) -> None:
        if self.daemon.returncode is None:
            self.daemon.terminate()
        await self.daemon.wait()

    async def test_calls_signals_and_errors_over_the_bus(self) -> None:
        from dbus_next.errors import DBusError

        changed = asyncio.Event()
        self.profiles.on_profile_changed(changed.set)

        await self.profiles.call_set_binding(
            "base",
            "1532:028d/KEY_F3",
            json.dumps({"type": "text", "text": "hello"}),
        )
        await asyncio.wait_for(changed.wait(), 10)

        state = json.loads(await self.profiles.call_get_state())
        self.assertEqual(
            state["bindings"][0]["action"],
            {"type": "text", "text": "hello"},
        )

        with self.assertRaises(DBusError) as raised:
            await self.profiles.call_set_binding("base", "KEY_F3", json.dumps({"type": "disable"}))
        self.assertEqual(raised.exception.type, INVALID_ARGUMENT_ERROR)
        self.assertIn("1532:028d/KEY_F1", raised.exception.text)
        self.assertNotIn("Traceback", raised.exception.text)

        with self.assertRaises(DBusError) as raised:
            await self.profiles.call_delete_profile("default")
        self.assertEqual(raised.exception.text, "the last profile cannot be deleted")

        imported_id = await self.profiles.call_import_profile(
            await self.profiles.call_export_profile("default")
        )
        self.assertIn(imported_id, self.service.active_state_json())


if __name__ == "__main__":
    unittest.main()
