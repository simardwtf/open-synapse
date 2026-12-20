"""Fake-device coverage for the input remapping and macro engine.

No real evdev or uinput device is opened: every node and virtual device here is
an in-memory fake whose descriptor is a private pipe.
"""

from __future__ import annotations

import asyncio
import copy
import errno
import os
import unittest
from collections.abc import Callable, Collection, Mapping, Sequence

from evdev import ecodes as e

from open_synapse.input_engine import (
    ACTIONS_DEVICE_NAME,
    FailsafeMonitor,
    InputArgumentError,
    InputEngine,
    InputEngineError,
    MacroRecorder,
    NodeInfo,
    VirtualDeviceSpec,
    build_tables,
    format_trigger,
    key_name,
    parse_trigger,
    text_steps,
)

KBD = "1532:028d"
DOCK = "1532:00a4"
LETTERS = tuple(getattr(e, f"KEY_{c}") for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
DIGITS = tuple(getattr(e, f"KEY_{c}") for c in "1234567890")
FKEYS = tuple(getattr(e, f"KEY_F{n}") for n in range(1, 13))
MODS = (e.KEY_LEFTCTRL, e.KEY_LEFTALT, e.KEY_LEFTSHIFT, e.KEY_ESC)


def _info(path: str, sys_id: str, name: str, product: int, phys: str,
          capabilities: Mapping[int, tuple[int, ...]],
          absinfo: Mapping[int, tuple[int, int, int, int, int, int]] | None = None) -> NodeInfo:
    return NodeInfo(path=path, sys_id=sys_id, name=name, vendor=0x1532, product=product,
                    version=0x111, bustype=0x03, phys=phys, capabilities=dict(capabilities),
                    absinfo=dict(absinfo or {}))


KEYBOARD = _info(
    "/dev/input/event2", "kbd-1", "Razer Razer BlackWidow V4 Pro", 0x028D, "usb-1/input0",
    {e.EV_KEY: LETTERS + DIGITS + FKEYS + MODS, e.EV_MSC: (e.MSC_SCAN,),
     e.EV_LED: (e.LED_NUML, e.LED_CAPSL), e.EV_REP: (e.REP_DELAY, e.REP_PERIOD)},
)
POINTER = _info(
    "/dev/input/event5", "dock-0", "Razer Razer Mouse Dock Pro", 0x00A4, "usb-2/input0",
    {e.EV_KEY: (e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE, e.BTN_SIDE, e.BTN_EXTRA),
     e.EV_REL: (e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_WHEEL_HI_RES), e.EV_MSC: (e.MSC_SCAN,),
     e.EV_ABS: (e.ABS_MISC,)},
    {e.ABS_MISC: (0, 0, 255, 0, 0, 0)},
)
THUMB_GRID = _info(
    "/dev/input/event9", "dock-2", "Razer Razer Mouse Dock Pro", 0x00A4, "usb-2/input2",
    {e.EV_KEY: DIGITS + (e.KEY_MINUS, e.KEY_EQUAL), e.EV_MSC: (e.MSC_SCAN,)},
)
SPEAKER = _info(
    "/dev/input/event7", "spk-0", "Razer Razer Leviathan V2 X", 0x054A, "usb-3/input0",
    {e.EV_KEY: (e.KEY_MUTE, e.KEY_VOLUMEUP, e.KEY_VOLUMEDOWN)},
)


class FakeNode:
    """A physical node; ``held`` mirrors the kernel's key state."""

    def __init__(self, info: NodeInfo) -> None:
        self.info = info
        self.queue: list[tuple[int, int, int, float]] = []
        self.held: set[int] = set()
        self.grabbed = False
        self.grab_calls = 0
        self.open = False
        self.unplugged = False
        self.grab_error: OSError | None = None
        self.written: list[tuple[int, int, int]] = []
        self._read_fd = self._write_fd = -1

    def reopen(self) -> FakeNode:
        if self.unplugged:
            raise OSError(errno.ENODEV, "gone")
        self._read_fd, self._write_fd = os.pipe()
        os.set_blocking(self._read_fd, False)
        self.queue.clear()
        self.open = True
        return self

    def push(self, *events: tuple[int, int, int] | tuple[int, int, int, float]) -> None:
        for event in events:
            ev_type, code, value = event[:3]
            timestamp = event[3] if len(event) > 3 else 0.0  # type: ignore[misc]
            if ev_type == e.EV_KEY:
                if value == 0:
                    self.held.discard(code)
                else:
                    self.held.add(code)
            if self.open:
                self.queue.append((ev_type, code, value, timestamp))
        if self.open:
            os.write(self._write_fd, b"x")

    def unplug(self) -> None:
        self.unplugged = True
        if self.open:
            os.write(self._write_fd, b"x")

    def fileno(self) -> int:
        return self._read_fd

    def read(self) -> Sequence[tuple[int, int, int, float]]:
        try:
            os.read(self._read_fd, 4096)
        except BlockingIOError:
            pass
        if self.unplugged:
            raise OSError(errno.ENODEV, "No such device")
        events, self.queue = self.queue, []
        return events

    def active_keys(self) -> Collection[int]:
        return set(self.held)

    def grab(self) -> None:
        if self.grab_error is not None:
            raise self.grab_error
        self.grabbed = True
        self.grab_calls += 1

    def ungrab(self) -> None:
        self.grabbed = False

    def write(self, ev_type: int, code: int, value: int) -> None:
        self.written.append((ev_type, code, value))

    def close(self) -> None:
        self.grabbed = False
        self.open = False
        os.close(self._read_fd)
        os.close(self._write_fd)


class FakeProvider:
    def __init__(self, *infos: NodeInfo) -> None:
        self.infos = list(infos)
        self.nodes = {info.path: FakeNode(info) for info in infos}

    def scan(self) -> Sequence[NodeInfo]:
        return list(self.infos)

    def open(self, info: NodeInfo) -> FakeNode:
        node = self.nodes[info.path]
        if node.info != info:
            raise OSError(errno.ENODEV, "replaced")
        return node.reopen()

    def replace(self, info: NodeInfo) -> FakeNode:
        self.infos = [item for item in self.infos if item.path != info.path] + [info]
        self.nodes[info.path] = FakeNode(info)
        return self.nodes[info.path]


class FakeVirtual:
    def __init__(self, spec: VirtualDeviceSpec) -> None:
        self.spec = spec
        self.events: list[tuple[int, int, int]] = []
        self.closed = False
        self.outputs: list[tuple[int, int, int]] = []
        self._read_fd, self._write_fd = os.pipe()
        os.set_blocking(self._read_fd, False)

    def write(self, ev_type: int, code: int, value: int) -> None:
        if self.closed:
            raise AssertionError(f"write to closed virtual device {self.spec.name}")
        self.events.append((ev_type, code, value))

    def fileno(self) -> int | None:
        return self._read_fd

    def request(self, *events: tuple[int, int, int]) -> None:
        self.outputs.extend(events)
        os.write(self._write_fd, b"x")

    def read_output(self) -> Sequence[tuple[int, int, int]]:
        try:
            os.read(self._read_fd, 4096)
        except BlockingIOError:
            pass
        outputs, self.outputs = self.outputs, []
        return outputs

    def close(self) -> None:
        self.closed = True
        os.close(self._read_fd)
        os.close(self._write_fd)

    def keys(self) -> list[tuple[int, int]]:
        return [(code, value) for ev_type, code, value in self.events if ev_type == e.EV_KEY]

    def down(self) -> set[int]:
        state: set[int] = set()
        for code, value in self.keys():
            if value == 1:
                state.add(code)
            elif value == 0:
                state.discard(code)
        return state


class FakeSource:
    def __init__(self, bindings: list[dict[str, object]] | None = None,
                 macros: list[dict[str, object]] | None = None) -> None:
        self.state: dict[str, object] = {
            "active_profile_id": "default",
            "profiles": [{"id": "default", "name": "Default"}],
            "layers": [{"id": "base", "name": "Base", "is_base": True},
                       {"id": "hypershift", "name": "Hypershift", "is_base": False}],
            "bindings": bindings or [],
            "macros": macros or [],
        }
        self.callbacks: list[Callable[[], None]] = []

    def active_state(self) -> Mapping[str, object]:
        return copy.deepcopy(self.state)

    def subscribe_profile_changes(self, callback: Callable[[], None]) -> Callable[[], None]:
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)

    def update(self, **changes: object) -> None:
        self.state.update(changes)
        for callback in list(self.callbacks):
            callback()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def binding(trigger: str, action: dict[str, object], layer: str = "base") -> dict[str, object]:
    return {"id": f"{layer}-{trigger}".replace(":", "-").replace("/", "-"), "layer_id": layer,
            "trigger": trigger, "action": action}


def press(code: int, value: int = 1, timestamp: float = 0.0) -> list[tuple[int, int, int, float]]:
    return [(e.EV_MSC, e.MSC_SCAN, 0x70000 + code, timestamp), (e.EV_KEY, code, value, timestamp),
            (e.EV_SYN, e.SYN_REPORT, 0, timestamp)]


CHORD_F1 = binding(f"{KBD}/KEY_F1", {"type": "key", "keys": ["KEY_LEFTCTRL", "KEY_C"]})


class EngineTestCase(unittest.IsolatedAsyncioTestCase):
    infos: tuple[NodeInfo, ...] = (KEYBOARD, POINTER, THUMB_GRID, SPEAKER)

    async def asyncSetUp(self) -> None:
        self.provider = FakeProvider(*self.infos)
        self.virtuals: list[FakeVirtual] = []
        self.launched: list[Sequence[str]] = []
        self.clock = FakeClock()
        self.source = FakeSource()
        self.engine: InputEngine | None = None

    async def asyncTearDown(self) -> None:
        if self.engine is not None:
            await self.engine.stop()
            for node in self.provider.nodes.values():
                self.assertFalse(node.grabbed, f"{node.info.path} still grabbed after stop")
            for virtual in self.virtuals:
                self.assertTrue(virtual.closed, f"{virtual.spec.name} left open")
                self.assertEqual(virtual.down(), set(), f"{virtual.spec.name} has stuck keys")

    def factory(self, spec: VirtualDeviceSpec) -> FakeVirtual:
        virtual = FakeVirtual(spec)
        self.virtuals.append(virtual)
        return virtual

    async def start(self, bindings: list[dict[str, object]] | None = None,
                    macros: list[dict[str, object]] | None = None, **options: object) -> InputEngine:
        self.source.state["bindings"] = bindings or []
        self.source.state["macros"] = macros or []
        self.engine = InputEngine(
            self.source,
            device_factory=self.provider,
            uinput_factory=self.factory,
            path_resolver={KBD: "/org/razer/device/kbd"}.get,
            launcher=self.launched.append,
            clock=self.clock,
            rescan_interval=0,
            **options,  # type: ignore[arg-type]
        )
        await self.engine.start()
        return self.engine

    def node(self, info: NodeInfo) -> FakeNode:
        return self.provider.nodes[info.path]

    def mirror(self, info: NodeInfo) -> FakeVirtual:
        live = [v for v in self.virtuals if v.spec.name == f"open-synapse {info.name}"
                and v.spec.phys.endswith(info.phys) and not v.closed]
        self.assertEqual(len(live), 1, f"expected one live mirror for {info.path}")
        return live[0]

    def actions(self) -> FakeVirtual:
        live = [v for v in self.virtuals if v.spec.name == ACTIONS_DEVICE_NAME and not v.closed]
        self.assertEqual(len(live), 1)
        return live[0]

    async def settle(self, seconds: float = 0.005) -> None:
        for _ in range(3):
            await asyncio.sleep(seconds)


class DiscoveryAndGrabTests(EngineTestCase):
    async def test_nothing_bound_grabs_and_opens_nothing(self) -> None:
        engine = await self.start()
        for node in self.provider.nodes.values():
            self.assertFalse(node.open)
            self.assertEqual(node.grab_calls, 0)
        self.assertEqual(self.virtuals, [])
        status = engine.status()
        self.assertEqual(status["grabbed"], [])
        self.assertEqual(status["failsafe"], {"chord": ["KEY_LEFTCTRL", "KEY_LEFTALT",
                                                        "KEY_LEFTSHIFT", "KEY_ESC"],
                                              "hold_seconds": 3})

    async def test_list_devices_groups_nodes_and_skips_non_input_devices(self) -> None:
        engine = await self.start([CHORD_F1])
        devices = engine.list_devices()
        self.assertEqual([d["usb_id"] for d in devices], [DOCK, KBD])
        dock, keyboard = devices
        self.assertEqual((dock["kind"], dock["name"], dock["device_path"], dock["grabbed"]),
                         ("dock", "Razer Mouse Dock Pro", "", False))
        self.assertIn("BTN_SIDE", dock["triggers"])
        self.assertIn("KEY_1", dock["triggers"])
        self.assertEqual((keyboard["kind"], keyboard["device_path"], keyboard["grabbed"]),
                         ("keyboard", "/org/razer/device/kbd", True))

    async def test_only_nodes_carrying_bound_triggers_are_grabbed(self) -> None:
        await self.start([binding(f"{DOCK}/KEY_1", {"type": "disable"})])
        self.assertTrue(self.node(THUMB_GRID).grabbed)
        self.assertFalse(self.node(POINTER).grabbed)
        self.assertFalse(self.node(KEYBOARD).grabbed)
        # The keyboard is read passively so the failsafe chord stays detectable.
        self.assertTrue(self.node(KEYBOARD).open)
        self.assertFalse(self.node(SPEAKER).open)

    async def test_mirror_copies_capabilities_without_autorepeat(self) -> None:
        await self.start([binding(f"{DOCK}/BTN_SIDE", {"type": "disable"})])
        spec = self.mirror(POINTER).spec
        self.assertEqual(spec.name, "open-synapse Razer Razer Mouse Dock Pro")
        self.assertEqual((spec.vendor, spec.product, spec.version), (0x1532, 0x00A4, 0x111))
        self.assertEqual(spec.capabilities[e.EV_REL], POINTER.capabilities[e.EV_REL])
        self.assertEqual(spec.absinfo, {e.ABS_MISC: (0, 0, 255, 0, 0, 0)})
        self.assertNotIn(e.EV_SYN, spec.capabilities)
        await self.engine.stop()  # type: ignore[union-attr]
        self.engine = None
        await self.start([CHORD_F1])
        spec = self.mirror(KEYBOARD).spec
        self.assertNotIn(e.EV_REP, spec.capabilities)
        self.assertEqual(spec.capabilities[e.EV_LED], (e.LED_NUML, e.LED_CAPSL))

    async def test_grab_waits_until_held_keys_are_released(self) -> None:
        keyboard = self.node(KEYBOARD)
        keyboard.push((e.EV_KEY, e.KEY_A, 1))
        await self.start([CHORD_F1])
        self.assertTrue(keyboard.open)
        self.assertFalse(keyboard.grabbed)
        keyboard.push(*press(e.KEY_A, 2))
        await self.settle()
        self.assertFalse(keyboard.grabbed)
        keyboard.push(*press(e.KEY_A, 0))
        await self.settle()
        self.assertTrue(keyboard.grabbed)
        self.assertEqual(self.mirror(KEYBOARD).keys(), [])

    async def test_grab_failure_does_not_leave_a_mirror(self) -> None:
        self.node(KEYBOARD).grab_error = OSError(errno.EBUSY, "busy")
        engine = await self.start([CHORD_F1])
        self.assertFalse(self.node(KEYBOARD).grabbed)
        self.assertEqual([v for v in self.virtuals if not v.closed and "BlackWidow" in v.spec.name], [])
        self.assertEqual(engine.status()["grabbed"], [])

    async def test_uinput_failure_reports_error_and_grabs_nothing(self) -> None:
        def broken(spec: VirtualDeviceSpec) -> FakeVirtual:
            raise OSError(errno.EACCES, "/dev/uinput denied")

        self.factory = broken  # type: ignore[method-assign]
        engine = await self.start([CHORD_F1])
        self.assertFalse(self.node(KEYBOARD).grabbed)
        self.assertIn("/dev/uinput denied", str(engine.status()["error"]))

    async def test_hot_unplug_and_replug(self) -> None:
        await self.start([CHORD_F1])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F1))
        await self.settle()
        actions = self.actions()
        self.assertEqual(actions.down(), {e.KEY_LEFTCTRL, e.KEY_C})
        mirror = self.mirror(KEYBOARD)
        keyboard.unplug()
        await self.settle()
        self.assertTrue(mirror.closed)
        self.assertEqual(actions.down(), set())
        self.assertTrue(actions.closed)  # nothing is bound on a present device any more
        self.provider.infos.remove(KEYBOARD)
        self.engine.rescan()  # type: ignore[union-attr]
        replugged = self.provider.replace(
            NodeInfo(**{**{f: getattr(KEYBOARD, f) for f in KEYBOARD.__dataclass_fields__},
                        "sys_id": "kbd-2"}))
        self.engine.rescan()  # type: ignore[union-attr]
        self.assertTrue(replugged.grabbed)
        self.assertEqual(self.engine.status()["grabbed"], [KBD])  # type: ignore[union-attr]


class RemapTests(EngineTestCase):
    async def test_unmapped_events_pass_through_unchanged(self) -> None:
        await self.start([CHORD_F1, binding(f"{DOCK}/BTN_SIDE", {"type": "disable"})])
        keyboard, pointer = self.node(KEYBOARD), self.node(POINTER)
        keyboard.push(*press(e.KEY_A), *press(e.KEY_A, 2), *press(e.KEY_A, 0))
        pointer.push((e.EV_REL, e.REL_X, 5), (e.EV_REL, e.REL_WHEEL, 1),
                     (e.EV_REL, e.REL_WHEEL_HI_RES, 120), (e.EV_ABS, e.ABS_MISC, 7),
                     (e.EV_SYN, e.SYN_REPORT, 0), *press(e.BTN_LEFT), *press(e.BTN_LEFT, 0))
        await self.settle()
        self.assertEqual(self.mirror(KEYBOARD).events,
                         [event[:3] for event in press(e.KEY_A) + press(e.KEY_A, 2) + press(e.KEY_A, 0)])
        self.assertEqual(self.mirror(POINTER).events[:5],
                         [(e.EV_REL, e.REL_X, 5), (e.EV_REL, e.REL_WHEEL, 1),
                          (e.EV_REL, e.REL_WHEEL_HI_RES, 120), (e.EV_ABS, e.ABS_MISC, 7),
                          (e.EV_SYN, e.SYN_REPORT, 0)])
        self.assertEqual(self.mirror(POINTER).keys(), [(e.BTN_LEFT, 1), (e.BTN_LEFT, 0)])

    async def test_chord_presses_in_order_and_releases_reversed(self) -> None:
        await self.start([CHORD_F1])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F1))
        await self.settle()
        self.assertEqual(self.actions().events, [
            (e.EV_KEY, e.KEY_LEFTCTRL, 1), (e.EV_SYN, e.SYN_REPORT, 0),
            (e.EV_KEY, e.KEY_C, 1), (e.EV_SYN, e.SYN_REPORT, 0)])
        keyboard.push(*press(e.KEY_F1, 2), *press(e.KEY_F1, 0))
        await self.settle()
        self.assertEqual(self.actions().keys()[2:],
                         [(e.KEY_C, 2), (e.KEY_C, 0), (e.KEY_LEFTCTRL, 0)])
        # The trigger never reaches the system; its frame's SYN_REPORTs still do.
        mirror = self.mirror(KEYBOARD)
        self.assertEqual(mirror.keys(), [])
        self.assertEqual(sum(1 for ev in mirror.events if ev == (e.EV_SYN, e.SYN_REPORT, 0)), 3)

    async def test_disable_swallows_the_key(self) -> None:
        await self.start([binding(f"{KBD}/KEY_F2", {"type": "disable"})])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F2), *press(e.KEY_F2, 2), *press(e.KEY_F2, 0))
        await self.settle()
        self.assertEqual(self.mirror(KEYBOARD).keys(), [])
        self.assertEqual(self.actions().keys(), [])

    async def test_mouse_button_action_on_docked_mouse(self) -> None:
        await self.start([binding(f"{DOCK}/BTN_SIDE", {"type": "mouse_button", "button": "middle"})])
        pointer = self.node(POINTER)
        pointer.push(*press(e.BTN_SIDE))
        await self.settle()
        self.assertEqual(self.actions().down(), {e.BTN_MIDDLE})
        pointer.push(*press(e.BTN_SIDE, 0))
        await self.settle()
        self.assertEqual(self.actions().keys(), [(e.BTN_MIDDLE, 1), (e.BTN_MIDDLE, 0)])
        self.assertEqual(self.mirror(POINTER).keys(), [])

    async def test_text_action_types_us_layout_and_skips_untypable(self) -> None:
        await self.start([binding(f"{KBD}/KEY_F5", {"type": "text", "text": "Hi!é"})])
        with self.assertLogs("open_synapse.input_engine", "WARNING") as logs:
            self.node(KEYBOARD).push(*press(e.KEY_F5), *press(e.KEY_F5, 0))
            await self.settle(0.02)
        self.assertEqual([c for c, v in self.actions().keys() if v == 1],
                         [e.KEY_LEFTSHIFT, e.KEY_H, e.KEY_I, e.KEY_LEFTSHIFT, e.KEY_1])
        self.assertEqual(self.actions().down(), set())
        self.assertIn("é", "\n".join(logs.output))

    async def test_launch_passes_argv_without_shell(self) -> None:
        await self.start([binding(f"{KBD}/KEY_F6", {"type": "launch", "argv": ["firefox", "--new-window"]})])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F6), *press(e.KEY_F6, 2), *press(e.KEY_F6, 0))
        await self.settle()
        self.assertEqual(self.launched, [("firefox", "--new-window")])

    async def test_led_requests_reach_the_grabbed_keyboard(self) -> None:
        await self.start([CHORD_F1])
        self.mirror(KEYBOARD).request((e.EV_LED, e.LED_CAPSL, 1))
        await self.settle()
        self.assertEqual(self.node(KEYBOARD).written,
                         [(e.EV_LED, e.LED_CAPSL, 1), (e.EV_SYN, e.SYN_REPORT, 0)])

    async def test_led_state_echoed_by_the_keyboard_is_not_fed_back_to_the_mirror(self) -> None:
        await self.start([CHORD_F1])
        keyboard, mirror = self.node(KEYBOARD), self.mirror(KEYBOARD)
        mirror.request((e.EV_LED, e.LED_NUML, 1))
        await self.settle()
        self.assertEqual(keyboard.written, [(e.EV_LED, e.LED_NUML, 1), (e.EV_SYN, e.SYN_REPORT, 0)])
        keyboard.push((e.EV_LED, e.LED_NUML, 1, 0.0), (e.EV_MSC, e.MSC_SCAN, 0x70053, 0.0), (e.EV_SYN, e.SYN_REPORT, 0, 0.0))
        await self.settle()
        # LED state is output-only; forwarding the keyboard's echo to the mirror would cause it to be
        # sent back as an output request, creating a ping-pong loop.
        self.assertNotIn(e.EV_LED, [ev_type for ev_type, _code, _value in mirror.events])
        self.assertIn((e.EV_MSC, e.MSC_SCAN, 0x70053), mirror.events)


class MacroTests(EngineTestCase):
    MACRO_AB = {"id": "ab", "name": "AB", "events": [
        {"type": "key_down", "key": "KEY_A"}, {"type": "delay", "milliseconds": 5},
        {"type": "key_up", "key": "KEY_A"}, {"type": "mouse_down", "button": "left"},
        {"type": "mouse_up", "button": "left"}, {"type": "delay", "milliseconds": 5}]}
    STUCK = {"id": "stuck", "name": "Stuck", "events": [
        {"type": "key_down", "key": "KEY_LEFTSHIFT"}, {"type": "delay", "milliseconds": 10000}]}

    def macro(self, mode: str, key: str = "KEY_F7", macro_id: str = "ab") -> dict[str, object]:
        return binding(f"{KBD}/{key}", {"type": "macro", "macro_id": macro_id, "mode": mode})

    def presses(self, code: int) -> int:
        return sum(1 for c, v in self.actions().keys() if c == code and v == 1)

    async def test_once_plays_the_whole_macro_after_release(self) -> None:
        await self.start([self.macro("once")], [self.MACRO_AB])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F7), *press(e.KEY_F7, 0))
        await self.settle(0.02)
        self.assertEqual(self.actions().keys(),
                         [(e.KEY_A, 1), (e.KEY_A, 0), (e.BTN_LEFT, 1), (e.BTN_LEFT, 0)])

    async def test_repeat_while_held_stops_on_release(self) -> None:
        await self.start([self.macro("repeat_while_held")], [self.MACRO_AB])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F7))
        await asyncio.sleep(0.06)
        keyboard.push(*press(e.KEY_F7, 0))
        await self.settle()
        count = self.presses(e.KEY_A)
        self.assertGreaterEqual(count, 2)
        await asyncio.sleep(0.03)
        self.assertEqual(self.presses(e.KEY_A), count)
        self.assertEqual(self.actions().down(), set())

    async def test_toggle_repeat_and_stop_macros(self) -> None:
        engine = await self.start([self.macro("toggle_repeat")], [self.MACRO_AB])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F7), *press(e.KEY_F7, 0))
        await asyncio.sleep(0.05)
        keyboard.push(*press(e.KEY_F7), *press(e.KEY_F7, 0))
        await self.settle()
        count = self.presses(e.KEY_A)
        self.assertGreaterEqual(count, 2)
        await asyncio.sleep(0.03)
        self.assertEqual(self.presses(e.KEY_A), count)
        keyboard.push(*press(e.KEY_F7), *press(e.KEY_F7, 0))
        await asyncio.sleep(0.03)
        engine.stop_macros()
        stopped = self.presses(e.KEY_A)
        await asyncio.sleep(0.03)
        self.assertEqual(self.presses(e.KEY_A), stopped)
        self.assertEqual(self.actions().down(), set())

    async def test_stop_macros_releases_keys_a_macro_still_holds(self) -> None:
        engine = await self.start([self.macro("once", macro_id="stuck")], [self.STUCK])
        self.node(KEYBOARD).push(*press(e.KEY_F7), *press(e.KEY_F7, 0))
        await self.settle()
        self.assertEqual(self.actions().down(), {e.KEY_LEFTSHIFT})
        engine.stop_macros()
        self.assertEqual(self.actions().down(), set())

    async def test_play_macro_by_id(self) -> None:
        engine = await self.start(macros=[self.MACRO_AB])
        with self.assertRaises(InputArgumentError):
            await engine.play_macro("missing")
        await engine.play_macro("ab")
        await self.settle(0.02)
        self.assertEqual(self.presses(e.KEY_A), 1)
        self.assertFalse(any(node.grabbed for node in self.provider.nodes.values()))


class LayerTests(EngineTestCase):
    BINDINGS = [
        binding(f"{KBD}/KEY_F3", {"type": "layer", "layer_id": "hypershift", "mode": "hold"}),
        binding(f"{KBD}/KEY_F4", {"type": "layer", "layer_id": "hypershift", "mode": "toggle"}),
        binding(f"{KBD}/KEY_A", {"type": "key", "keys": ["KEY_B"]}, layer="hypershift"),
        binding(f"{KBD}/KEY_S", {"type": "disable"}),
    ]

    async def tap(self, code: int) -> None:
        self.node(KEYBOARD).push(*press(code), *press(code, 0))
        await self.settle()

    async def test_hold_layer_applies_only_while_held(self) -> None:
        await self.start(self.BINDINGS)
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F3))
        await self.settle()
        await self.tap(e.KEY_A)
        await self.tap(e.KEY_S)  # base binding still applies inside the layer
        keyboard.push(*press(e.KEY_F3, 0))
        await self.settle()
        await self.tap(e.KEY_A)
        self.assertEqual(self.actions().keys(), [(e.KEY_B, 1), (e.KEY_B, 0)])
        self.assertEqual(self.mirror(KEYBOARD).keys(), [(e.KEY_A, 1), (e.KEY_A, 0)])

    async def test_toggle_layer(self) -> None:
        engine = await self.start(self.BINDINGS)
        await self.tap(e.KEY_F4)
        self.assertEqual(engine.active_layer, "hypershift")
        await self.tap(e.KEY_A)
        await self.tap(e.KEY_F4)
        self.assertEqual(engine.active_layer, "base")
        await self.tap(e.KEY_A)
        self.assertEqual(self.actions().keys(), [(e.KEY_B, 1), (e.KEY_B, 0)])
        self.assertEqual(self.mirror(KEYBOARD).keys(), [(e.KEY_A, 1), (e.KEY_A, 0)])

    async def test_release_after_layer_change_undoes_the_original_action(self) -> None:
        await self.start(self.BINDINGS)
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F3), *press(e.KEY_A), *press(e.KEY_F3, 0))
        await self.settle()
        self.assertEqual(self.actions().down(), {e.KEY_B})
        keyboard.push(*press(e.KEY_A, 0))
        await self.settle()
        self.assertEqual(self.actions().down(), set())
        self.assertEqual(self.mirror(KEYBOARD).keys(), [])

    async def test_identical_profile_notification_keeps_toggled_layer(self) -> None:
        engine = await self.start(self.BINDINGS)
        await self.tap(e.KEY_F4)
        self.source.update()
        self.assertEqual(engine.active_layer, "hypershift")


class ProfileChangeTests(EngineTestCase):
    async def test_profile_change_mid_hold_releases_synthetic_keys(self) -> None:
        disable_f2 = binding(f"{KBD}/KEY_F2", {"type": "disable"})
        engine = await self.start([CHORD_F1, disable_f2, *LayerTests.BINDINGS[:1]])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_F3), *press(e.KEY_F1))
        await self.settle()
        self.assertEqual(self.actions().down(), {e.KEY_LEFTCTRL, e.KEY_C})
        self.source.update(bindings=[disable_f2])
        self.assertEqual(self.actions().down(), set())
        self.assertEqual(engine.active_layer, "base")
        keyboard.push(*press(e.KEY_F1, 2), *press(e.KEY_F1, 0), *press(e.KEY_F3, 0))
        await self.settle()
        self.assertEqual(self.mirror(KEYBOARD).keys(), [])
        self.assertEqual(self.actions().keys()[-2:], [(e.KEY_C, 0), (e.KEY_LEFTCTRL, 0)])

    async def test_unbinding_everything_releases_passthrough_keys_and_ungrabs(self) -> None:
        await self.start([CHORD_F1])
        keyboard = self.node(KEYBOARD)
        keyboard.push(*press(e.KEY_A))
        await self.settle()
        mirror = self.mirror(KEYBOARD)
        self.assertEqual(mirror.down(), {e.KEY_A})
        self.source.update(bindings=[])
        self.assertEqual(mirror.down(), set())
        self.assertTrue(mirror.closed)
        self.assertFalse(keyboard.grabbed)
        self.assertFalse(keyboard.open)
        self.assertTrue(all(v.closed for v in self.virtuals))

    async def test_disable_and_enable(self) -> None:
        engine = await self.start([CHORD_F1])
        engine.set_enabled(False)
        self.assertFalse(self.node(KEYBOARD).grabbed)
        self.assertEqual(engine.status()["enabled"], False)
        engine.set_enabled(True)
        self.assertTrue(self.node(KEYBOARD).grabbed)

    async def test_invalid_bindings_are_skipped(self) -> None:
        tables = build_tables({
            "layers": [{"id": "base", "name": "Base", "is_base": True}],
            "macros": [],
            "bindings": [
                binding(f"{KBD}/KEY_F1", {"type": "key", "keys": ["KEY_NOPE"]}),
                binding("bogus", {"type": "disable"}),
                binding(f"{KBD}/KEY_F2", {"type": "macro", "macro_id": "missing", "mode": "once"}),
                binding(f"{KBD}/KEY_F3", {"type": "disable"}, layer="unknown"),
                binding(f"{KBD}/KEY_F4", {"type": "disable"}),
            ],
        })
        self.assertEqual(dict(tables.triggers), {KBD: frozenset({e.KEY_F4})})


class CaptureAndRecordingTests(EngineTestCase):
    async def test_capture_returns_trigger_without_leaking_the_key(self) -> None:
        engine = await self.start()
        task = asyncio.create_task(engine.capture_next_trigger(2000))
        await self.settle()
        pointer = self.node(POINTER)
        self.assertTrue(pointer.grabbed and self.node(KEYBOARD).grabbed)
        self.assertFalse(self.node(SPEAKER).open)
        pointer.push((e.EV_REL, e.REL_X, 3), (e.EV_SYN, e.SYN_REPORT, 0), *press(e.BTN_SIDE))
        self.assertEqual(await task, f"{DOCK}/BTN_SIDE")
        mirror_events = [v for v in self.virtuals if "Dock" in v.spec.name and v.spec.phys.endswith("input0")]
        self.assertEqual(mirror_events[0].events[0], (e.EV_REL, e.REL_X, 3))
        self.assertEqual(mirror_events[0].keys(), [])
        self.assertFalse(any(node.grabbed for node in self.provider.nodes.values()))
        with self.assertRaises(InputArgumentError):
            await engine.capture_next_trigger(0)

    async def test_capture_times_out_and_restores_binding_grabs(self) -> None:
        engine = await self.start([CHORD_F1])
        self.assertEqual(await engine.capture_next_trigger(20), "")
        self.assertTrue(self.node(KEYBOARD).grabbed)
        self.assertFalse(self.node(POINTER).grabbed)

    async def test_recording_records_keys_and_buttons_with_delays(self) -> None:
        engine = await self.start([CHORD_F1])
        progress: list[list[dict[str, object]]] = []
        engine.add_recording_listener(progress.append)
        engine.start_recording()
        with self.assertRaises(InputEngineError):
            engine.start_recording()
        self.assertTrue(engine.status()["recording"])
        keyboard, pointer = self.node(KEYBOARD), self.node(POINTER)
        keyboard.push(*press(e.KEY_F1, 1, 10.0), *press(e.KEY_F1, 0, 10.05))
        await self.settle()
        pointer.push((e.EV_REL, e.REL_X, 4, 10.1), *press(e.BTN_LEFT, 1, 10.25),
                     *press(e.BTN_LEFT, 0, 10.3))
        await self.settle()
        self.clock.now += 1
        await asyncio.sleep(0.15)
        events = engine.stop_recording()
        self.assertEqual(events, [
            {"type": "key_down", "key": "KEY_F1"}, {"type": "delay", "milliseconds": 50},
            {"type": "key_up", "key": "KEY_F1"}, {"type": "delay", "milliseconds": 200},
            {"type": "mouse_down", "button": "left"}, {"type": "delay", "milliseconds": 50},
            {"type": "mouse_up", "button": "left"}])
        # Bindings are bypassed while recording; keys still reach the system.
        self.assertEqual(self.actions().keys() if any(
            v.spec.name == ACTIONS_DEVICE_NAME and not v.closed for v in self.virtuals) else [], [])
        self.assertEqual(self.mirror(KEYBOARD).keys(), [(e.KEY_F1, 1), (e.KEY_F1, 0)])
        self.assertGreaterEqual(len(progress), 2)
        self.assertLessEqual(len(progress), 3)
        self.assertEqual(progress[-1], events)
        self.assertFalse(engine.status()["recording"])
        self.assertFalse(self.node(POINTER).grabbed)
        self.assertTrue(self.node(KEYBOARD).grabbed)

    async def test_recording_auto_stops_and_cancel(self) -> None:
        engine = await self.start(recording_limit_seconds=0.03)
        engine.start_recording()
        self.node(KEYBOARD).push(*press(e.KEY_Q, 1, 5.0), *press(e.KEY_Q, 0, 5.01))
        await asyncio.sleep(0.08)
        self.assertFalse(engine.status()["recording"])
        self.assertFalse(any(node.grabbed for node in self.provider.nodes.values()))
        self.assertEqual(engine.stop_recording(), [
            {"type": "key_down", "key": "KEY_Q"}, {"type": "delay", "milliseconds": 10},
            {"type": "key_up", "key": "KEY_Q"}])
        engine.start_recording()
        engine.cancel_recording()
        with self.assertRaises(InputEngineError):
            engine.stop_recording()

    def test_recorder_trims_leading_delay_and_orphan_releases(self) -> None:
        recorder = MacroRecorder()
        recorder.record(e.KEY_A, 0, 1.0)
        recorder.record(e.KEY_A, 1, 3.0)
        recorder.record(e.KEY_A, 2, 3.2)
        recorder.record(e.KEY_A, 0, 3.5)
        self.assertEqual(recorder.stop(), [
            {"type": "key_down", "key": "KEY_A"}, {"type": "delay", "milliseconds": 500},
            {"type": "key_up", "key": "KEY_A"}])


class FailsafeTests(EngineTestCase):
    def test_monitor_needs_full_chord_for_hold_time(self) -> None:
        clock = FakeClock()
        monitor = FailsafeMonitor(MODS, 3.0, clock)
        for code in MODS[:-1]:
            self.assertFalse(monitor.key_event("kbd", code, 1))
        clock.now += 10
        self.assertFalse(monitor.poll())
        self.assertFalse(monitor.key_event("kbd", e.KEY_ESC, 1))
        clock.now += 2.9
        self.assertFalse(monitor.key_event("kbd", e.KEY_ESC, 2))
        monitor.key_event("kbd", e.KEY_LEFTALT, 0)
        clock.now += 5
        self.assertFalse(monitor.poll())
        monitor.key_event("kbd", e.KEY_LEFTALT, 1)
        clock.now += 3
        self.assertTrue(monitor.poll())
        monitor.forget("kbd")
        self.assertFalse(monitor.poll())

    async def test_failsafe_releases_everything_and_disables(self) -> None:
        engine = await self.start(
            [CHORD_F1, binding(f"{DOCK}/BTN_SIDE", {"type": "mouse_button", "button": "left"})],
            [MacroTests.STUCK])
        keyboard, pointer = self.node(KEYBOARD), self.node(POINTER)
        pointer.push(*press(e.BTN_SIDE))
        keyboard.push(*press(e.KEY_F1))
        await self.settle()
        actions = self.actions()
        self.assertEqual(actions.down(), {e.KEY_LEFTCTRL, e.KEY_C, e.BTN_LEFT})
        for code in MODS:
            keyboard.push(*press(code))
        await self.settle()
        self.clock.now += 2.5
        keyboard.push(*press(e.KEY_ESC, 2))
        await self.settle()
        self.assertTrue(keyboard.grabbed)
        self.clock.now += 0.5
        keyboard.push(*press(e.KEY_ESC, 2))
        await self.settle()
        self.assertFalse(keyboard.grabbed or pointer.grabbed)
        self.assertFalse(keyboard.open or pointer.open)
        self.assertEqual(actions.down(), set())
        self.assertTrue(all(v.closed for v in self.virtuals))
        self.assertTrue(all(v.down() == set() for v in self.virtuals))
        status = engine.status()
        self.assertEqual((status["enabled"], status["grabbed"]), (False, []))
        self.assertIn("Failsafe", str(status["error"]))
        engine.rescan()
        self.assertFalse(keyboard.grabbed)
        engine.set_enabled(True)
        self.assertIsNone(engine.status()["error"])

    async def test_failsafe_detected_on_passively_read_keyboard(self) -> None:
        engine = await self.start([binding(f"{DOCK}/BTN_SIDE", {"type": "disable"})])
        keyboard = self.node(KEYBOARD)
        self.assertTrue(keyboard.open and not keyboard.grabbed)
        for code in MODS:
            keyboard.push((e.EV_KEY, code, 1))
        await self.settle()
        self.clock.now += 3
        keyboard.push((e.EV_KEY, e.KEY_ESC, 2))
        await self.settle()
        self.assertFalse(self.node(POINTER).grabbed)
        self.assertFalse(engine.enabled)


class TriggerNameTests(unittest.TestCase):
    def test_parse_and_format(self) -> None:
        self.assertEqual(parse_trigger("1532:00a4/BTN_SIDE"), (DOCK, e.BTN_SIDE))
        self.assertEqual(format_trigger(DOCK, e.BTN_LEFT), "1532:00a4/BTN_LEFT")
        self.assertEqual(key_name(e.KEY_MUTE), "KEY_MUTE")
        for bad in ("1532:00A4/BTN_SIDE", "1532-00a4/BTN_SIDE", "1532:00a4/REL_X", "1532:00a4"):
            with self.subTest(bad), self.assertRaises(InputArgumentError):
                parse_trigger(bad)

    def test_text_steps_report_untypable(self) -> None:
        steps, skipped = text_steps("a\u00e9\u00e9")
        self.assertEqual(skipped, "\u00e9")
        self.assertEqual([s.code for s in steps if s.down], [e.KEY_A])


if __name__ == "__main__":
    unittest.main()
