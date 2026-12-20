from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from open_synapse import camera
from open_synapse.camera import (
    CameraController,
    CameraError,
    CameraValidationError,
    HelperResult,
    RunnerTimeout,
    UdevVideoSystem,
    VideoNode,
    parse_control_list,
)

BY_ID0 = "/dev/v4l/by-id/usb-Razer_Inc_Razer_Kiyo_Pro-video-index0"
BY_ID1 = "/dev/v4l/by-id/usb-Razer_Inc_Razer_Kiyo_Pro-video-index1"

UDEV_CAPTURE = """\
DEVPATH=/devices/pci0000:00/0000:00:01.2/0000:22:00.0/usb1/1-4/1-4:1.0/video4linux/video0
DEVNAME=/dev/video0
ID_V4L_VERSION=2
ID_V4L_PRODUCT=Razer Kiyo Pro
ID_V4L_CAPABILITIES=:capture:
ID_MODEL_ID=0e05
ID_VENDOR_ID=1532
USEC_INITIALIZED=1000
DEVLINKS=/dev/v4l/by-id/usb-Razer_Inc_Razer_Kiyo_Pro-video-index0 /dev/v4l/by-path/pci-0000:22:00.0-usb-0:4:1.0-video-index0
"""
UDEV_META = (
    UDEV_CAPTURE.replace("/dev/video0", "/dev/video1")
    .replace("video-index0", "video-index1")
    .replace("=:capture:", "=:")
)

# Captured read-only from a Kiyo Pro (v0.6.10 --list), trimmed.
LIST_OUTPUT = """\
Basic / Crop
 kiyo_pro_fov = None\t( values: narrow, medium, wide )
 zoom_absolute = 100\t( default: 100 min: 100 max: 400 )
 pan_absolute = 0\t( default: 0 min: -36000 max: 36000 step: 3600 )
Basic / Focus
 focus_automatic_continuous = 1\t( default: 1 min: 0 max: 1 )
 focus_absolute = 264\t( default: 0 min: 0 max: 600 ) | inactive
 kiyo_pro_af_mode = None\t( values: passive, responsive )
Exposure / Exposure
 auto_exposure = aperture_priority_mode\t( default: aperture_priority_mode values: manual_mode, aperture_priority_mode )
 gain = 0\t( default: 0 min: 0 max: 255 )
Exposure / Dynamic Range
 kiyo_pro_hdr = None\t( values: off, on )
 kiyo_pro_hdr_mode = None\t( values: bright, dark )
Color / Color Preset
 color_preset\t\t( buttons: default, blossom )
Color / Color
 brightness = 128\t( default: 128 min: 0 max: 255 step: 5 )
 sharpness = 128\t( default: 128 min: 0 max: 255 ) | readonly
Advanced / Cameractrlsd
 systemd_cameractrlsd = False\t( default: None min: None max: None )
Capture / Capture
 pixelformat = NV12\t( values: YUYV, MJPG, H264, NV12 )
 fps = 30\t( values: 30, 24 )
Capture / Info
 card = Razer Kiyo Pro
Settings / Save
 kiyo_pro_save\t\t( buttons: save )
 preset\t\t( buttons: load_1, load_2 )
"""


def kiyo_node(sys_name="video0", dev="/dev/video0", capture=True, vendor="1532",
              product="0e05", generation="1000", index=0):
    return VideoNode(
        sys_name=sys_name,
        dev_name=dev,
        links=(f"/dev/v4l/by-id/usb-Razer_Inc_Razer_Kiyo_Pro-video-index{index}",),
        vendor_id=vendor,
        product_id=product,
        capabilities=frozenset({"capture"} if capture else ()),
        product_name="Razer Kiyo Pro",
        generation=generation,
    )


class FakeSystem:
    def __init__(self, nodes: Sequence[VideoNode]):
        self.nodes = list(nodes)
        self.error: Exception | None = None

    async def list_nodes(self):
        if self.error:
            raise self.error
        return tuple(self.nodes)


class FakeCamera:
    """Fake runner standing in for the helper and the hardware behind it."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.values = {"brightness": 128, "gain": 0, "focus_automatic_continuous": 1}
        self.write_result: HelperResult | None = None
        self.list_result: HelperResult | None = None
        self.delay = 0.0
        self.active = 0
        self.max_active = 0
        self.events: list[str] = []

    @property
    def writes(self):
        return [c for c in self.calls if "-c" in c]

    def render(self) -> str:
        out = LIST_OUTPUT
        for key, value in self.values.items():
            for line in out.splitlines():
                if line.startswith(f" {key} = "):
                    head, _, tail = line.partition("\t")
                    out = out.replace(line, f" {key} = {value}\t{tail}")
        return out

    async def __call__(self, argv: Sequence[str], timeout: float) -> HelperResult:
        self.calls.append(list(argv))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            tag = argv[argv.index("-c") + 1] if "-c" in argv else "list"
            self.events.append(f"start {tag}")
            if self.delay:
                await asyncio.sleep(self.delay)
            self.events.append(f"end {tag}")
            if "-c" in argv:
                if self.write_result is not None:
                    return self.write_result
                key, _, raw = argv[argv.index("-c") + 1].partition("=")
                if key == "brightness":
                    # firmware clamps silently; only readback shows the truth
                    self.values[key] = min(int(raw), 200)
                elif key in self.values:
                    self.values[key] = int(raw)
                return HelperResult(0, "", "")
            if self.list_result is not None:
                return self.list_result
            return HelperResult(0, self.render(), "")
        finally:
            self.active -= 1


class CameraTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.helper = Path(tmp.name) / "cameractrls.py"
        self.helper.write_bytes(b"# fake pinned helper\n")
        patcher = mock.patch.object(
            camera, "HELPER_SHA256", hashlib.sha256(self.helper.read_bytes()).hexdigest()
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.system = FakeSystem([
            kiyo_node(),
            kiyo_node("video1", "/dev/video1", capture=False, index=1),
        ])
        self.cam = FakeCamera()
        self.ctl = CameraController(
            system=self.system, runner=self.cam, helper_path=self.helper
        )

    async def snapshot_path(self) -> str:
        (snap,) = await self.ctl.discover()
        return snap["path"]


class DiscoveryTests(CameraTestCase):
    async def test_capture_and_metadata_node_yield_one_snapshot(self):
        snaps = await self.ctl.discover()
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["path"], BY_ID0)
        self.assertEqual((snaps[0]["vendor_id"], snaps[0]["product_id"]), ("1532", "0e05"))
        self.assertTrue(snaps[0]["available"])
        self.assertEqual(self.cam.calls, [], "discovery must not run the helper")

    async def test_matches_by_capability_not_node_number(self):
        # Metadata node enumerates first and holds the lower number.
        self.system.nodes = [
            kiyo_node("video0", "/dev/video0", capture=False, index=1),
            kiyo_node("video5", "/dev/video5", capture=True, index=0),
        ]
        (snap,) = await self.ctl.discover()
        self.assertEqual(snap["path"], BY_ID0)

    async def test_wrong_usb_identity_is_ignored(self):
        self.system.nodes = [
            kiyo_node(vendor="046d", product="0e05"),
            kiyo_node("video2", "/dev/video2", product="0e04"),
            kiyo_node("video3", "/dev/video3", capture=False),
        ]
        self.assertEqual(await self.ctl.discover(), ())

    async def test_discovery_failure_is_contained(self):
        self.system.error = RuntimeError("udev exploded")
        self.assertEqual(await self.ctl.discover(), ())

    async def test_missing_helper_is_camera_scoped(self):
        ctl = CameraController(
            system=self.system, runner=self.cam, helper_path=self.helper.with_name("nope.py")
        )
        (snap,) = await ctl.discover()
        self.assertFalse(snap["available"])
        self.assertIn("not installed", snap["detail"])
        with self.assertRaises(CameraError) as cm:
            await ctl.get_controls(BY_ID0)
        self.assertEqual(cm.exception.code, camera.ERR_HELPER_MISSING)
        self.assertEqual(self.cam.calls, [])

    async def test_helper_with_wrong_hash_is_refused(self):
        self.helper.write_bytes(b"# tampered\n")
        with self.assertRaises(CameraError) as cm:
            await self.ctl.get_controls(BY_ID0)
        self.assertEqual(cm.exception.code, camera.ERR_HELPER_MISSING)
        self.assertIn("refusing", cm.exception.message)
        self.assertEqual(self.cam.calls, [])

    async def test_fifo_at_helper_path_does_not_block(self):
        fifo = self.helper.with_name("fifo.py")
        os.mkfifo(fifo)
        ctl = CameraController(system=self.system, runner=self.cam, helper_path=fifo)
        (snap,) = await asyncio.wait_for(ctl.discover(), 2)
        self.assertFalse(snap["available"])
        with self.assertRaises(CameraError) as cm:
            await asyncio.wait_for(ctl.get_controls(BY_ID0), 2)
        self.assertEqual(cm.exception.code, camera.ERR_HELPER_MISSING)
        self.assertEqual(self.cam.calls, [])

    async def test_helper_symlink_is_refused(self):
        link = self.helper.with_name("link.py")
        os.symlink(self.helper, link)
        ctl = CameraController(system=self.system, runner=self.cam, helper_path=link)
        with self.assertRaises(CameraError):
            await ctl.get_controls(BY_ID0)
        self.assertEqual(self.cam.calls, [])

    async def test_udev_system_reads_properties_without_helper(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("video0", "video1", "media0", "videox"):
                os.mkdir(os.path.join(root, name))
            seen: list[Sequence[str]] = []

            async def udev(argv, timeout):
                seen.append(argv)
                text = UDEV_CAPTURE if argv[-1].endswith("video0") else UDEV_META
                return HelperResult(0, text, "")

            ctl = CameraController(
                system=UdevVideoSystem(udev, sysfs_root=root),
                runner=self.cam,
                helper_path=self.helper,
            )
            snaps = await ctl.discover()
        self.assertEqual([s["path"] for s in snaps], [BY_ID0])
        self.assertEqual(len(seen), 2)  # only videoN directories are queried
        self.assertTrue(all(a[0].endswith("udevadm") and a[1:3] == ("info", "--query=property") for a in seen))


class RealRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_kills_the_process(self):
        with self.assertRaises(RunnerTimeout):
            await asyncio.wait_for(
                camera.run_subprocess([sys.executable, "-c", "import time; time.sleep(30)"], 0.2), 5
            )

    async def test_output_is_capped(self):
        code = "import sys; sys.stdout.write('x' * (1 << 20)); sys.stdout.flush()"
        with self.assertRaises(camera.RunnerOverflow):
            await asyncio.wait_for(camera.run_subprocess([sys.executable, "-c", code], 5), 10)

    async def test_endless_writer_is_killed_at_the_cap(self):
        with tempfile.TemporaryDirectory() as d:
            pidfile = Path(d) / "pid"
            code = (
                "import os, sys\n"
                f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
                "while True:\n"
                "    sys.stdout.write('x' * 65536); sys.stdout.flush()\n"
            )
            start = asyncio.get_running_loop().time()
            with self.assertRaises(camera.RunnerOverflow):
                await asyncio.wait_for(camera.run_subprocess([sys.executable, "-c", code], 20), 25)
            self.assertLess(asyncio.get_running_loop().time() - start, 10)
            pid = int(pidfile.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    async def test_stderr_output_is_capped(self):
        code = "import sys; sys.stderr.write('x' * (1 << 20))"
        with self.assertRaises(camera.RunnerOverflow):
            await asyncio.wait_for(camera.run_subprocess([sys.executable, "-c", code], 5), 10)

    async def test_arguments_are_not_shell_interpreted(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "pwned"
            arg = f"a; touch {marker}; $(touch {marker}) `touch {marker}`"
            result = await camera.run_subprocess(
                [sys.executable, "-c", "import sys; print(sys.argv[1])", arg], 5
            )
            self.assertEqual(result.stdout.strip(), arg)
            self.assertFalse(marker.exists())
            self.assertEqual(result.returncode, 0)

    async def test_captures_exit_code_and_streams(self):
        code = "import sys; print('o'); print('e', file=sys.stderr); sys.exit(3)"
        result = await camera.run_subprocess([sys.executable, "-c", code], 5)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, "o\n", "e\n"))


class ParseTests(unittest.TestCase):
    def test_bounds_flags_and_menus(self):
        listed = parse_control_list(LIST_OUTPUT)
        pan = listed["pan_absolute"]
        self.assertEqual((pan.min, pan.max, pan.step, pan.value), (-36000, 36000, 3600, 0))
        self.assertTrue(listed["focus_absolute"].inactive)
        self.assertTrue(listed["sharpness"].read_only)
        self.assertEqual(listed["focus_automatic_continuous"].type, "boolean")
        ae = listed["auto_exposure"]
        self.assertEqual(ae.choices, ("manual_mode", "aperture_priority_mode"))
        self.assertEqual(ae.value, "aperture_priority_mode")

    def test_menu_default_outside_its_choices_is_dropped(self):
        listed = parse_control_list(" auto_exposure = a\t( default: 3 values: a, b )\n")
        self.assertEqual(listed["auto_exposure"].choices, ("a", "b"))
        self.assertIsNone(listed["auto_exposure"].default)

    def test_non_allowlisted_lines_are_dropped(self):
        listed = parse_control_list(LIST_OUTPUT)
        for dropped in ("kiyo_pro_save", "preset", "color_preset", "pixelformat",
                        "fps", "systemd_cameractrlsd", "card"):
            self.assertNotIn(dropped, listed)

    def test_unsafe_menu_token_or_garbled_ints_are_dropped(self):
        text = (
            " auto_exposure = a\t( default: a values: a, b;rm )\n"
            " gain = x\t( default: 0 min: 0 max: 10 )\n"
            " contrast = 1\t( default: 0 min: 5 max: 1 )\n"
        )
        self.assertEqual(parse_control_list(text), {})


class ControlTests(CameraTestCase):
    async def test_get_controls_reports_sources(self):
        controls = {c.id: c for c in await self.ctl.get_controls(await self.snapshot_path())}
        self.assertEqual(controls["brightness"].value, 128)
        self.assertEqual(controls["brightness"].value_source, "live")
        self.assertEqual(controls["brightness"].step, 5)
        self.assertEqual(controls["kiyo_pro_hdr"].value_source, "unknown")
        self.assertIsNone(controls["kiyo_pro_hdr"].value)
        self.assertEqual(controls["kiyo_pro_fov"].choices, ("narrow", "medium", "wide"))
        self.assertNotIn("kiyo_pro_save", controls)
        self.assertEqual(controls["focus_automatic_continuous"].value, True)

    async def test_helper_invocation_is_argument_list_without_shell(self):
        path = await self.snapshot_path()
        await self.ctl.set_control(path, "kiyo_pro_fov", "wide")
        write = self.cam.writes[0]
        self.assertEqual(write[1:4], ["-I", "-W", "ignore"])
        self.assertEqual(write[4], str(self.helper))
        self.assertEqual(write[5:], ["-d", path, "-c", "kiyo_pro_fov=wide"])

    async def test_standard_value_comes_from_readback_not_request(self):
        path = await self.snapshot_path()
        result = await self.ctl.set_control(path, "brightness", 250)
        self.assertEqual(self.cam.values["brightness"], 200)
        self.assertEqual(result.value, 200)  # hardware clamped; not the requested 250
        self.assertEqual(result.value_source, "live")

    async def test_invalid_requests_never_run_a_write(self):
        path = await self.snapshot_path()
        cases = [
            (path, "brightness", 256, camera.ERR_INVALID_VALUE),
            (path, "brightness", -5, camera.ERR_INVALID_VALUE),
            (path, "brightness", 7, camera.ERR_INVALID_VALUE),  # off-step
            (path, "brightness", "10", camera.ERR_INVALID_VALUE),
            (path, "brightness", True, camera.ERR_INVALID_VALUE),
            (path, "gain", 1.5, camera.ERR_INVALID_VALUE),
            (path, "focus_absolute", 10, camera.ERR_INACTIVE),
            (path, "sharpness", 10, camera.ERR_READ_ONLY),
            (path, "kiyo_pro_save", "save", camera.ERR_UNKNOWN_CONTROL),
            (path, "pixelformat", "MJPG", camera.ERR_UNKNOWN_CONTROL),
            (path, "brightness; rm -rf /", 1, camera.ERR_UNKNOWN_CONTROL),
            (path, "kiyo_pro_fov", "ultra", camera.ERR_INVALID_VALUE),
            (path, "kiyo_pro_fov", "wide,gain=255", camera.ERR_INVALID_VALUE),
            (path, "kiyo_pro_hdr", "maybe", camera.ERR_INVALID_VALUE),
            (path, "auto_exposure", "bogus", camera.ERR_INVALID_VALUE),
            (path, "focus_automatic_continuous", 2, camera.ERR_INVALID_VALUE),
            ("/dev/video0", "brightness", 5, camera.ERR_UNKNOWN_DEVICE),
            (BY_ID1, "brightness", 5, camera.ERR_UNKNOWN_DEVICE),
            ("/dev/video1", "brightness", 5, camera.ERR_UNKNOWN_DEVICE),
            ("../../etc/passwd", "brightness", 5, camera.ERR_UNKNOWN_DEVICE),
        ]
        for p, cid, value, code in cases:
            with self.subTest(control=cid, value=value, path=p):
                before = len(self.cam.calls)
                with self.assertRaises(CameraValidationError) as cm:
                    await self.ctl.set_control(p, cid, value)
                self.assertEqual(cm.exception.code, code)
                if code == camera.ERR_UNKNOWN_DEVICE:
                    self.assertEqual(len(self.cam.calls), before, "helper ran for unknown device")
        self.assertEqual(self.cam.writes, [])

    async def test_wrong_device_path_never_runs_anything(self):
        with self.assertRaises(CameraValidationError):
            await self.ctl.get_controls("/dev/video1")
        self.assertEqual(self.cam.calls, [])

    async def test_vendor_ioctl_failure_at_exit_zero_is_failure(self):
        path = await self.snapshot_path()
        await self.ctl.set_control(path, "kiyo_pro_hdr", True)
        self.cam.write_result = HelperResult(
            0, "", "WARNING:root:UVCIOC_CTRL_QUERY (0x01) - Fd: 3 - Error: [Errno 32] Broken pipe\n"
        )
        with self.assertRaises(CameraError) as cm:
            await self.ctl.set_control(path, "kiyo_pro_hdr", False)
        self.assertEqual(cm.exception.code, camera.ERR_FAILED)
        self.assertIn("UVCIOC_CTRL_QUERY", cm.exception.message)
        # An uncertain write may have changed the camera: the old value is gone.
        hdr = {c.id: c for c in await self.ctl.get_controls(path)}["kiyo_pro_hdr"]
        self.assertIsNone(hdr.value)
        self.assertEqual(hdr.value_source, "unknown")

    async def test_helper_timeout_on_write_makes_vendor_value_unknown(self):
        path = await self.snapshot_path()
        await self.ctl.set_control(path, "kiyo_pro_fov", "wide")
        inner = self.cam

        async def timing_out(argv, timeout):
            if "-c" in argv:
                raise RunnerTimeout("timed out after 10s")
            return await inner(argv, timeout)

        ctl = CameraController(system=self.system, runner=timing_out, helper_path=self.helper)
        ctl._state = self.ctl._state
        with self.assertRaises(CameraError) as cm:
            await ctl.set_control(path, "kiyo_pro_fov", "narrow")
        self.assertEqual(cm.exception.code, camera.ERR_TIMEOUT)
        fov = {c.id: c for c in await ctl.get_controls(path)}["kiyo_pro_fov"]
        self.assertEqual(fov.value_source, "unknown")

    async def test_cancelled_write_makes_vendor_value_unknown(self):
        path = await self.snapshot_path()
        await self.ctl.set_control(path, "kiyo_pro_fov", "wide")
        started = asyncio.Event()
        inner = self.cam

        async def hang(argv, timeout):
            if "-c" in argv:
                started.set()
                await asyncio.Event().wait()
            return await inner(argv, timeout)

        ctl = CameraController(system=self.system, runner=hang, helper_path=self.helper)
        ctl._state = self.ctl._state
        task = asyncio.create_task(ctl.set_control(path, "kiyo_pro_fov", "narrow"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        fov = {c.id: c for c in await ctl.get_controls(path)}["kiyo_pro_fov"]
        self.assertEqual((fov.value, fov.value_source), (None, "unknown"))

    async def test_list_with_stderr_at_exit_zero_is_failure(self):
        path = await self.snapshot_path()
        noisy = HelperResult(
            0, self.cam.render(), "WARNING:root:V4L2Ctrls: Can't get ctrl b'Gain' value\n"
        )
        self.cam.list_result = noisy
        with self.assertRaises(CameraError) as cm:
            await self.ctl.get_controls(path)
        self.assertEqual(cm.exception.code, camera.ERR_FAILED)

    async def test_readback_with_stderr_at_exit_zero_is_failure(self):
        path = await self.snapshot_path()
        inner = self.cam
        lists = 0

        async def noisy_readback(argv, timeout):
            nonlocal lists
            result = await inner(argv, timeout)
            if "--list" in argv:
                lists += 1
                if lists == 2:  # the readback after the write
                    return HelperResult(0, result.stdout, "WARNING:root:V4L2Ctrls: Can't get ctrl b'Gain' value\n")
            return result

        ctl = CameraController(system=self.system, runner=noisy_readback, helper_path=self.helper)
        with self.assertRaises(CameraError):
            await ctl.set_control(path, "gain", 3)
        self.assertEqual(len(inner.writes), 1)

    async def test_failed_first_write_leaves_value_unknown(self):
        path = await self.snapshot_path()
        self.cam.write_result = HelperResult(0, "", "WARNING:root:UVCIOC_CTRL_QUERY (0x01) failed\n")
        with self.assertRaises(CameraError):
            await self.ctl.set_control(path, "kiyo_pro_fov", "wide")
        fov = {c.id: c for c in await self.ctl.get_controls(path)}["kiyo_pro_fov"]
        self.assertEqual((fov.value, fov.value_source), (None, "unknown"))

    async def test_stdout_noise_on_write_is_failure(self):
        path = await self.snapshot_path()
        self.cam.write_result = HelperResult(0, "something unexpected\n", "")
        with self.assertRaises(CameraError):
            await self.ctl.set_control(path, "gain", 3)

    async def test_vendor_success_is_last_applied(self):
        path = await self.snapshot_path()
        result = await self.ctl.set_control(path, "kiyo_pro_fov", "medium")
        self.assertEqual((result.value, result.value_source), ("medium", "last_applied"))
        fov = {c.id: c for c in await self.ctl.get_controls(path)}["kiyo_pro_fov"]
        self.assertEqual((fov.value, fov.value_source), ("medium", "last_applied"))

    async def test_exit_status_and_errno_messages_are_camera_scoped(self):
        path = await self.snapshot_path()
        cases = [
            ("os.open(/dev/video0) failed: [Errno 16] Device or resource busy", camera.ERR_BUSY),
            ("os.open(/dev/video0) failed: [Errno 13] Permission denied", camera.ERR_PERMISSION),
            ("os.open(/dev/video0) failed: [Errno 19] No such device", camera.ERR_DISCONNECTED),
        ]
        for text, code in cases:
            with self.subTest(code=code):
                self.cam.list_result = HelperResult(2, "", f"ERROR:root:{text}\n")
                with self.assertRaises(CameraError) as cm:
                    await self.ctl.get_controls(path)
                self.assertEqual(cm.exception.code, code)
                self.assertTrue(cm.exception.message)
        self.cam.list_result = None
        self.cam.write_result = HelperResult(2, "", "ERROR:root:[Errno 16] Device or resource busy")
        with self.assertRaises(CameraError) as cm:
            await self.ctl.set_control(path, "gain", 3)
        self.assertEqual(cm.exception.code, camera.ERR_BUSY)

    async def test_helper_timeout_is_reported(self):
        path = await self.snapshot_path()

        async def hang(argv, timeout):
            raise RunnerTimeout(f"timed out after {timeout:g}s")

        ctl = CameraController(system=self.system, runner=hang, helper_path=self.helper)
        with self.assertRaises(CameraError) as cm:
            await ctl.get_controls(path)
        self.assertEqual(cm.exception.code, camera.ERR_TIMEOUT)

    async def test_missing_interpreter_is_camera_scoped(self):
        path = await self.snapshot_path()

        async def boom(argv, timeout):
            raise FileNotFoundError(2, "No such file or directory")

        ctl = CameraController(system=self.system, runner=boom, helper_path=self.helper)
        with self.assertRaises(CameraError):
            await ctl.get_controls(path)


class ConcurrencyAndLifecycleTests(CameraTestCase):
    async def test_concurrent_writes_to_one_device_serialize(self):
        path = await self.snapshot_path()
        self.cam.delay = 0.01
        await asyncio.gather(
            self.ctl.set_control(path, "gain", 10),
            self.ctl.set_control(path, "kiyo_pro_fov", "wide"),
            self.ctl.set_control(path, "gain", 20),
        )
        self.assertEqual(self.cam.max_active, 1)
        # Each helper call finished before the next one started.
        for start, end in zip(self.cam.events[0::2], self.cam.events[1::2]):
            self.assertEqual(start[len("start "):], end[len("end "):])
        self.assertEqual(self.cam.values["gain"], 20)

    async def test_removal_invalidates_controls_and_last_applied(self):
        path = await self.snapshot_path()
        await self.ctl.set_control(path, "kiyo_pro_fov", "wide")
        self.system.nodes = []
        self.assertEqual(await self.ctl.discover(), ())
        calls = len(self.cam.calls)
        with self.assertRaises(CameraValidationError):
            await self.ctl.get_controls(path)
        with self.assertRaises(CameraValidationError):
            await self.ctl.set_control(path, "gain", 1)
        self.assertEqual(len(self.cam.calls), calls)
        # Plugged back in: vendor state from before the unplug is not trusted.
        self.system.nodes = [kiyo_node()]  # identical identity: absence alone invalidates
        fov = {c.id: c for c in await self.ctl.get_controls(path)}["kiyo_pro_fov"]
        self.assertEqual((fov.value, fov.value_source), (None, "unknown"))

    async def test_reenumeration_without_discover_resets_last_applied(self):
        path = await self.snapshot_path()
        await self.ctl.set_control(path, "kiyo_pro_fov", "wide")
        self.system.nodes = [kiyo_node("video7", "/dev/video7", generation="3000")]
        fov = {c.id: c for c in await self.ctl.get_controls(path)}["kiyo_pro_fov"]
        self.assertEqual(fov.value_source, "unknown")

    async def test_discover_during_write_does_not_corrupt_state(self):
        path = await self.snapshot_path()
        gate = asyncio.Event()
        started = asyncio.Event()
        inner = self.cam

        async def slow(argv, timeout):
            if "-c" in argv:
                started.set()
                await gate.wait()
            return await inner(argv, timeout)

        ctl = CameraController(system=self.system, runner=slow, helper_path=self.helper)
        task = asyncio.create_task(ctl.set_control(path, "kiyo_pro_fov", "wide"))
        await started.wait()
        self.system.nodes = []
        self.assertEqual(await ctl.discover(), ())  # drops the device state mid-write
        gate.set()
        with self.assertRaises(CameraError) as cm:
            await task
        self.assertEqual(cm.exception.code, camera.ERR_DISCONNECTED)
        self.assertEqual(ctl._state, {})

    async def test_device_removed_while_writing_blocks_next_write(self):
        path = await self.snapshot_path()
        gate = asyncio.Event()
        started = asyncio.Event()
        inner = self.cam

        async def slow(argv, timeout):
            if "-c" in argv:
                started.set()
                await gate.wait()
            return await inner(argv, timeout)

        ctl = CameraController(system=self.system, runner=slow, helper_path=self.helper)
        first = asyncio.create_task(ctl.set_control(path, "gain", 1))
        await started.wait()
        second = asyncio.create_task(ctl.set_control(path, "gain", 2))
        await asyncio.sleep(0)
        self.system.nodes = []
        gate.set()
        await first
        with self.assertRaises(CameraError):
            await second
        self.assertEqual(len(inner.writes), 1)


if __name__ == "__main__":
    unittest.main()
