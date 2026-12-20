"""OpenRGB speaker source and lighting backend against fakes and a temp sysfs tree."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from open_synapse.ipc import encode_device_snapshots
from open_synapse.lighting import LightingController, LightingError, LightingTransportError
from open_synapse.openrgb import (
    OpenRgbError,
    OpenRgbListUnstableError,
    OrgbController,
    OrgbMode,
    parse_layout,
)
from open_synapse.openrgb_lighting import (
    OPENRGB_PATH_PREFIX,
    STATUS_OPENRGB_AMBIGUOUS,
    STATUS_OPENRGB_SERVER_DOWN,
    STATUS_OPENRGB_SPEAKER_NOT_DETECTED,
    OpenRgbLightingBackend,
    OpenRgbSpeakerSource,
    find_usb_device,
    hidraw_usb_ids,
)

from openrgb_support import leviathan_body

SPEAKER_PATH = OPENRGB_PATH_PREFIX + "dc3b381138e97414"  # sha256 of the fixture serial, 16 hex digits
OLD_USB = (1, 15)
NEW_USB = (1, 16)

# The six modes of the real speaker (fixture), as OrgbMode literals.
DIRECT = OrgbMode(0, "Direct", 0, 0x30, 0, 0, 0, 255, 0, 0, 0, 255, 0, 1, ())
OFF = OrgbMode(1, "Off", 1, 0x00, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, ())
STATIC = OrgbMode(2, "Static", 2, 0x50, 0, 0, 0, 255, 1, 1, 0, 255, 0, 2, ((0, 0, 0),))
BREATHING = OrgbMode(3, "Breathing", 3, 0xD0, 0, 0, 0, 255, 1, 2, 0, 255, 0, 2, ((0, 0, 0),))
SPECTRUM = OrgbMode(4, "Spectrum Cycle", 4, 0x10, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, ())
WAVE = OrgbMode(5, "Wave", 5, 0x12, 0, 0, 0, 255, 0, 0, 0, 255, 1, 0, ())

GREEN = {"red": 0, "green": 255, "blue": 0}


def effect(name: str, **overrides: object) -> dict[str, object]:
    document: dict[str, object] = {
        "type": "hardware",
        "effect": name,
        "color": None,
        "secondary_color": None,
        "speed": None,
        "direction": None,
    }
    document.update(overrides)
    return document


def speaker_controller(**overrides: object) -> OrgbController:
    controller = parse_layout(0, leviathan_body(), 5).controller
    assert controller.modes == (DIRECT, OFF, STATIC, BREATHING, SPECTRUM, WAVE)
    return dataclasses.replace(controller, **overrides)


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeClient:
    """Stands in for OpenRgbClient: scripted controller lists, recorded writes."""

    def __init__(self, controllers: tuple[OrgbController, ...] = ()) -> None:
        self.controllers = controllers
        self.error: Exception | None = None
        self.rescan_error: Exception | None = None
        self.rescans = 0
        self.updates: list[tuple[int, OrgbMode]] = []
        self.update_error: Exception | None = None
        self.listeners: list[Callable[[], None]] = []
        self.events: list[str] = []
        self.on_rescan: Callable[[], None] | None = None

    def add_list_changed_listener(self, callback: Callable[[], None]) -> None:
        self.listeners.append(callback)

    def broadcast_list_updated(self) -> None:
        for callback in self.listeners:
            callback()

    async def list_controllers(self) -> tuple[OrgbController, ...]:
        if self.error is not None:
            raise self.error
        return self.controllers

    async def rescan(self) -> None:
        if self.rescan_error is not None:
            raise self.rescan_error
        self.rescans += 1
        if self.on_rescan is not None:
            self.on_rescan()

    async def update_mode(self, index: int, mode: OrgbMode) -> None:
        if self.update_error is not None:
            raise self.update_error
        self.updates.append((index, mode))

    async def close(self) -> None:
        self.events.append("client closed")


class FakeStore:
    def __init__(self, effect: dict[str, object] | None, brightness: int | None) -> None:
        self.saved = (effect, brightness)

    async def load_lighting(self, model: str, pid: int):
        assert (model, pid) == ("Razer Leviathan V2 X", 0x054A)
        return self.saved

    async def save_lighting(self, model, pid, effect, brightness) -> None:
        self.saved = (effect, brightness)

    def subscribe_profile_changes(self, callback):
        return lambda: None


class SysfsCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.sysfs = Path(temporary.name)

    def add_hidraw(self, number: int, bus: str, vid: int, pid: int) -> None:
        directory = self.sysfs / "class" / "hidraw" / f"hidraw{number}" / "device"
        directory.mkdir(parents=True)
        (directory / "uevent").write_text(
            f"DRIVER=hid-generic\nHID_ID={bus}:{vid:08X}:{pid:08X}\nHID_NAME=x\n"
        )

    def add_usb(self, name: str, vid: int, pid: int, bus: int, device: int) -> None:
        directory = self.sysfs / "bus" / "usb" / "devices" / name
        directory.mkdir(parents=True)
        (directory / "idVendor").write_text(f"{vid:04x}\n")
        (directory / "idProduct").write_text(f"{pid:04x}\n")
        (directory / "busnum").write_text(f"{bus}\n")
        (directory / "devnum").write_text(f"{device}\n")


class SysfsHelperTests(SysfsCase):
    def test_hidraw_resolves_to_usb_ids(self) -> None:
        self.add_hidraw(13, "0003", 0x1532, 0x054A)
        self.assertEqual(hidraw_usb_ids("HID: /dev/hidraw13", self.sysfs), (0x1532, 0x054A))

    def test_hidraw_that_does_not_resolve_gives_none(self) -> None:
        self.add_hidraw(13, "0003", 0x1532, 0x054A)
        self.assertIsNone(hidraw_usb_ids("HID: /dev/hidraw14", self.sysfs))
        self.assertIsNone(hidraw_usb_ids("I2C: /dev/i2c-4, address 0x67", self.sysfs))
        self.assertIsNone(hidraw_usb_ids("HID: /dev/hidraw13/../hidraw13", self.sysfs))

    def test_non_usb_bus_does_not_count(self) -> None:
        self.add_hidraw(7, "0005", 0x1532, 0x054A)  # Bluetooth HID
        self.assertIsNone(hidraw_usb_ids("HID: /dev/hidraw7", self.sysfs))

    def test_find_usb_device_single_match(self) -> None:
        self.add_usb("1-2", 0x1532, 0x054A, 1, 15)
        self.add_usb("1-3", 0x1532, 0x0001, 1, 4)
        self.assertEqual(find_usb_device(0x1532, 0x054A, self.sysfs), (1, 15))

    def test_find_usb_device_no_match(self) -> None:
        self.add_usb("1-3", 0x1532, 0x0001, 1, 4)
        self.assertIsNone(find_usb_device(0x1532, 0x054A, self.sysfs))
        self.assertIsNone(find_usb_device(0x1532, 0x054A, self.sysfs / "missing"))

    def test_find_usb_device_returns_first_of_two(self) -> None:
        self.add_usb("2-1", 0x1532, 0x054A, 2, 9)
        self.add_usb("1-4", 0x1532, 0x054A, 1, 22)
        self.add_usb("1-4:1.0", 0x1532, 0x054A, 7, 7)  # an interface directory is not a device
        self.assertEqual(find_usb_device(0x1532, 0x054A, self.sysfs), (1, 22))


class SourceCase(SysfsCase):
    async def asyncSetUp(self) -> None:
        self.add_hidraw(13, "0003", 0x1532, 0x054A)
        self.client = FakeClient((speaker_controller(),))
        self.clock = Clock()
        self.usb: tuple[int, int] | None = OLD_USB
        self.sleeps: list[float] = []
        self.source = self.make_source()

    def make_source(self) -> OpenRgbSpeakerSource:
        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            await asyncio.sleep(0)

        return OpenRgbSpeakerSource(
            self.client,  # type: ignore[arg-type]
            usb_state=lambda: self.usb,
            clock=self.clock,
            sleep=sleep,
            sysfs_root=self.sysfs,
        )

    async def poll(self, advance: float = 5.0) -> None:
        self.clock.advance(advance)
        await self.source.poll()


class AllowlistTests(SourceCase):
    async def test_speaker_is_exposed_as_a_hub_snapshot(self) -> None:
        await self.source.poll()
        self.assertIsNone(self.source.status)
        self.assertEqual(
            list(self.source.snapshots()),
            [
                {
                    "path": SPEAKER_PATH,
                    "name": "Razer Leviathan V2 X",
                    "vid": 0x1532,
                    "pid": 0x054A,
                    "serial": "SPEAKERFAKE0001",
                    "firmware": "v1.7",
                    "capabilities": ["brightness", "hardware_lighting"],
                }
            ],
        )
        self.assertEqual(
            json.loads(encode_device_snapshots(self.source.snapshots()))[0]["path"], SPEAKER_PATH
        )
        device = self.source.current_devices[0]
        self.assertEqual((device.object_path, device.usb_vid, device.usb_pid), (SPEAKER_PATH, 0x1532, 0x054A))

    async def test_controller_on_another_usb_id_is_not_exposed(self) -> None:
        self.add_hidraw(2, "0003", 0x1532, 0x0001)
        self.client.controllers = (speaker_controller(location="HID: /dev/hidraw2"),)
        await self.source.poll()
        self.assertEqual(self.source.current_devices, ())
        self.assertEqual(list(self.source.snapshots()), [])
        self.assertEqual(self.source.status, STATUS_OPENRGB_SPEAKER_NOT_DETECTED)

    async def test_controller_that_does_not_resolve_is_not_exposed(self) -> None:
        self.client.controllers = (speaker_controller(location="HID: /dev/hidraw99"),)
        await self.source.poll()
        self.assertEqual(self.source.current_devices, ())
        self.assertEqual(self.source.status, STATUS_OPENRGB_SPEAKER_NOT_DETECTED)

    async def test_two_matching_controllers_are_both_withheld(self) -> None:
        self.add_hidraw(14, "0003", 0x1532, 0x054A)
        self.client.controllers = (
            speaker_controller(),
            speaker_controller(index=1, location="HID: /dev/hidraw14", serial="OTHER"),
        )
        await self.source.poll()
        self.assertEqual(self.source.current_devices, ())
        self.assertEqual(self.source.status, STATUS_OPENRGB_AMBIGUOUS)

    async def test_only_the_speaker_is_exposed_among_other_controllers(self) -> None:
        self.add_hidraw(2, "0003", 0x1532, 0x0001)
        self.client.controllers = (
            speaker_controller(index=0, location="HID: /dev/hidraw2", serial="KEYBOARD"),
            speaker_controller(index=1),
        )
        await self.source.poll()
        self.assertEqual([d.object_path for d in self.source.current_devices], [SPEAKER_PATH])
        self.assertEqual(self.source.controller_for(SPEAKER_PATH).index, 1)

    async def test_blank_firmware_is_reported_as_not_reported_and_the_hub_accepts_it(self) -> None:
        self.client.controllers = (speaker_controller(version="  "),)
        await self.source.poll()
        self.assertEqual(self.source.snapshots()[0]["firmware"], "Not reported")
        json.loads(encode_device_snapshots(self.source.snapshots()))

    async def test_empty_serial_hashes_a_constant(self) -> None:
        self.client.controllers = (speaker_controller(serial=""),)
        await self.source.poll()
        path = self.source.current_devices[0].object_path
        self.assertTrue(path.startswith(OPENRGB_PATH_PREFIX))
        self.assertEqual(self.source.current_devices[0].serial, "Not reported")
        json.loads(encode_device_snapshots(self.source.snapshots()))  # hub accepts it


class StatusTests(SourceCase):
    async def test_server_down_status_and_recovery(self) -> None:
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            await self.source.poll()
            self.client.error = OpenRgbError("cannot connect to OpenRGB")
            await self.poll()
            self.assertEqual(self.source.status, STATUS_OPENRGB_SERVER_DOWN)
            self.assertEqual(self.source.current_devices, ())
            self.client.error = None
            await self.poll()
            self.assertIsNone(self.source.status)
            self.assertEqual(len(self.source.current_devices), 1)

    async def test_status_while_the_speaker_is_absent(self) -> None:
        self.client.controllers = ()
        await self.source.poll()
        self.assertEqual(self.source.status, STATUS_OPENRGB_SPEAKER_NOT_DETECTED)

    async def test_a_single_empty_list_does_not_withdraw_the_speaker(self) -> None:
        await self.source.poll()
        self.client.controllers = ()
        await self.poll()
        self.assertEqual(len(self.source.current_devices), 1)
        self.assertIsNone(self.source.status)
        await self.poll()  # still empty: now it is real
        self.assertEqual(self.source.current_devices, ())
        self.assertEqual(self.source.status, STATUS_OPENRGB_SPEAKER_NOT_DETECTED)

    async def test_empty_answers_are_not_consecutive_across_a_good_list(self) -> None:
        await self.source.poll()
        self.client.controllers = ()
        await self.poll()
        self.client.controllers = (speaker_controller(),)
        await self.poll()
        self.client.controllers = ()
        await self.poll()
        self.assertEqual(len(self.source.current_devices), 1)

    async def test_a_list_that_keeps_changing_is_retried_not_server_down(self) -> None:
        await self.source.poll()
        self.client.error = OpenRgbListUnstableError("list unstable")
        await self.poll()
        self.assertIsNone(self.source.status)
        self.assertEqual(len(self.source.current_devices), 1)
        self.client.error = None
        await self.poll()
        self.assertIsNone(self.source.status)


class RescanTests(SourceCase):
    async def test_usb_change_seen_twice_forces_exactly_one_rescan_and_cycles_the_device(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        self.assertEqual(self.client.rescans, 0)  # one sighting is not enough
        self.assertEqual(len(self.source.current_devices), 1)
        await self.poll()
        self.assertEqual(self.client.rescans, 1)  # the list still shows the old entry
        self.assertEqual(self.source.current_devices, ())  # the speaker leaves ...
        await self.poll()
        self.assertEqual(self.source.current_devices, ())  # ... and stays gone while detecting
        self.assertEqual(self.client.rescans, 1)
        self.client.broadcast_list_updated()
        await self.poll()
        self.assertEqual(len(self.source.current_devices), 1)  # ... and re-enters
        for _ in range(4):
            await self.poll()
        self.assertEqual(self.client.rescans, 1)

    async def test_a_flicker_seen_once_does_not_rescan(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        self.usb = OLD_USB
        await self.poll()
        self.usb = NEW_USB
        await self.poll()
        self.usb = OLD_USB
        await self.poll()
        self.assertEqual(self.client.rescans, 0)

    async def test_speaker_appearing_on_usb_forces_a_rescan(self) -> None:
        self.usb = None
        self.client.controllers = ()
        await self.source.poll()
        self.usb = OLD_USB
        await self.poll()
        self.assertEqual(self.client.rescans, 0)
        await self.poll()
        self.assertEqual(self.client.rescans, 1)

    async def test_speaker_leaving_usb_does_not_rescan(self) -> None:
        await self.source.poll()
        self.usb = None
        for _ in range(4):
            await self.poll()
        self.assertEqual(self.client.rescans, 0)

    async def test_second_change_waits_for_the_rescan_gap(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        await self.poll(1)  # rescan at t0
        self.client.broadcast_list_updated()
        await self.poll(1)  # t0+1: relists, baseline now NEW_USB
        self.usb = (1, 17)
        await self.poll(1)  # t0+2
        await self.poll(1)  # t0+3: confirmed, but within 10 s of the last rescan
        self.assertEqual(self.client.rescans, 1)
        await self.poll(5)  # t0+8
        self.assertEqual(self.client.rescans, 1)
        await self.poll(1.9)  # t0+9.9
        self.assertEqual(self.client.rescans, 1)
        await self.poll(0.1)  # t0+10
        self.assertEqual(self.client.rescans, 2)

    async def test_no_rescan_starts_while_one_is_in_flight(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        await self.poll()
        self.assertEqual(self.client.rescans, 1)
        self.usb = (1, 17)  # changes again while the rescan has not completed
        await self.poll(6)
        await self.poll(6)  # gap (12 s) is over but the rescan is still in flight
        self.assertEqual(self.client.rescans, 1)
        await self.poll(5)  # 17 s after it started: given up waiting
        self.assertEqual(self.client.rescans, 2)

    async def test_speaker_on_usb_but_not_listed_is_repaired_once_after_settling(self) -> None:
        self.client.controllers = ()
        await self.source.poll()  # t=0
        for _ in range(2):
            await self.poll(5)  # t=5, 10
        self.assertEqual(self.client.rescans, 0)
        await self.poll(5)  # t=15
        self.assertEqual(self.client.rescans, 1)
        await self.poll(1)
        await self.poll(1)
        self.assertEqual(self.client.rescans, 1)

    async def test_repair_waits_for_the_list_to_settle_after_it_changed(self) -> None:
        await self.source.poll()  # t=0 speaker listed
        await self.poll(5)  # t=5
        await self.poll(5)  # t=10
        self.client.controllers = ()
        await self.poll(0)  # first empty answer: retained
        await self.poll(1)  # t=11: the speaker is now really gone from the list
        self.assertEqual(self.source.current_devices, ())
        await self.poll(10)  # t=21: only 10 s since the change
        self.assertEqual(self.client.rescans, 0)
        await self.poll(5)  # t=26: 15 s since the change
        self.assertEqual(self.client.rescans, 1)

    async def test_no_repair_while_the_speaker_is_off_usb(self) -> None:
        self.usb = None
        self.client.controllers = ()
        await self.source.poll()
        for _ in range(6):
            await self.poll(5)
        self.assertEqual(self.client.rescans, 0)

    async def test_no_repair_when_the_list_is_ambiguous(self) -> None:
        self.add_hidraw(14, "0003", 0x1532, 0x054A)
        self.client.controllers = (
            speaker_controller(),
            speaker_controller(index=1, location="HID: /dev/hidraw14", serial="OTHER"),
        )
        await self.source.poll()
        for _ in range(6):
            await self.poll(5)
        self.assertEqual(self.client.rescans, 0)

    async def test_no_rescan_while_the_server_is_down_and_usb_changes_are_forgotten(self) -> None:
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            await self.source.poll()
            self.client.error = OpenRgbError("cannot connect to OpenRGB")
            self.usb = NEW_USB
            for _ in range(4):
                await self.poll(5)
            self.assertEqual(self.client.rescans, 0)
            self.client.error = None  # the restarted server detected the speaker on its own
            for _ in range(4):
                await self.poll(5)
            self.assertEqual(self.client.rescans, 0)
            self.assertEqual(len(self.source.current_devices), 1)

    async def test_failed_rescan_request_reports_the_server_down(self) -> None:
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            await self.source.poll()
            self.usb = NEW_USB
            await self.poll()
            self.client.rescan_error = OpenRgbError("OpenRGB write failed")
            await self.poll()
            self.assertEqual(self.source.status, STATUS_OPENRGB_SERVER_DOWN)
            self.assertEqual(self.source.current_devices, ())
class BlockingClient(FakeClient):
    """list_controllers blocks until released; cancellation cleans up slowly."""

    def __init__(self, controllers: tuple[OrgbController, ...] = ()) -> None:
        super().__init__(controllers)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def list_controllers(self) -> tuple[OrgbController, ...]:
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            for _ in range(3):
                await asyncio.sleep(0)
            self.events.append("poll cleanup finished")
            raise
        return self.controllers


class LifecycleTests(SourceCase):
    async def test_background_poll_runs_every_interval(self) -> None:
        await self.source.start()
        for _ in range(10):
            await asyncio.sleep(0)
        self.assertEqual(len(self.source.current_devices), 1)
        self.assertGreaterEqual(len(self.sleeps), 2)
        self.assertEqual(set(self.sleeps), {5.0})
        await self.source.close()

    async def test_close_cancels_a_poll_in_flight_and_awaits_it_before_closing_the_client(self) -> None:
        self.client = BlockingClient((speaker_controller(),))
        self.source = self.make_source()
        await self.source.start()
        task = self.source._task
        assert task is not None
        await asyncio.wait_for(self.client.entered.wait(), 2)
        await asyncio.wait_for(self.source.close(), 2)  # hangs if cancellation is swallowed
        self.assertEqual(self.client.events, ["poll cleanup finished", "client closed"])
        self.assertTrue(task.cancelled())

    async def test_the_poll_task_is_finished_when_the_client_is_closed(self) -> None:
        await self.source.start()
        task = self.source._task
        assert task is not None
        for _ in range(3):
            await asyncio.sleep(0)
        observed: list[bool] = []
        original = self.client.close

        async def close() -> None:
            observed.append(task.done())
            await original()

        self.client.close = close  # type: ignore[method-assign]
        await self.source.close()
        self.assertEqual(observed, [True])

    async def test_starting_twice_keeps_a_single_poll_task(self) -> None:
        await self.source.start()
        first = self.source._task
        await self.source.start()
        self.assertIs(self.source._task, first)
        await self.source.close()

    async def test_closing_twice_and_starting_after_close_are_harmless(self) -> None:
        await self.source.start()
        await self.source.close()
        await self.source.close()
        await self.source.start()
        self.assertIsNone(self.source._task)

    async def test_a_failing_poll_does_not_stop_the_watcher(self) -> None:
        calls = 0

        def flaky() -> tuple[int, int] | None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("sysfs exploded")
            return OLD_USB

        self.source = OpenRgbSpeakerSource(
            self.client,  # type: ignore[arg-type]
            usb_state=flaky,
            clock=self.clock,
            sleep=lambda seconds: asyncio.sleep(0),
            sysfs_root=self.sysfs,
        )
        with self.assertLogs("open_synapse.openrgb_lighting", "ERROR"):
            await self.source.start()
            for _ in range(10):
                await asyncio.sleep(0)
        self.assertEqual(len(self.source.current_devices), 1)
        await self.source.close()


class BackendCase(SourceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.backend = OpenRgbLightingBackend(self.client, self.source)  # type: ignore[arg-type]
        await self.source.poll()
        self.device = self.source.current_devices[0]

    async def caps(self):
        return await self.backend.capabilities(self.device)

    async def apply(self, document: dict[str, object]) -> OrgbMode:
        await self.backend.apply_effect(self.device, await self.caps(), document)
        return self.client.updates[-1][1]

    async def brighten(self, percent: int) -> None:
        await self.backend.apply_brightness(self.device, await self.caps(), percent)


class ModeMappingTests(BackendCase):
    async def test_backend_owns_only_openrgb_paths(self) -> None:
        self.assertTrue(self.backend.owns(self.device))
        self.assertFalse(
            self.backend.owns(dataclasses.replace(self.device, object_path="/org/razer/device/PM1"))
        )

    async def test_every_advertised_effect_is_offered(self) -> None:
        capabilities = await self.caps()
        self.assertEqual(
            capabilities.effects,
            ("static", "spectrum", "wave", "breathing_single", "breathing_dual", "breathing_random", "none"),
        )
        self.assertTrue(capabilities.brightness)
        self.assertFalse(capabilities.per_key)

    async def test_static(self) -> None:
        sent = await self.apply(effect("static", color=GREEN))
        self.assertEqual(sent, dataclasses.replace(STATIC, colors=((0, 255, 0),)))
        self.assertEqual(self.client.updates[-1][0], 0)

    async def test_spectrum(self) -> None:
        self.assertEqual(await self.apply(effect("spectrum")), SPECTRUM)

    async def test_wave_directions(self) -> None:
        self.assertEqual(await self.apply(effect("wave", direction="right")), dataclasses.replace(WAVE, direction=1))
        self.assertEqual(await self.apply(effect("wave", direction="left")), dataclasses.replace(WAVE, direction=0))

    async def test_breathing_single_dual_and_random(self) -> None:
        blue = {"red": 1, "green": 2, "blue": 3}
        self.assertEqual(
            await self.apply(effect("breathing_single", color=blue)),
            dataclasses.replace(BREATHING, colors=((1, 2, 3),), color_mode=2),
        )
        self.assertEqual(
            await self.apply(
                effect("breathing_dual", color=blue, secondary_color={"red": 4, "green": 5, "blue": 6})
            ),
            dataclasses.replace(BREATHING, colors=((1, 2, 3), (4, 5, 6)), color_mode=2),
        )
        self.assertEqual(
            await self.apply(effect("breathing_random")), dataclasses.replace(BREATHING, color_mode=3)
        )

    async def test_none_is_off(self) -> None:
        self.assertEqual(await self.apply(effect("none")), OFF)

    async def test_effect_is_offered_only_when_its_mode_and_flags_allow_it(self) -> None:
        def modes(**changes: dict[str, object]) -> tuple[OrgbMode, ...]:
            return tuple(dataclasses.replace(m, **changes.get(m.name, {})) for m in speaker_controller().modes)

        all_effects = (await self.caps()).effects
        cases = {
            "no Wave mode": (
                tuple(m for m in speaker_controller().modes if m.name != "Wave"),
                {"wave"},
            ),
            "Wave without left-right": (modes(Wave={"flags": 0x10}), {"wave"}),
            "Breathing with one colour": (modes(Breathing={"colors_max": 1}), {"breathing_dual"}),
            "Breathing without random": (modes(Breathing={"flags": 0x50}), {"breathing_random"}),
            "Breathing without colours": (
                modes(Breathing={"flags": 0x80}),
                {"breathing_single", "breathing_dual"},
            ),
            "no Off mode": (tuple(m for m in speaker_controller().modes if m.name != "Off"), {"none"}),
            "no Spectrum Cycle": (
                tuple(m for m in speaker_controller().modes if m.name != "Spectrum Cycle"),
                {"spectrum"},
            ),
            "Static without a colour": (modes(Static={"colors_max": 0, "colors_min": 0}), {"static"}),
        }
        for label, (controller_modes, removed) in cases.items():
            with self.subTest(label):
                self.client.controllers = (speaker_controller(modes=controller_modes),)
                await self.source.poll()
                capabilities = await self.backend.capabilities(self.device)
                self.assertEqual(set(all_effects) - set(capabilities.effects), removed)
                for missing in removed:
                    with self.assertRaises(LightingError):
                        await self.backend.apply_effect(
                            self.device,
                            capabilities,
                            effect(missing, color=GREEN, secondary_color=GREEN, direction="left"),
                        )

    async def test_no_brightness_flag_anywhere_means_no_brightness_capability(self) -> None:
        stripped = tuple(dataclasses.replace(m, flags=m.flags & ~0x10) for m in speaker_controller().modes)
        self.client.controllers = (speaker_controller(modes=stripped),)
        await self.source.poll()
        self.assertFalse((await self.caps()).brightness)


class BrightnessTests(BackendCase):
    async def test_percent_is_scaled_onto_the_mode_range(self) -> None:
        await self.apply(effect("static", color=GREEN))
        for percent, expected in ((0, 0), (50, 128), (100, 255)):
            with self.subTest(percent):
                await self.brighten(percent)
                index, sent = self.client.updates[-1]
                self.assertEqual(index, 0)
                self.assertEqual(
                    sent, dataclasses.replace(STATIC, colors=((0, 255, 0),), brightness=expected)
                )

    async def test_scaling_uses_the_mode_minimum(self) -> None:
        modes = tuple(
            dataclasses.replace(m, brightness_min=10, brightness_max=20) if m.name == "Static" else m
            for m in speaker_controller().modes
        )
        self.client.controllers = (speaker_controller(modes=modes),)
        await self.source.poll()
        await self.apply(effect("static", color=GREEN))
        await self.brighten(0)
        self.assertEqual(self.client.updates[-1][1].brightness, 10)
        await self.brighten(25)
        self.assertEqual(self.client.updates[-1][1].brightness, 13)  # 10 + 2.5 rounded up
        await self.brighten(100)
        self.assertEqual(self.client.updates[-1][1].brightness, 20)

    async def test_brightness_only_resends_the_active_mode_with_its_mode_value(self) -> None:
        await self.apply(effect("wave", direction="left"))
        await self.brighten(50)
        self.assertEqual(
            self.client.updates[-1],
            (0, dataclasses.replace(WAVE, direction=0, brightness=128)),
        )
        self.assertEqual(self.client.updates[-1][1].value, 5)

    async def test_brightness_before_any_effect_is_only_remembered(self) -> None:
        await self.brighten(40)
        self.assertEqual(self.client.updates, [])  # never resend OpenRGB's active mode (Direct)
        self.assertEqual(await self.backend.read_brightness(self.device, await self.caps()), 40)

    async def test_the_first_effect_carries_the_remembered_brightness(self) -> None:
        await self.brighten(40)
        sent = await self.apply(effect("static", color=GREEN))
        # 40 % of 0..255: (40 * 255 * 2 + 100) // 200 = 102
        self.assertEqual(self.client.updates, [(0, dataclasses.replace(STATIC, colors=((0, 255, 0),), brightness=102))])
        self.assertEqual(sent.brightness, 102)

    async def test_a_failed_effect_send_does_not_count_as_sent(self) -> None:
        self.client.update_error = OpenRgbError("OpenRGB write failed")
        with self.assertRaises(LightingTransportError):
            await self.apply(effect("static", color=GREEN))
        self.client.update_error = None
        await self.brighten(50)
        self.assertEqual(self.client.updates, [])
        self.assertEqual(await self.backend.read_brightness(self.device, await self.caps()), 50)

    async def test_mode_without_a_brightness_range_is_not_written(self) -> None:
        await self.apply(effect("none"))
        await self.brighten(50)
        self.assertEqual(self.client.updates, [(0, OFF)])
        self.assertEqual(await self.backend.read_brightness(self.device, await self.caps()), 50)

    async def test_mode_whose_range_is_a_single_value_is_not_written(self) -> None:
        modes = tuple(
            dataclasses.replace(m, brightness_min=255, brightness_max=255) if m.name == "Static" else m
            for m in speaker_controller().modes
        )
        self.client.controllers = (speaker_controller(modes=modes),)
        await self.source.poll()
        await self.brighten(50)  # no active mode known: nothing to write
        sent = await self.apply(effect("static", color=GREEN))
        self.assertEqual(sent.brightness, 255)
        before = len(self.client.updates)
        await self.brighten(10)
        self.assertEqual(len(self.client.updates), before)

    async def test_a_failed_brightness_write_is_not_remembered(self) -> None:
        await self.apply(effect("static", color=GREEN))
        await self.brighten(80)
        self.client.update_error = OpenRgbError("OpenRGB write failed")
        with self.assertRaises(LightingTransportError):
            await self.brighten(10)
        self.assertEqual(await self.backend.read_brightness(self.device, await self.caps()), 80)
        self.client.update_error = None
        sent = await self.apply(effect("spectrum"))
        self.assertEqual(sent.brightness, 204)  # still the 80 % that was really applied

    async def test_a_new_effect_keeps_the_chosen_brightness(self) -> None:
        await self.apply(effect("static", color=GREEN))
        await self.brighten(50)
        sent = await self.apply(effect("spectrum"))
        self.assertEqual(sent, dataclasses.replace(SPECTRUM, brightness=128))


class ReportedBrightnessTests(BackendCase):
    """Before anything is written the backend reports OpenRGB's own brightness, as a percent."""

    async def reported(self) -> int | None:
        return await self.backend.read_brightness(self.device, await self.caps())

    async def use_modes(self, active: int, **changes: dict[str, int]) -> None:
        """Replace the controller; ``changes`` maps a mode name to fields to override."""

        modes = tuple(
            dataclasses.replace(m, **changes[m.name]) if m.name in changes else m
            for m in speaker_controller().modes
        )
        self.client.controllers = (speaker_controller(modes=modes, active_mode=active),)
        await self.source.poll()

    async def test_captured_speaker_reports_full_brightness(self) -> None:
        # The fixture's active mode is Direct (flags 0x30 include brightness), brightness 255 of 0..255:
        # (255 - 0) * 100 / (255 - 0) = 100 %.
        self.assertEqual(self.source.controller_for(self.device.object_path).active_mode, 0)
        self.assertEqual(await self.reported(), 100)

    async def test_percent_is_the_inverse_of_the_write_scaling(self) -> None:
        # Range 10..110 (span 100): 10 -> 0 %, 60 -> (60 - 10) = 50 %, 110 -> 100 %.
        for value, expected in ((10, 0), (60, 50), (110, 100)):
            with self.subTest(value):
                await self.use_modes(0, Direct={"brightness_min": 10, "brightness_max": 110, "brightness": value})
                self.assertEqual(await self.reported(), expected)

    async def test_percent_rounds_half_up(self) -> None:
        # 0..255, value 128: 128 * 100 / 255 = 50.2 -> 50.
        # 0..200, value 1: 1 * 100 / 200 = 0.5 -> 1 (halves round up, like scale_brightness).
        await self.use_modes(0, Direct={"brightness": 128})
        self.assertEqual(await self.reported(), 50)
        await self.use_modes(0, Direct={"brightness_max": 200, "brightness": 1})
        self.assertEqual(await self.reported(), 1)

    async def test_active_mode_without_the_brightness_flag_uses_the_first_mode_that_has_it(self) -> None:
        # Active mode Off has no brightness flag; Direct (index 0) is the first one that has it: 51 of 255 = 20 %.
        await self.use_modes(1, Direct={"brightness": 51}, Static={"brightness": 255})
        self.assertEqual(await self.reported(), 20)

    async def test_active_mode_with_the_flag_wins_over_earlier_modes(self) -> None:
        # Active Static: 204 of 255 = 80 %, even though Direct comes first and says 100 %.
        await self.use_modes(2, Static={"brightness": 204})
        self.assertEqual(await self.reported(), 80)

    async def test_a_single_value_range_gives_none(self) -> None:
        await self.use_modes(0, Direct={"brightness_min": 255, "brightness_max": 255})
        self.assertIsNone(await self.reported())

    async def test_remembered_brightness_beats_the_reported_one(self) -> None:
        await self.use_modes(0, Direct={"brightness": 51})
        self.assertEqual(await self.reported(), 20)
        await self.apply(effect("static", color=GREEN))
        await self.brighten(80)
        self.assertEqual(await self.reported(), 80)

    async def test_nothing_is_reported_while_the_speaker_is_unavailable(self) -> None:
        capabilities = await self.caps()
        self.client.controllers = ()
        await self.poll()
        await self.poll()
        self.assertIsNone(await self.backend.read_brightness(self.device, capabilities))


class ReadBackTests(BackendCase):
    async def test_reads_return_the_last_applied_state_until_forgotten(self) -> None:
        capabilities = await self.caps()
        self.assertIsNone(await self.backend.read_effect(self.device, capabilities))
        self.assertEqual(await self.backend.read_brightness(self.device, capabilities), 100)  # OpenRGB's reported 255 of 0..255
        document = effect("static", color=GREEN)
        await self.backend.apply_effect(self.device, capabilities, document)
        await self.backend.apply_brightness(self.device, capabilities, 40)
        self.assertEqual(await self.backend.read_effect(self.device, capabilities), document)
        self.assertEqual(await self.backend.read_brightness(self.device, capabilities), 40)
        self.backend.forget(self.device.object_path)
        self.assertIsNone(await self.backend.read_effect(self.device, capabilities))
        self.assertEqual(await self.backend.read_brightness(self.device, capabilities), 100)  # OpenRGB's reported 255 of 0..255
        sent = len(self.client.updates)
        await self.brighten(100)  # forgotten: remembered only until an effect is sent again
        self.assertEqual(len(self.client.updates), sent)
        self.assertEqual(await self.backend.read_brightness(self.device, capabilities), 100)

    async def test_write_failure_is_a_transport_error(self) -> None:
        self.client.update_error = OpenRgbError("OpenRGB write failed")
        with self.assertRaises(LightingTransportError):
            await self.apply(effect("spectrum"))
        self.assertIsNone(await self.backend.read_effect(self.device, await self.caps()))

    async def test_writing_while_the_speaker_is_gone_is_an_error(self) -> None:
        capabilities = await self.caps()
        self.client.controllers = ()
        await self.poll()
        await self.poll()
        with self.assertRaises(LightingError):
            await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [])


class RealServerRescanTests(SourceCase):
    """A real server answers a rescan with two list broadcasts: at once, and when detection ends."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()

        def emptied() -> None:
            self.client.controllers = ()
            self.client.broadcast_list_updated()

        self.client.on_rescan = emptied

    def detection_finished(self) -> None:
        self.client.controllers = (speaker_controller(),)
        self.client.broadcast_list_updated()

    async def test_the_speaker_returns_after_detection_with_a_single_rescan(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        await self.poll()  # rescan at T
        self.assertEqual(self.client.rescans, 1)
        self.assertEqual(self.source.current_devices, ())
        await self.poll()  # T+5: detection still running
        self.assertEqual(self.source.current_devices, ())
        self.clock.advance(2.4)
        self.detection_finished()  # T+7.4
        await self.poll(2.6)  # T+10
        self.assertEqual(len(self.source.current_devices), 1)
        for _ in range(5):
            await self.poll()
        self.assertEqual(self.client.rescans, 1)

    async def test_a_second_rescan_is_separated_from_the_first_by_the_gap_not_by_detection(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        await self.poll()  # rescan at T
        self.usb = (1, 17)
        await self.poll(1)  # T+1
        await self.poll(1)  # T+2: confirmed, gap not over
        self.assertEqual(self.client.rescans, 1)
        self.clock.advance(5.4)
        self.detection_finished()  # T+7.4
        await self.poll(0.6)  # T+8
        self.assertEqual(self.client.rescans, 1)
        await self.poll(2)  # T+10
        self.assertEqual(self.client.rescans, 2)


class StaleIndexTests(BackendCase):
    async def test_a_list_update_drops_the_old_index(self) -> None:
        capabilities = await self.caps()
        self.add_hidraw(2, "0003", 0x1532, 0x0001)
        self.client.controllers = (
            speaker_controller(index=0, location="HID: /dev/hidraw2", serial="KB"),
            speaker_controller(index=1),
        )
        self.client.broadcast_list_updated()
        self.assertEqual(self.source.current_devices, ())
        self.assertIsNone(self.source.controller_for(self.device.object_path))
        with self.assertRaises(LightingError):
            await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [])
        await self.poll()
        await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [(1, SPECTRUM)])

    async def test_no_writes_while_the_list_keeps_changing(self) -> None:
        capabilities = await self.caps()
        self.client.error = OpenRgbListUnstableError("list unstable")
        for _ in range(5):
            await self.poll()
            self.assertIsNone(self.source.controller_for(self.device.object_path))
            with self.assertRaises(LightingError):
                await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [])
        self.client.error = None
        await self.poll()
        await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [(0, SPECTRUM)])

    async def test_no_writes_after_an_empty_answer(self) -> None:
        capabilities = await self.caps()
        self.client.controllers = ()
        await self.poll()
        self.assertEqual(len(self.source.current_devices), 1)  # retained for one poll
        self.assertIsNone(self.source.controller_for(self.device.object_path))
        with self.assertRaises(LightingError):
            await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [])
        self.client.controllers = (speaker_controller(),)
        await self.poll()
        await self.backend.apply_effect(self.device, capabilities, effect("spectrum"))
        self.assertEqual(self.client.updates, [(0, SPECTRUM)])

    async def test_saved_lighting_is_reapplied_after_a_redetection_the_watcher_did_not_start(self) -> None:
        store = FakeStore(effect("static", color=GREEN), 50)
        controller = LightingController([self.backend], store, sleep=lambda seconds: asyncio.sleep(0))

        async def settle() -> None:
            controller.sync_devices(self.source.current_devices)
            await controller.wait_idle()

        await settle()
        self.assertEqual(len(self.client.updates), 2)
        self.client.controllers = ()  # someone else asked OpenRGB to rescan
        self.client.broadcast_list_updated()
        await settle()
        self.assertEqual(self.source.current_devices, ())
        self.client.controllers = (speaker_controller(),)
        self.client.broadcast_list_updated()
        await self.poll()
        await settle()
        green = dataclasses.replace(STATIC, colors=((0, 255, 0),))
        self.assertEqual(
            self.client.updates[2:], [(0, green), (0, dataclasses.replace(green, brightness=128))]
        )
        await controller.close()


class RepairTests(SourceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.client.controllers = ()
        self.client.on_rescan = self.client.broadcast_list_updated

    async def run_polls(self, seconds: int) -> None:
        for _ in range(seconds // 5):
            await self.poll(5)

    async def test_the_repair_rescan_happens_only_once(self) -> None:
        await self.source.poll()
        await self.run_polls(150)
        self.assertEqual(self.client.rescans, 1)

    async def test_the_repair_is_available_again_after_the_speaker_was_exposed_and_left(self) -> None:
        await self.source.poll()
        await self.run_polls(15)
        self.assertEqual(self.client.rescans, 1)
        self.client.controllers = (speaker_controller(),)
        await self.poll(5)
        self.assertEqual(len(self.source.current_devices), 1)
        self.client.controllers = ()
        await self.run_polls(10)  # withdrawn after the second empty answer
        self.assertEqual(self.source.current_devices, ())
        await self.run_polls(60)
        self.assertEqual(self.client.rescans, 2)

    async def test_a_list_update_restarts_the_settle_period(self) -> None:
        await self.source.poll()
        await self.run_polls(10)
        self.client.broadcast_list_updated()  # someone else's re-detection; the list is still empty
        await self.run_polls(10)  # t=20: only 10 s since the update
        self.assertEqual(self.client.rescans, 0)
        await self.poll(5)  # t=25: 15 s since the update
        self.assertEqual(self.client.rescans, 1)

    async def test_a_new_usb_state_rearms_the_repair(self) -> None:
        await self.source.poll()
        await self.run_polls(15)  # repair rescan
        self.usb = NEW_USB
        await self.run_polls(10)  # confirmed change rescan
        self.assertEqual(self.client.rescans, 2)
        await self.run_polls(60)
        self.assertEqual(self.client.rescans, 3)

    async def test_server_recovery_rearms_the_repair(self) -> None:
        await self.source.poll()
        await self.run_polls(15)
        self.assertEqual(self.client.rescans, 1)
        self.client.error = OpenRgbError("cannot connect to OpenRGB")
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            await self.poll(5)
        self.client.error = None
        await self.run_polls(60)
        self.assertEqual(self.client.rescans, 2)


class ServerStateTests(SourceCase):
    async def test_a_failed_rescan_request_does_not_leave_a_rescan_in_flight(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()
        self.client.rescan_error = OpenRgbError("OpenRGB write failed")
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            await self.poll()
        self.client.rescan_error = None
        await self.poll(1)  # the server is back: the list is read again at once
        self.assertIsNone(self.source.status)
        self.assertEqual(len(self.source.current_devices), 1)

    async def test_server_recovery_restarts_the_settle_period(self) -> None:
        await self.source.poll()
        self.client.error = OpenRgbError("cannot connect to OpenRGB")
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            for _ in range(7):
                await self.poll(5)  # down for 35 s
        self.client.error = None
        self.client.controllers = ()  # detection after the restart is still running
        await self.poll(5)
        await self.poll(5)
        self.assertEqual(self.client.rescans, 0)
        await self.poll(5)
        await self.poll(5)
        self.assertEqual(self.client.rescans, 1)  # 15 s after recovery

    async def test_a_usb_change_seen_before_an_outage_does_not_count_after_it(self) -> None:
        await self.source.poll()
        self.usb = NEW_USB
        await self.poll()  # first sighting
        self.client.error = OpenRgbError("cannot connect to OpenRGB")
        self.usb = OLD_USB
        with self.assertLogs("open_synapse.openrgb_lighting", "WARNING"):
            await self.poll()
        self.client.error = None
        await self.poll()  # recovered; baseline is OLD_USB again
        self.usb = NEW_USB
        await self.poll()  # a first sighting again, not a second
        self.assertEqual(self.client.rescans, 0)


class RestoreAfterPowerCycleTests(SourceCase):
    async def test_saved_lighting_is_reapplied_after_the_speaker_reappears(self) -> None:
        backend = OpenRgbLightingBackend(self.client, self.source)  # type: ignore[arg-type]
        store = FakeStore(effect("static", color=GREEN), 50)
        controller = LightingController([backend], store, sleep=lambda seconds: asyncio.sleep(0))

        async def settle() -> None:
            controller.sync_devices(self.source.current_devices)
            await controller.wait_idle()

        await self.source.poll()
        await settle()
        green = dataclasses.replace(STATIC, colors=((0, 255, 0),))
        self.assertEqual(
            self.client.updates,
            [(0, green), (0, dataclasses.replace(green, brightness=128))],
        )

        self.usb = None  # power off
        await self.poll()
        await self.poll()
        self.usb = NEW_USB  # power on: new USB device number
        await self.poll()
        await settle()
        self.assertEqual(len(self.client.updates), 2)  # nothing yet: one sighting
        await self.poll()
        self.assertEqual(self.client.rescans, 1)
        await settle()  # the speaker left the device list; the controller forgets it
        self.assertEqual(self.source.current_devices, ())
        self.client.broadcast_list_updated()
        await self.poll()
        await settle()
        self.assertEqual(
            self.client.updates[2:],
            [(0, green), (0, dataclasses.replace(green, brightness=128))],
        )
        await controller.close()


if __name__ == "__main__":
    unittest.main()
