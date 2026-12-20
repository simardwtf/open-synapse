"""daemon.serve wiring of the OpenRGB speaker source, with every collaborator replaced by a recorder."""

from __future__ import annotations

import unittest
from unittest import mock

from open_synapse import daemon
from open_synapse.openrazer import DiscoveredDevice


class _Stop(Exception):
    """Ends the daemon loop after the scripted iterations."""


RAZER = DiscoveredDevice(object_path="/org/razer/device/kbd", name="Keyboard", usb_pid=1)
SPEAKER = DiscoveredDevice(object_path="/net/it247/OpenSynapse/openrgb/abc", name="Speaker", usb_pid=0x054A)
NATIVE_SPEAKER = DiscoveredDevice(
    object_path="/org/razer/device/leviathan", name="Razer Leviathan V2 X", usb_vid=0x1532, usb_pid=0x054A
)


class ServeWiringTests(unittest.IsolatedAsyncioTestCase):
    async def run_serve(
        self, watcher_devices: tuple[DiscoveredDevice, ...]
    ) -> tuple[list[object], dict[str, object]]:
        events: list[object] = []
        scripted = [(SPEAKER,), (), (SPEAKER,)]  # what the source reports after each refresh
        made: dict[str, object] = {}

        def record(name: str):  # noqa: ANN202
            async def call(*_args: object) -> None:
                events.append(name)

            return call

        class Transport:
            bus = object()

            @classmethod
            async def connect(cls) -> "Transport":
                return cls()

            def disconnect(self) -> None:
                events.append("transport.disconnect")

        class Watcher:
            def __init__(self, transport: object, poll_interval: float) -> None:
                self.current_devices = watcher_devices

        class Client:
            pass

        class Source:
            def __init__(self, client: object, *, usb_state: object) -> None:
                made["source"], made["client"], made["usb_state"] = self, client, usb_state
                self.current_devices: tuple[DiscoveredDevice, ...] = ()

            async def start(self) -> None:
                made["usb_state_result"] = made["usb_state"]()  # type: ignore[operator]
                events.append("source.start")

            async def close(self) -> None:
                events.append("source.close")

        class Lighting:
            def __init__(self, backends: list[object], store: object) -> None:
                made["backends"] = backends

            start = record("lighting.start")
            close = record("lighting.close")

            def sync_devices(self, devices: tuple[DiscoveredDevice, ...]) -> None:
                events.append(("sync", devices))

        class State:
            def __init__(self, peripherals: object) -> None:
                self.refreshes = 0

            async def refresh(self) -> str:
                events.append("state.refresh")
                if self.refreshes == len(scripted):
                    raise _Stop
                made["source"].current_devices = scripted[self.refreshes]  # type: ignore[attr-defined]
                self.refreshes += 1
                return "[]"

        class Engine:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            start = record("engine.start")
            stop = record("engine.stop")

        class Config:
            start = record("config.start")

        def hub(provider: object, camera: object, audio: object, **kwargs: object) -> object:
            made["hub_kwargs"] = kwargs
            return object()

        def backend(label: str):  # noqa: ANN202
            def build(*args: object) -> tuple[str, tuple[object, ...]]:
                return (label, args)

            return build

        with (
            mock.patch.object(daemon, "DBusNextTransport", Transport),
            mock.patch.object(daemon, "DeviceWatcher", Watcher),
            mock.patch.object(daemon, "OpenRazerDeviceProvider", lambda *_a: object()),
            mock.patch.object(daemon, "CameraController", lambda: object()),
            mock.patch.object(daemon, "LeviathanAudio", lambda: object()),
            mock.patch.object(daemon, "PeripheralHub", hub),
            mock.patch.object(daemon, "OpenRgbClient", Client),
            mock.patch.object(daemon, "OpenRgbSpeakerSource", Source),
            mock.patch.object(daemon, "OpenRazerLightingBackend", backend("openrazer")),
            mock.patch.object(daemon, "OpenRgbLightingBackend", backend("openrgb")),
            mock.patch.object(daemon, "LightingController", Lighting),
            mock.patch.object(daemon, "DeviceManagerState", State),
            mock.patch.object(daemon, "ConfigService", Config),
            mock.patch.object(daemon, "InputEngine", Engine),
            mock.patch.object(daemon, "export_profiles", record("export:profiles")),
            mock.patch.object(daemon, "export_lighting", record("export:lighting")),
            mock.patch.object(daemon, "export_input", record("export:input")),
            mock.patch.object(daemon, "export_device_manager", record("export:devices")),
            mock.patch.object(daemon, "find_usb_device", lambda vid, pid: (vid, pid)),
        ):
            with self.assertRaises(_Stop):
                await daemon.serve(poll_interval=0)
        return events, made

    async def test_speaker_source_is_started_sampled_every_iteration_and_closed_in_order(self) -> None:
        events, made = await self.run_serve((RAZER,))
        source, client = made["source"], made["client"]
        # One client and one source feed both the hub and the lighting backend.
        self.assertIs(made["hub_kwargs"]["openrgb"], source)  # type: ignore[index]
        razer_backend, openrgb_backend = made["backends"]  # type: ignore[misc]
        self.assertEqual(razer_backend[0], "openrazer")
        self.assertEqual(openrgb_backend, ("openrgb", (client, source)))
        # The source looks for exactly the speaker's USB id.
        self.assertEqual(made["usb_state_result"], (0x1532, 0x054A))
        # Detection runs in the background: the source starts before the first refresh,
        # and the bus interfaces are exported right after it.
        self.assertLess(events.index("source.start"), events.index("state.refresh"))
        self.assertLess(events.index("state.refresh"), events.index("export:devices"))
        # The initial sync and every loop iteration sample the source afresh.
        self.assertEqual(
            [event[1] for event in events if isinstance(event, tuple)],
            [(RAZER, SPEAKER), (RAZER,), (RAZER, SPEAKER)],
        )
        # Shutdown: engine, lighting, then the source (which closes the client), then the bus.
        self.assertEqual(
            events[-4:], ["engine.stop", "lighting.close", "source.close", "transport.disconnect"]
        )

    async def test_openrazer_leviathan_wins_lighting_over_the_openrgb_speaker(self) -> None:
        events, _ = await self.run_serve((RAZER, NATIVE_SPEAKER))
        self.assertEqual(
            [event[1] for event in events if isinstance(event, tuple)],
            [(RAZER, NATIVE_SPEAKER)] * 3,
        )


if __name__ == "__main__":
    unittest.main()
