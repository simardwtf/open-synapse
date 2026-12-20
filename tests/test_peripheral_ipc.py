"""Daemon merge rule, service validation and typed client for camera and speaker devices."""

from __future__ import annotations

import json
import time
import unittest

from dbus_next.errors import DBusError
from dbus_next.service import ServiceInterface

from open_synapse.audio import AudioError, LeviathanAudio
from open_synapse.camera import CameraError
from open_synapse.client import (
    AppClient,
    AudioInfo,
    BackendUnavailableError,
    CameraControlInfo,
    ClientError,
)
from open_synapse.gui.state import device_page_state
from open_synapse.ipc import (
    ERROR_FAILED,
    ERROR_INVALID,
    SnapshotValidationError,
    encode_device_snapshots,
)
from open_synapse.peripherals import (
    AUDIO_PATH_PREFIX,
    CAMERA_PATH_PREFIX,
    STATUS_AMBIGUOUS,
    STATUS_AMBIGUOUS_OUTPUTS,
    STATUS_OPENRGB_NOT_INSTALLED,
)
from peripheral_support import (
    AUDIO_BACKEND_PATH,
    CAMERA_BACKEND_PATH,
    KEYBOARD,
    LEVIATHAN_RAZER,
    LEVIATHAN_RAZER_2,
    FakeCamera,
    FakeRazer,
    World,
    busy_error,
    keyboard,
    leviathan,
)
from test_audio import LEV, FakePactl, _sink
from open_synapse.lighting import LightingController, OpenRazerLightingBackend
from open_synapse.openrazer import DiscoveredDevice
from open_synapse.openrgb_lighting import (
    OPENRGB_PATH_PREFIX,
    STATUS_OPENRGB_AMBIGUOUS,
    STATUS_OPENRGB_SERVER_DOWN,
    STATUS_OPENRGB_SPEAKER_NOT_DETECTED,
    OpenRgbLightingBackend,
    OpenRgbSpeakerSource,
)
from test_openrgb_lighting import (
    FakeClient as FakeOpenRgbClient,
    FakeStore as FakeLightingStore,
    SysfsCase,
    speaker_controller,
    OLD_USB,
)


def tabs(device: dict[str, object]) -> tuple[str, ...]:
    return device_page_state(device).tabs


def world(*razer: dict[str, object], camera: FakeCamera | None = None, pactl: FakePactl | None = None, **kwargs: object) -> World:
    return World(
        FakeRazer(*razer),
        FakeCamera() if camera is None else camera,
        LeviathanAudio(pactl or FakePactl()),
        **kwargs,  # type: ignore[arg-type]
    )


class MergeRuleTests(unittest.IsolatedAsyncioTestCase):
    async def test_matched_speaker_is_one_card_with_audio_lighting_and_info(self) -> None:
        w = world(keyboard(), leviathan(), camera=FakeCamera(discover=[]))
        devices = await w.devices()
        speakers = w.by_kind(devices, "speaker")
        self.assertEqual([d["path"] for d in speakers], [LEVIATHAN_RAZER])
        self.assertEqual(len(devices), 2)
        self.assertEqual(tabs(speakers[0]), ("AUDIO", "LIGHTING", "INFO"))
        self.assertIn("audio_controls", speakers[0]["capabilities"])
        self.assertIn("hardware_lighting", speakers[0]["capabilities"])
        self.assertNotIn("status", speakers[0])
        # Audio writes go through the OpenRazer entry's path to the one matching sink.
        state = json.loads(await w.manager.call_set_audio_volume(LEVIATHAN_RAZER, 30))
        self.assertEqual(state, {"muted": False, "percent": 30})
        self.assertEqual(w.audio and [c[1] for c in w.audio._runner.writes], [LEV])  # type: ignore[attr-defined]

    async def test_speaker_without_openrazer_entry_is_audio_and_info_with_stable_path(self) -> None:
        first = await world(keyboard(), camera=FakeCamera(discover=[])).devices()
        second = await world(keyboard(), camera=FakeCamera(discover=[])).devices()
        speakers = [d for d in first if d.get("kind") == "speaker"]
        self.assertEqual(len(speakers), 1)
        speaker = speakers[0]
        self.assertTrue(str(speaker["path"]).startswith(AUDIO_PATH_PREFIX))
        self.assertEqual(tabs(speaker), ("AUDIO", "INFO"))
        self.assertEqual(speaker["capabilities"], ["audio_controls"])
        self.assertNotIn("status", speaker)  # no OpenRGB source configured: nothing to say about lighting
        self.assertEqual(speaker["path"], [d for d in second if d.get("kind") == "speaker"][0]["path"])
        self.assertNotIn(AUDIO_BACKEND_PATH, json.dumps(first))

    async def test_two_openrazer_speakers_stay_separate_and_never_cross_route(self) -> None:
        pactl = FakePactl()
        w = world(leviathan(LEVIATHAN_RAZER), leviathan(LEVIATHAN_RAZER_2), pactl=pactl, camera=FakeCamera(discover=[]))
        devices = await w.devices()
        speakers = w.by_kind(devices, "speaker")
        self.assertEqual(len(speakers), 3)
        razer_entries = [d for d in speakers if str(d["path"]).startswith("/org/razer")]
        standalone = [d for d in speakers if str(d["path"]).startswith(AUDIO_PATH_PREFIX)]
        self.assertEqual(len(razer_entries), 2)
        self.assertEqual(len(standalone), 1)
        for entry in razer_entries:
            self.assertNotIn("audio_controls", entry["capabilities"])
            self.assertEqual(entry["status"], STATUS_AMBIGUOUS)
            self.assertNotIn("AUDIO", tabs(entry))
            with self.assertRaises(DBusError) as raised:
                await w.manager.call_set_audio_volume(entry["path"], 10)
            self.assertEqual(raised.exception.type, ERROR_INVALID)
        self.assertEqual(standalone[0]["status"], STATUS_AMBIGUOUS)
        self.assertEqual(tabs(standalone[0]), ("AUDIO", "INFO"))
        self.assertEqual(pactl.writes, [])
        await w.manager.call_set_audio_volume(standalone[0]["path"], 10)
        self.assertEqual(len(pactl.writes), 1)

    async def test_two_audio_endpoints_with_one_openrazer_entry_stay_separate(self) -> None:
        pactl = FakePactl()
        pactl.sinks.append(_sink(2001, "alsa_output.usb-Razer_second.analog-stereo", "0x1532", "0x054a", 20))
        w = world(leviathan(), pactl=pactl, camera=FakeCamera(discover=[]))
        # LeviathanAudio refuses to guess between two sinks: the OpenRazer entry says so
        # and neither sink is attached or offered as a card.
        devices = await w.devices()
        self.assertEqual(len(w.by_kind(devices, "speaker")), 1)
        self.assertNotIn("audio_controls", devices[0]["capabilities"])
        self.assertEqual(devices[0]["status"], STATUS_AMBIGUOUS_OUTPUTS)
        self.assertEqual(pactl.writes, [])
        # With a backend that does report two endpoints the merge rule also refuses to pick.
        class TwoEndpoints:
            async def discover(self):  # noqa: ANN202
                return [
                    {"path": "pulse:sink:a", "name": "A", "percent": 1, "muted": False},
                    {"path": "pulse:sink:b", "name": "B", "percent": 2, "muted": False},
                ]

        w2 = World(FakeRazer(leviathan()), FakeCamera(discover=[]), TwoEndpoints())
        speakers = w2.by_kind(await w2.devices(), "speaker")
        self.assertEqual(len(speakers), 3)
        self.assertEqual(
            sum("audio_controls" in s["capabilities"] and str(s["path"]).startswith("/org/razer") for s in speakers), 0
        )
        self.assertTrue(all(s["status"] == STATUS_AMBIGUOUS for s in speakers))

    async def test_kiyo_gets_camera_and_info(self) -> None:
        devices = await world(keyboard()).devices()
        cameras = [d for d in devices if d.get("kind") == "webcam"]
        self.assertEqual(len(cameras), 1)
        camera = cameras[0]
        self.assertTrue(str(camera["path"]).startswith(CAMERA_PATH_PREFIX))
        self.assertEqual((camera["vid"], camera["pid"]), (0x1532, 0x0E05))
        self.assertEqual(tabs(camera), ("CAMERA", "INFO"))
        self.assertNotIn(CAMERA_BACKEND_PATH, json.dumps(devices))

    async def test_existing_openrazer_entries_are_unchanged(self) -> None:
        original = keyboard()
        devices = await world(original).devices()
        entry = next(d for d in devices if d["path"] == KEYBOARD)
        self.assertEqual(entry, json.loads(encode_device_snapshots([original]))[0])


class BackendFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_camera_discovery_crash_keeps_every_other_device(self) -> None:
        camera = FakeCamera()
        camera.discover_error = RuntimeError("udevadm exploded")
        with self.assertLogs("open_synapse.peripherals", "ERROR"):
            devices = await world(keyboard(), leviathan(), camera=camera).devices()
        self.assertEqual(sorted(str(d["path"]) for d in devices), sorted([KEYBOARD, LEVIATHAN_RAZER]))
        self.assertIn("audio_controls", next(d for d in devices if d["path"] == LEVIATHAN_RAZER)["capabilities"])

    async def test_missing_helper_scopes_to_the_camera_only(self) -> None:
        camera = FakeCamera()
        camera.snapshots[0].update(available=False, detail="CameraCtrls helper is not installed; run scripts/install-user.sh")
        w = world(keyboard(), leviathan(), camera=camera)
        devices = await w.devices()
        webcam = w.by_kind(devices, "webcam")[0]
        self.assertEqual(webcam["capabilities"], [])
        self.assertIn("scripts/install-user.sh", webcam["status"])
        self.assertEqual(tabs(webcam), ("INFO",))
        self.assertEqual(len(devices), 3)
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_get_camera_controls(webcam["path"])
        self.assertEqual(raised.exception.type, ERROR_INVALID)
        self.assertEqual(camera.reads, [])

    async def test_audio_backend_failure_keeps_other_devices_and_says_why(self) -> None:
        class Broken:
            async def discover(self):  # noqa: ANN202
                raise AudioError("pactl is not installed")

        w = World(FakeRazer(keyboard(), leviathan()), FakeCamera(), Broken())
        devices = await w.devices()
        self.assertEqual(len(devices), 3)
        speaker = next(d for d in devices if d["path"] == LEVIATHAN_RAZER)
        self.assertNotIn("audio_controls", speaker["capabilities"])
        self.assertIn("pactl is not installed", speaker["status"])
        self.assertEqual(len(w.by_kind(devices, "webcam")), 1)

    async def test_busy_camera_surfaces_as_a_device_scoped_failure_not_success(self) -> None:
        w = world(keyboard())
        devices = await w.devices()
        camera_path = w.by_kind(devices, "webcam")[0]["path"]
        speaker_path = w.by_kind(devices, "speaker")[0]["path"]
        w.camera.error = busy_error()
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_set_camera_control(camera_path, "brightness", "10")
        self.assertEqual(raised.exception.type, ERROR_FAILED)
        self.assertEqual(raised.exception.text, "Razer Kiyo Pro: The camera is busy (in use by another application).")
        # The speaker is unaffected by the camera failure.
        self.assertEqual(json.loads(await w.manager.call_get_audio(speaker_path))["percent"], 45)

    async def test_audio_failure_is_reported_with_the_speaker_name(self) -> None:
        class Failing(FakePactl):
            async def __call__(self, args):  # noqa: ANN001, ANN204
                if args[0] == "set-sink-mute":
                    raise AudioError("pactl failed (1): Failure: Connection terminated")
                return await super().__call__(args)

        w = world(pactl=Failing(), camera=FakeCamera(discover=[]))
        path = (await w.devices())[0]["path"]
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_set_audio_muted(path, True)
        self.assertEqual(raised.exception.type, ERROR_FAILED)
        self.assertTrue(raised.exception.text.endswith(": The sound server rejected the request."))
        self.assertNotIn("Connection terminated", raised.exception.text)

    async def test_backend_discovery_is_throttled_between_polls(self) -> None:
        camera = FakeCamera()
        now = [0.0]
        w = World(FakeRazer(keyboard()), camera, None, discovery_interval=5.0)
        w.hub._clock = lambda: now[0]
        for tick in (0.0, 1.0, 2.0):
            now[0] = tick
            await w.hub.list_devices()
            await w.hub._task
        self.assertEqual(camera.discover_calls, 1)
        now[0] = 6.0
        await w.hub.list_devices()
        await w.hub._task
        self.assertEqual(camera.discover_calls, 2)

    async def test_slow_backend_never_delays_openrazer_devices_or_other_backends(self) -> None:
        import asyncio

        release = asyncio.Event()

        class Slow(FakeCamera):
            started = 0

            async def discover(self):  # noqa: ANN202
                Slow.started += 1
                await release.wait()
                return await super().discover()

        w = World(FakeRazer(keyboard(), leviathan()), Slow(), LeviathanAudio(FakePactl()))
        w.hub._first_wait = 0.05
        started = asyncio.get_running_loop().time()
        first = await w.devices()
        self.assertLess(asyncio.get_running_loop().time() - started, 1.0)
        self.assertEqual(sorted(str(d["path"]) for d in first), sorted([KEYBOARD, LEVIATHAN_RAZER]))
        self.assertIn("audio_controls", next(d for d in first if d["path"] == LEVIATHAN_RAZER)["capabilities"])
        # Later polls do not wait for the stuck camera either (and do not start a second discovery).
        started = asyncio.get_running_loop().time()
        await w.devices()
        self.assertLess(asyncio.get_running_loop().time() - started, 0.5)
        self.assertEqual(Slow.started, 1)
        release.set()
        await w.hub._task
        self.assertEqual(len(w.by_kind(await w.devices(), "webcam")), 1)

    async def test_rediscover_forces_a_fresh_scan(self) -> None:
        camera = FakeCamera()
        w = World(FakeRazer(keyboard()), camera, None, discovery_interval=3600.0)
        now = [0.0]
        w.hub._clock = lambda: now[0]
        await w.devices()
        self.assertEqual(camera.discover_calls, 1)
        await w.devices()
        self.assertEqual(camera.discover_calls, 1)
        camera.snapshots.clear()
        now[0] = 100.0
        payload = json.loads(await w.manager.call_refresh_devices())
        self.assertEqual(camera.discover_calls, 2)
        self.assertEqual([d["path"] for d in payload], [KEYBOARD])

    async def test_failed_backend_text_never_carries_device_paths_or_raw_output(self) -> None:
        w = world(keyboard(), leviathan())
        devices = await w.devices()
        camera_path = w.by_kind(devices, "webcam")[0]["path"]
        raw = "Permission denied opening the camera: ERROR:root:os.open(/dev/v4l/by-id/usb-Razer_Kiyo)"
        w.camera.error = CameraError("permission_denied", raw)
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_get_camera_controls(camera_path)
        self.assertEqual(raised.exception.text, "Razer Kiyo Pro: Permission denied opening the camera.")
        w.camera.error = CameraError("failed", "helper said /home/u/.local/share/x exploded")
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_get_camera_controls(camera_path)
        self.assertNotIn("/home", raised.exception.text)


class NamesAndOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_blank_peripheral_names_fall_back_and_never_break_the_refresh(self) -> None:
        pactl = FakePactl()
        pactl.sinks[2]["description"] = "   "
        camera = FakeCamera()
        camera.snapshots[0]["name"] = " \t "
        devices = await world(keyboard(), pactl=pactl, camera=camera).devices()
        self.assertEqual(sorted(str(d["name"]) for d in devices if d.get("kind")), ["Razer Kiyo Pro", "Razer Leviathan V2 X"])

    async def test_openrazer_devices_come_first(self) -> None:
        devices = await world(keyboard(), leviathan()).devices()
        paths = [str(d["path"]) for d in devices]
        self.assertTrue(paths[0].startswith("/org/razer/"))
        self.assertTrue(all(p.startswith("/net/it247/") for p in paths[2:]) or len(paths) == 3)
        self.assertEqual(paths[:2], sorted(paths[:2]))
        self.assertTrue(paths[-1].startswith("/net/it247/"))


class RealNamespaceIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_looking_serials_do_not_split_the_speaker(self) -> None:
        # udev's ID_SERIAL and OpenRazer's protocol serial are different namespaces.
        pactl = FakePactl()
        pactl.sinks[2]["properties"]["device.serial"] = "Razer_Razer_Leviathan_V2_X_000000000000000"
        razer = leviathan()
        razer["serial"] = "PM2236H01234567"
        w = world(razer, pactl=pactl, camera=FakeCamera(discover=[]))
        devices = await w.devices()
        self.assertEqual(len(devices), 1)
        self.assertEqual(tabs(devices[0]), ("AUDIO", "LIGHTING", "INFO"))
        self.assertNotIn("status", devices[0])

    async def test_two_matching_sinks_without_an_openrazer_entry_give_one_info_only_card(self) -> None:
        pactl = FakePactl()
        pactl.sinks.append(_sink(2001, "alsa_output.usb-Razer_second.analog-stereo", "0x1532", "0x054a", 20))
        w = world(keyboard(), pactl=pactl, camera=FakeCamera(discover=[]))
        speakers = w.by_kind(await w.devices(), "speaker")
        self.assertEqual(len(speakers), 1)
        self.assertEqual(speakers[0]["capabilities"], [])
        self.assertEqual(speakers[0]["status"], STATUS_AMBIGUOUS_OUTPUTS)
        self.assertEqual(tabs(speakers[0]), ("INFO",))
        self.assertEqual(pactl.writes, [])


class DiscoveryConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_forced_refreshes_share_one_discovery_and_are_rate_limited(self) -> None:
        import asyncio

        camera = FakeCamera()
        gate = asyncio.Event()
        original = camera.discover

        async def slow():  # noqa: ANN202
            await gate.wait()
            return await original()

        camera.discover = slow
        w = World(FakeRazer(keyboard()), camera, None, discovery_interval=3600.0)
        now = [0.0]
        w.hub._clock = lambda: now[0]
        w.hub._first_wait = 0.01
        await w.devices()
        gate.set()
        await w.hub._task
        calls_before = camera.discover_calls
        now[0] = 10.0
        gate.clear()
        waiters = [asyncio.ensure_future(w.hub.rediscover()) for _ in range(50)]
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.gather(*waiters)
        self.assertEqual(camera.discover_calls, calls_before + 1)
        # A forced refresh right after a finished scan is skipped.
        await w.hub.rediscover()
        self.assertEqual(camera.discover_calls, calls_before + 1)
        now[0] = 12.0
        await w.hub.rediscover()
        self.assertEqual(camera.discover_calls, calls_before + 2)

    async def test_a_slow_older_discovery_never_overwrites_a_newer_one(self) -> None:
        import asyncio

        gates = [asyncio.Event(), asyncio.Event()]
        names = ["OLD CAMERA", "NEW CAMERA"]

        class Gated(FakeCamera):
            calls = 0

            async def discover(self):  # noqa: ANN202
                index = Gated.calls
                Gated.calls += 1
                await gates[index].wait()
                snapshot = dict(self.snapshots[0], name=names[index])
                return [snapshot]

        w = World(FakeRazer(keyboard()), Gated(), None, discovery_interval=3600.0)
        w.hub._first_wait = 0.01
        await w.devices()  # first discovery is stuck
        first = w.hub._task
        refresh = asyncio.ensure_future(w.hub.rediscover())
        await asyncio.sleep(0.02)
        gates[1].set()
        await refresh
        self.assertEqual([d["name"] for d in w.by_kind(await w.devices(), "webcam")], ["NEW CAMERA"])
        gates[0].set()
        await first
        self.assertEqual([d["name"] for d in w.by_kind(await w.devices(), "webcam")], ["NEW CAMERA"])


class FailureMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_unclassified_and_missing_helper_errors_say_what_to_do_next(self) -> None:
        w = world(keyboard(), camera=None)
        path = w.by_kind(await w.devices(), "webcam")[0]["path"]
        w.camera.error = CameraError("failed", "readback exploded at /dev/video3")
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_get_camera_controls(path)
        self.assertIn("open-synapse daemon log", raised.exception.text)
        self.assertNotIn("/dev", raised.exception.text)
        w.camera.error = CameraError("helper_missing", "helper at /home/u/x missing")
        with self.assertRaises(DBusError) as raised:
            await w.manager.call_get_camera_controls(path)
        self.assertIn("scripts/install-user.sh", raised.exception.text)
        self.assertNotIn("/home", raised.exception.text)


class ServiceValidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.w = world(keyboard(), leviathan())
        devices = await self.w.devices()
        self.camera = self.w.by_kind(devices, "webcam")[0]["path"]
        self.speaker = LEVIATHAN_RAZER

    async def reject(self, method: str, *args: object) -> DBusError:
        with self.assertRaises(DBusError) as raised:
            await getattr(self.w.manager, f"call_{method}")(*args)
        self.assertEqual(raised.exception.type, ERROR_INVALID, raised.exception.text)
        return raised.exception

    def assert_untouched(self) -> None:
        self.assertEqual(self.w.camera.reads, [])
        self.assertEqual(self.w.camera.writes, [])
        self.assertEqual(self.w.audio._runner.writes, [])  # type: ignore[attr-defined]

    async def test_method_signatures(self) -> None:
        methods = {m.name: (m.in_signature, m.out_signature) for m in ServiceInterface._get_methods(self.w.interface)}
        for name, signature in {
            "GetCameraControls": ("s", "s"),
            "SetCameraControl": ("sss", "s"),
            "GetAudio": ("s", "s"),
            "SetAudioVolume": ("su", "s"),
            "SetAudioMuted": ("sb", "s"),
        }.items():
            self.assertEqual(methods[name], signature)

    async def test_arbitrary_and_unissued_paths_are_rejected_before_any_backend_call(self) -> None:
        for path in (
            "",
            "/dev/video0",
            CAMERA_BACKEND_PATH,
            AUDIO_BACKEND_PATH,
            "pulse:sink:whatever",
            "../etc/passwd",
            "/net/it247/OpenSynapse/camera/0000000000000000",
            "/net/it247/OpenSynapse/audio/0000000000000000",
            KEYBOARD,
        ):
            with self.subTest(path=path):
                await self.reject("get_camera_controls", path)
                await self.reject("set_camera_control", path, "brightness", "5")
                await self.reject("get_audio", path)
                await self.reject("set_audio_volume", path, 5)
                await self.reject("set_audio_muted", path, True)
        self.assert_untouched()

    async def test_paths_do_not_cross_between_camera_and_audio(self) -> None:
        await self.reject("get_audio", self.camera)
        await self.reject("set_audio_volume", self.camera, 20)
        await self.reject("get_camera_controls", self.speaker)
        await self.reject("set_camera_control", self.speaker, "brightness", "20")
        self.assert_untouched()

    async def test_invalid_control_ids_and_values_never_reach_the_camera(self) -> None:
        for control_id in ("", "../x", "a b", "x" * 65, "a;b", "brightness\n"):
            with self.subTest(control_id=control_id):
                await self.reject("set_camera_control", self.camera, control_id, "5")
        for value_json in ("", "1.5", "null", "[1]", '{"a":1}', "NaN", "Infinity", "{", '"' + "x" * 65 + '"', "x" * 300, '"a\\u0000b"', "1e3"):
            with self.subTest(value_json=value_json):
                await self.reject("set_camera_control", self.camera, "brightness", value_json)
        self.assertEqual(self.w.camera.writes, [])

    async def test_invalid_audio_values_are_rejected(self) -> None:
        await self.reject("set_audio_volume", self.speaker, 101)
        await self.reject("set_audio_volume", self.speaker, 2**32 - 1)
        self.assertEqual(self.w.audio._runner.writes, [])  # type: ignore[attr-defined]
        # The wire layer already refuses wrong types, as the real marshaller does.
        with self.assertRaises(AssertionError):
            await self.w.manager.call_set_audio_muted(self.speaker, 1)
        with self.assertRaises(AssertionError):
            await self.w.manager.call_set_audio_volume(self.speaker, -1)

    async def test_valid_values_reach_the_camera_with_their_json_types(self) -> None:
        for control_id, value_json, expected in (
            ("brightness", "200", 200),
            ("hdr", "true", True),
            ("fov", '"90"', "90"),
        ):
            reply = json.loads(await self.w.manager.call_set_camera_control(self.camera, control_id, value_json))
            self.assertEqual(reply["value"], expected)
            self.assertEqual(type(self.w.camera.writes[-1][2]), type(expected))
        self.assertEqual(reply["value_source"], "last_applied")
        self.assertEqual([w[0] for w in self.w.camera.writes], [CAMERA_BACKEND_PATH] * 3)

    async def test_backend_rejections_map_to_invalid_argument_with_the_device_name(self) -> None:
        error = await self.reject("set_camera_control", self.camera, "focus_absolute", "5")
        self.assertEqual(error.text, "Razer Kiyo Pro: Focus Absolute is inactive in the current camera mode.")
        error = await self.reject("set_camera_control", self.camera, "nonexistent", "5")
        self.assertIn("no control", error.text)

    async def test_without_a_peripheral_controller_the_methods_fail_clearly(self) -> None:
        from open_synapse.ipc import create_device_manager_interface
        from peripheral_support import InProcessManager

        manager = InProcessManager(create_device_manager_interface(self.w.state))
        with self.assertRaises(DBusError) as raised:
            await manager.call_get_audio(self.speaker)
        self.assertEqual(raised.exception.type, ERROR_FAILED)


class SnapshotContractTests(unittest.TestCase):
    def test_kind_and_status_are_validated(self) -> None:
        base = keyboard()
        encoded = json.loads(encode_device_snapshots([{**base, "kind": "webcam", "status": "ok"}]))
        self.assertEqual((encoded[0]["kind"], encoded[0]["status"]), ("webcam", "ok"))
        for extra in ({"kind": "toaster"}, {"kind": 3}, {"status": ""}, {"status": 5}):
            with self.subTest(extra=extra), self.assertRaises(SnapshotValidationError):
                encode_device_snapshots([{**base, **extra}])
        with self.assertRaises(SnapshotValidationError):
            encode_device_snapshots([{**base, "colour": "green"}])


class TypedClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.w = world(keyboard())
        self.client = self.w.client
        await self.client.connect()
        devices = await self.client.list_devices()
        self.camera = next(d["path"] for d in devices if d.get("kind") == "webcam")
        self.speaker = next(d["path"] for d in devices if d.get("kind") == "speaker")

    async def test_camera_controls_are_typed(self) -> None:
        controls = {c.id: c for c in await self.client.get_camera_controls(self.camera)}
        self.assertIsInstance(controls["brightness"], CameraControlInfo)
        self.assertEqual((controls["brightness"].min, controls["brightness"].max, controls["brightness"].step), (0, 255, 1))
        self.assertEqual(controls["fov"].choices, ("65", "78", "90"))
        self.assertEqual((controls["hdr"].value, controls["hdr"].value_source), (None, "unknown"))
        self.assertTrue(controls["focus_absolute"].inactive)
        applied = await self.client.set_camera_control(self.camera, "hdr", True)
        self.assertEqual((applied.value, applied.value_source), (True, "last_applied"))

    async def test_refresh_devices_asks_the_daemon_to_rediscover(self) -> None:
        before = self.w.camera.discover_calls
        self.w.hub._clock = lambda: time.monotonic() + 10  # past the forced-scan rate limit
        devices = await self.client.refresh_devices()
        self.assertEqual(self.w.camera.discover_calls, before + 1)
        self.assertEqual(len(devices), 3)

    async def test_volume_above_100_percent_is_reported_and_can_be_lowered(self) -> None:
        for sink in self.w.audio._runner.sinks:  # type: ignore[attr-defined]
            if sink["properties"]["device.product.id"] == "0x054a":
                for channel in sink["volume"].values():
                    channel["value_percent"] = "120%"
        self.assertEqual(await self.client.get_audio(self.speaker), AudioInfo(120, False))
        self.assertEqual(await self.client.set_audio_volume(self.speaker, 50), AudioInfo(50, False))

    async def test_audio_is_typed_and_writes_round_trip(self) -> None:
        self.assertEqual(await self.client.get_audio(self.speaker), AudioInfo(45, False))
        self.assertEqual(await self.client.set_audio_volume(self.speaker, 20), AudioInfo(20, False))
        self.assertEqual(await self.client.set_audio_muted(self.speaker, True), AudioInfo(20, True))

    async def test_client_surfaces_daemon_rejections_as_readable_errors(self) -> None:
        with self.assertRaisesRegex(ClientError, "Unknown or disconnected speaker"):
            await self.client.get_audio("/net/it247/OpenSynapse/audio/ffffffffffffffff")
        with self.assertRaisesRegex(ClientError, "not a valid device identifier"):
            await self.client.get_camera_controls(CAMERA_BACKEND_PATH)
        with self.assertRaisesRegex(ClientError, "Unknown or disconnected camera"):
            await self.client.get_camera_controls("/dev/video0")
        with self.assertRaisesRegex(ClientError, "control id is not valid"):
            await self.client.set_camera_control(self.camera, "../x", 1)
        with self.assertRaisesRegex(ClientError, "boolean, whole number or text"):
            await self.client.set_camera_control(self.camera, "brightness", 1.5)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ClientError, "0 through 100"):
            await self.client.set_audio_volume(self.speaker, 120)
        self.w.camera.error = busy_error()
        with self.assertRaisesRegex(ClientError, "Razer Kiyo Pro: The camera is busy"):
            await self.client.set_camera_control(self.camera, "brightness", 5)

    async def test_older_daemon_without_the_methods_is_reported_as_unavailable(self) -> None:
        class Old:
            pass

        client = AppClient(use_bus=False)
        client._manager = Old()
        with self.assertRaises(BackendUnavailableError):
            await client.get_audio("/x")
        client._manager = None
        with self.assertRaises(BackendUnavailableError):
            await client.get_camera_controls("/x")

    async def test_malformed_daemon_replies_are_rejected(self) -> None:
        class Stub:
            def __init__(self, payload: str) -> None:
                self.payload = payload

            async def call_get_camera_controls(self, path: str) -> str:
                return self.payload

            async def call_get_audio(self, path: str) -> str:
                return self.payload

        client = AppClient(use_bus=False)
        bad_control = {
            "id": "x", "label": "X", "type": "slider", "value": 1, "default": 1, "min": 0, "max": 1,
            "step": 1, "choices": [], "read_only": False, "inactive": False, "value_source": "live",
        }
        for payload in (
            json.dumps([bad_control]),
            json.dumps([{**bad_control, "type": "integer", "value_source": "guess"}]),
            json.dumps([{**bad_control, "type": "integer", "min": 5, "max": 1}]),
            json.dumps([{**bad_control, "type": "menu", "choices": ["a"], "value": "b"}]),
            json.dumps([{**bad_control, "type": "boolean", "value": 1}]),
            "not json",
        ):
            with self.subTest(payload=payload[:40]):
                client._manager = Stub(payload)
                with self.assertRaises(ClientError):
                    await client.get_camera_controls("/x")
        for payload in ('{"percent":-1,"muted":false}', '{"percent":true,"muted":false}', '{"percent":5}', "[]"):
            with self.subTest(payload=payload):
                client._manager = Stub(payload)
                with self.assertRaises(ClientError):
                    await client.get_audio("/x")


SPEAKER_RGB_PATH = OPENRGB_PATH_PREFIX + "dc3b381138e97414"

class RecordingTransport:
    """An OpenRazer lighting transport that only records that it was touched."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_interface_methods(self, object_path: str) -> dict[str, set[str]]:
        self.calls.append("get_interface_methods")
        return {}

    async def call_misc(self, object_path: str, method: str) -> object:
        self.calls.append("call_misc")
        return None

    async def call_lighting(self, object_path: str, interface_name: str, method: str, *arguments: object) -> object:
        self.calls.append("call_lighting")
        return None

    async def get_effect_sync(self) -> bool:
        self.calls.append("get_effect_sync")
        return False

    async def set_effect_sync(self, enabled: bool) -> None:
        self.calls.append("set_effect_sync")


class FakeOpenRgbSource:
    """What the hub needs from OpenRgbSpeakerSource: its snapshots and its status."""

    def __init__(self, *, present: bool = True, status: str | None = None) -> None:
        self.present = present
        self.status = None if present else (status or STATUS_OPENRGB_SPEAKER_NOT_DETECTED)

    def snapshots(self) -> list[dict[str, object]]:
        if not self.present:
            return []
        return [
            {
                "path": SPEAKER_RGB_PATH,
                "name": "Razer Leviathan V2 X",
                "vid": 0x1532,
                "pid": 0x054A,
                "serial": "SPEAKERFAKE0001",
                "firmware": "v1.7",
                "capabilities": ["brightness", "hardware_lighting"],
            }
        ]


class OpenRgbHubTests(unittest.IsolatedAsyncioTestCase):
    async def test_openrgb_speaker_and_audio_endpoint_merge_into_one_card(self) -> None:
        w = world(keyboard(), camera=FakeCamera(discover=[]), openrgb=FakeOpenRgbSource())
        devices = await w.devices()
        speakers = w.by_kind(devices, "speaker")
        self.assertEqual([d["path"] for d in speakers], [SPEAKER_RGB_PATH])
        self.assertEqual(len(devices), 2)
        self.assertEqual(speakers[0]["capabilities"], ["audio_controls", "brightness", "hardware_lighting"])
        self.assertEqual(tabs(speakers[0]), ("AUDIO", "LIGHTING", "INFO"))
        self.assertNotIn("status", speakers[0])
        state = json.loads(await w.manager.call_set_audio_volume(SPEAKER_RGB_PATH, 30))
        self.assertEqual(state, {"muted": False, "percent": 30})
        self.assertEqual([c[1] for c in w.audio._runner.writes], [LEV])  # type: ignore[attr-defined]

    async def test_openrazer_leviathan_wins_and_the_openrgb_entry_is_dropped(self) -> None:
        w = world(keyboard(), leviathan(), camera=FakeCamera(discover=[]), openrgb=FakeOpenRgbSource())
        devices = await w.devices()
        speakers = w.by_kind(devices, "speaker")
        self.assertEqual([d["path"] for d in speakers], [LEVIATHAN_RAZER])
        self.assertNotIn("status", speakers[0])
        self.assertIn("audio_controls", speakers[0]["capabilities"])
        self.assertNotIn(SPEAKER_RGB_PATH, json.dumps(devices))

    async def test_without_lighting_the_card_keeps_audio_and_info_and_names_the_reason(self) -> None:
        for reason in (
            STATUS_OPENRGB_SERVER_DOWN,
            STATUS_OPENRGB_SPEAKER_NOT_DETECTED,
            STATUS_OPENRGB_AMBIGUOUS,
        ):
            with self.subTest(reason=reason):
                source = FakeOpenRgbSource(present=False, status=reason)
                w = world(keyboard(), camera=FakeCamera(discover=[]), openrgb=source, openrgb_installed=lambda: True)
                speaker = w.by_kind(await w.devices(), "speaker")[0]
                self.assertTrue(str(speaker["path"]).startswith(AUDIO_PATH_PREFIX))
                self.assertEqual(speaker["capabilities"], ["audio_controls"])
                self.assertEqual(tabs(speaker), ("AUDIO", "INFO"))
                self.assertEqual(speaker["status"], reason)

    async def test_server_down_without_the_openrgb_binary_says_it_is_not_installed(self) -> None:
        source = FakeOpenRgbSource(present=False, status=STATUS_OPENRGB_SERVER_DOWN)
        w = world(keyboard(), camera=FakeCamera(discover=[]), openrgb=source, openrgb_installed=lambda: False)
        speaker = w.by_kind(await w.devices(), "speaker")[0]
        self.assertEqual(speaker["status"], STATUS_OPENRGB_NOT_INSTALLED)
        self.assertIn("OpenRGB is not installed", STATUS_OPENRGB_NOT_INSTALLED)
        self.assertIn("Speaker lighting through OpenRGB", STATUS_OPENRGB_NOT_INSTALLED)
        self.assertIn("README", STATUS_OPENRGB_NOT_INSTALLED)

    async def test_missing_binary_does_not_hide_other_openrgb_reasons(self) -> None:
        source = FakeOpenRgbSource(present=False, status=STATUS_OPENRGB_AMBIGUOUS)
        w = world(keyboard(), camera=FakeCamera(discover=[]), openrgb=source, openrgb_installed=lambda: False)
        speaker = w.by_kind(await w.devices(), "speaker")[0]
        self.assertEqual(speaker["status"], STATUS_OPENRGB_AMBIGUOUS)

    async def test_hub_follows_the_source_on_every_listing(self) -> None:
        source = FakeOpenRgbSource()
        w = world(keyboard(), camera=FakeCamera(discover=[]), openrgb=source, openrgb_installed=lambda: True)
        first = w.by_kind(await w.devices(), "speaker")
        self.assertEqual([d["path"] for d in first], [SPEAKER_RGB_PATH])
        source.present, source.status = False, STATUS_OPENRGB_SPEAKER_NOT_DETECTED
        second = w.by_kind(await w.devices(), "speaker")
        self.assertEqual(len(second), 1)
        self.assertTrue(str(second[0]["path"]).startswith(AUDIO_PATH_PREFIX))
        self.assertEqual(second[0]["status"], STATUS_OPENRGB_SPEAKER_NOT_DETECTED)
        source.present, source.status = True, None
        third = w.by_kind(await w.devices(), "speaker")
        self.assertEqual([d["path"] for d in third], [SPEAKER_RGB_PATH])


class OpenRgbLightingRoutingTests(SysfsCase):
    async def asyncSetUp(self) -> None:
        self.add_hidraw(13, "0003", 0x1532, 0x054A)
        self.rgb = FakeOpenRgbClient((speaker_controller(),))
        self.source = OpenRgbSpeakerSource(
            self.rgb,  # type: ignore[arg-type]
            usb_state=lambda: OLD_USB,
            sysfs_root=self.sysfs,
        )
        await self.source.poll()
        self.transport = RecordingTransport()
        self.controller = LightingController(
            [
                OpenRazerLightingBackend(self.transport),  # type: ignore[arg-type]
                OpenRgbLightingBackend(self.rgb, self.source),  # type: ignore[arg-type]
            ],
            FakeLightingStore(None, None),
        )
        self.controller.sync_devices(self.source.current_devices)
        await self.controller.wait_idle()

    def test_openrazer_backend_owns_razer_paths_and_not_openrgb_ones(self) -> None:
        backend = OpenRazerLightingBackend(RecordingTransport())  # type: ignore[arg-type]
        razer = DiscoveredDevice(object_path=LEVIATHAN_RAZER, name="Razer Leviathan V2 X", usb_vid=0x1532, usb_pid=0x054A)
        openrgb = DiscoveredDevice(object_path=SPEAKER_RGB_PATH, name="Razer Leviathan V2 X", usb_vid=0x1532, usb_pid=0x054A)
        self.assertTrue(backend.owns(razer))
        self.assertFalse(backend.owns(openrgb))

    async def test_speaker_lighting_goes_to_openrgb_and_never_to_openrazer(self) -> None:
        payload = await self.controller.get_lighting(SPEAKER_RGB_PATH)
        self.assertEqual(
            [effect["id"] for effect in payload["effects"]],
            ["static", "spectrum", "wave", "breathing_single", "breathing_dual", "breathing_random", "none"],
        )
        self.assertIsNone(payload["matrix"])
        self.assertFalse(payload["per_key"])
        await self.controller.set_effect(
            SPEAKER_RGB_PATH,
            {
                "type": "hardware", "effect": "static", "color": {"red": 0, "green": 255, "blue": 0},
                "secondary_color": None, "speed": None, "direction": None,
            },
        )
        await self.controller.set_brightness(SPEAKER_RGB_PATH, 40)
        self.assertEqual([index for index, _ in self.rgb.updates], [0, 0])
        self.assertEqual([mode.name for _, mode in self.rgb.updates], ["Static", "Static"])
        self.assertEqual(self.transport.calls, [])

    async def test_brightness_is_shown_on_a_fresh_install_and_survives_set_effect(self) -> None:
        self.assertEqual((await self.controller.get_lighting(SPEAKER_RGB_PATH))["brightness"], 100)
        spectrum = {
            "type": "hardware", "effect": "spectrum", "color": None,
            "secondary_color": None, "speed": None, "direction": None,
        }
        await self.controller.set_effect(SPEAKER_RGB_PATH, spectrum)  # stores brightness None
        self.assertEqual((await self.controller.get_lighting(SPEAKER_RGB_PATH))["brightness"], 100)
        await self.controller.set_brightness(SPEAKER_RGB_PATH, 40)
        await self.controller.set_effect(SPEAKER_RGB_PATH, spectrum)
        self.assertEqual((await self.controller.get_lighting(SPEAKER_RGB_PATH))["brightness"], 40)


    async def test_moving_brightness_on_a_fresh_store_sends_no_packet_until_an_effect(self) -> None:
        await self.controller.set_brightness(SPEAKER_RGB_PATH, 40)
        self.assertEqual(self.rgb.updates, [])  # OpenRGB's active mode (Direct) is never resent
        self.assertEqual((await self.controller.get_lighting(SPEAKER_RGB_PATH))["brightness"], 40)
        await self.controller.set_effect(
            SPEAKER_RGB_PATH,
            {
                "type": "hardware", "effect": "spectrum", "color": None,
                "secondary_color": None, "speed": None, "direction": None,
            },
        )
        self.assertEqual(
            [(index, mode.name, mode.brightness) for index, mode in self.rgb.updates],
            [(0, "Spectrum Cycle", 102)],
        )


if __name__ == "__main__":
    unittest.main()
