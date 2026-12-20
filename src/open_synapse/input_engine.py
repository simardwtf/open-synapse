"""Unprivileged key remapping and macro engine for Razer input devices.

The engine runs inside the asyncio daemon. It reads Razer evdev nodes, grabs
only the nodes whose keys/buttons are bound by the active profile, re-emits
every non-remapped event unchanged through one ``uinput`` mirror per grabbed
node, and plays remapped actions through one shared ``open-synapse`` virtual
device. Nothing is grabbed while the active profile binds nothing on a device
and no capture or recording session is running.

Safety rules implemented here:

* A node is grabbed only after its mirror exists and while none of its keys are
  physically held, so the system never sees a press without its release.
* Every table rebuild, layer reset, ungrab, unplug, disable and failsafe
  releases all synthetic key holds before anything else changes.
* Holding Left-Ctrl + Left-Alt + Left-Shift + Esc for three seconds releases
  every grab, disables the engine and reports an error.
* Our own virtual devices (name prefix ``open-synapse``) are never read.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import subprocess
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from evdev import ecodes

LOG = logging.getLogger(__name__)

RAZER_VENDOR_ID = 0x1532
VIRTUAL_DEVICE_PREFIX = "open-synapse"
ACTIONS_DEVICE_NAME = "open-synapse virtual input"
FAILSAFE_CHORD: tuple[str, ...] = ("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_LEFTSHIFT", "KEY_ESC")
FAILSAFE_HOLD_SECONDS = 3
FAILSAFE_ERROR = (
    "Failsafe chord held for 3 seconds: every input grab was released and the "
    "input engine is disabled until it is re-enabled"
)
RECORDING_LIMIT_SECONDS = 120.0
MAX_MACRO_DELAY_MS = 600_000
MAX_CAPTURE_TIMEOUT_MS = 600_000

EV_SYN = ecodes.EV_SYN
EV_KEY = ecodes.EV_KEY
EV_REL = ecodes.EV_REL
EV_ABS = ecodes.EV_ABS
EV_MSC = ecodes.EV_MSC
EV_LED = ecodes.EV_LED
EV_REP = ecodes.EV_REP
EV_FF = ecodes.EV_FF
SYN_REPORT = ecodes.SYN_REPORT
SYN_DROPPED = ecodes.SYN_DROPPED

MOUSE_BUTTONS: Mapping[str, int] = {
    "left": ecodes.BTN_LEFT,
    "right": ecodes.BTN_RIGHT,
    "middle": ecodes.BTN_MIDDLE,
    "back": ecodes.BTN_SIDE,
    "forward": ecodes.BTN_EXTRA,
}
_RECORDED_BUTTONS: Mapping[int, str] = {
    ecodes.BTN_LEFT: "left",
    ecodes.BTN_RIGHT: "right",
    ecodes.BTN_MIDDLE: "middle",
    ecodes.BTN_SIDE: "back",
    ecodes.BTN_BACK: "back",
    ecodes.BTN_EXTRA: "forward",
    ecodes.BTN_FORWARD: "forward",
}
_MACRO_MODES = frozenset({"once", "repeat_while_held", "toggle_repeat"})
_LAYER_MODES = frozenset({"hold", "toggle"})

# Kernel headers give several names to some codes; triggers use one stable name.
_PREFERRED_NAMES: Mapping[int, str] = {
    113: "KEY_MUTE",
    122: "KEY_HANGEUL",
    152: "KEY_SCREENLOCK",
    153: "KEY_ROTATE_DISPLAY",
    204: "KEY_ALL_APPLICATIONS",
    244: "KEY_BRIGHTNESS_AUTO",
    246: "KEY_WWAN",
    372: "KEY_FULL_SCREEN",
    375: "KEY_ASPECT_RATIO",
    431: "KEY_DISPLAYTOGGLE",
    256: "BTN_0",
    272: "BTN_LEFT",
    288: "BTN_TRIGGER",
    304: "BTN_SOUTH",
    305: "BTN_EAST",
    307: "BTN_NORTH",
    308: "BTN_WEST",
    320: "BTN_TOOL_PEN",
    336: "BTN_GEAR_DOWN",
    704: "BTN_TRIGGER_HAPPY1",
}

# Mouse buttons the shared action device can emit next to every KEY_* code.
_ACTION_BUTTONS = tuple(range(ecodes.BTN_LEFT, ecodes.BTN_TASK + 1))
_ACTION_KEYS: tuple[int, ...] = tuple(
    sorted({code for code in ecodes.KEY if 0 < code <= ecodes.KEY_MAX} | set(_ACTION_BUTTONS))
)
_ACTION_KEY_SET = frozenset(_ACTION_KEYS)

_US_UNSHIFTED: dict[str, str] = {
    " ": "KEY_SPACE",
    "\n": "KEY_ENTER",
    "\t": "KEY_TAB",
    "-": "KEY_MINUS",
    "=": "KEY_EQUAL",
    "[": "KEY_LEFTBRACE",
    "]": "KEY_RIGHTBRACE",
    "\\": "KEY_BACKSLASH",
    ";": "KEY_SEMICOLON",
    "'": "KEY_APOSTROPHE",
    "`": "KEY_GRAVE",
    ",": "KEY_COMMA",
    ".": "KEY_DOT",
    "/": "KEY_SLASH",
}
_US_SHIFTED: dict[str, str] = {
    "!": "KEY_1",
    "@": "KEY_2",
    "#": "KEY_3",
    "$": "KEY_4",
    "%": "KEY_5",
    "^": "KEY_6",
    "&": "KEY_7",
    "*": "KEY_8",
    "(": "KEY_9",
    ")": "KEY_0",
    "_": "KEY_MINUS",
    "+": "KEY_EQUAL",
    "{": "KEY_LEFTBRACE",
    "}": "KEY_RIGHTBRACE",
    "|": "KEY_BACKSLASH",
    ":": "KEY_SEMICOLON",
    '"': "KEY_APOSTROPHE",
    "~": "KEY_GRAVE",
    "<": "KEY_COMMA",
    ">": "KEY_DOT",
    "?": "KEY_SLASH",
}
for _letter in "abcdefghijklmnopqrstuvwxyz":
    _US_UNSHIFTED[_letter] = f"KEY_{_letter.upper()}"
    _US_SHIFTED[_letter.upper()] = f"KEY_{_letter.upper()}"
for _digit in "0123456789":
    _US_UNSHIFTED[_digit] = f"KEY_{_digit}"
del _letter, _digit
_TEXT_KEY_DELAY = 0.004

RawEvent = tuple[int, int, int, float]
"""``(type, code, value, timestamp_seconds)`` read from a physical node."""

OutputEvent = tuple[int, int, int]
"""``(type, code, value)`` read back from a virtual device (LED requests)."""


class InputEngineError(RuntimeError):
    """An input engine operation failed; the message is user readable."""


class InputArgumentError(InputEngineError, ValueError):
    """An input engine request carried an invalid argument."""


@runtime_checkable
class BindingSource(Protocol):
    """Provider of the active profile state (``ConfigService`` satisfies it)."""

    def active_state(self) -> Mapping[str, object]: ...

    def subscribe_profile_changes(self, callback: Callable[[], None]) -> Callable[[], None]: ...


@dataclass(frozen=True, slots=True)
class NodeInfo:
    """Static description of one physical evdev node."""

    path: str
    sys_id: str
    name: str
    vendor: int
    product: int
    version: int = 1
    bustype: int = 0x03
    phys: str = ""
    label: str = ""
    capabilities: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    absinfo: Mapping[int, tuple[int, int, int, int, int, int]] = field(default_factory=dict)
    input_props: tuple[int, ...] = ()

    @property
    def usb_id(self) -> str:
        return f"{self.vendor:04x}:{self.product:04x}"

    @property
    def key(self) -> tuple[str, str]:
        return (self.path, self.sys_id)

    @property
    def keys(self) -> frozenset[int]:
        return frozenset(self.capabilities.get(EV_KEY, ()))

    @property
    def is_pointer(self) -> bool:
        rel = self.capabilities.get(EV_REL, ())
        return ecodes.REL_X in rel and ecodes.REL_Y in rel and ecodes.BTN_LEFT in self.keys

    @property
    def is_keyboard(self) -> bool:
        keys = self.keys
        return ecodes.KEY_A in keys and ecodes.KEY_Z in keys

    @property
    def interface_number(self) -> int:
        _, _, tail = self.phys.rpartition("/input")
        return int(tail) if tail.isdigit() else 1 << 16


class InputNode(Protocol):
    """An opened physical evdev node."""

    def fileno(self) -> int: ...

    def read(self) -> Sequence[RawEvent]:
        """Return pending events (empty when none); raise ``OSError`` when gone."""

    def active_keys(self) -> Collection[int]: ...

    def grab(self) -> None: ...

    def ungrab(self) -> None: ...

    def write(self, ev_type: int, code: int, value: int) -> None:
        """Send an output event (LED state) to the physical device."""

    def close(self) -> None: ...


class InputDeviceProvider(Protocol):
    """Enumerates and opens physical Razer nodes (injectable for tests)."""

    def scan(self) -> Sequence[NodeInfo]:
        """Return the currently present Razer nodes, excluding our virtual devices."""

    def open(self, info: NodeInfo) -> InputNode: ...


@dataclass(frozen=True, slots=True)
class VirtualDeviceSpec:
    """Everything needed to create one ``uinput`` device."""

    name: str
    capabilities: Mapping[int, tuple[int, ...]]
    absinfo: Mapping[int, tuple[int, int, int, int, int, int]] = field(default_factory=dict)
    vendor: int = 0
    product: int = 0
    version: int = 1
    bustype: int = 0x06
    phys: str = VIRTUAL_DEVICE_PREFIX
    input_props: tuple[int, ...] = ()


class VirtualDevice(Protocol):
    """A created ``uinput`` device."""

    def write(self, ev_type: int, code: int, value: int) -> None: ...

    def fileno(self) -> int | None:
        """Readable descriptor for output events, or ``None`` when unsupported."""

    def read_output(self) -> Sequence[OutputEvent]: ...

    def close(self) -> None: ...


UInputFactory = Callable[[VirtualDeviceSpec], VirtualDevice]


# ---------------------------------------------------------------------------
# Key names and triggers


def key_code(name: str) -> int:
    """Return the evdev code for a ``KEY_*``/``BTN_*`` name."""

    if not isinstance(name, str) or not name.startswith(("KEY_", "BTN_")):
        raise InputArgumentError(f"{name!r} is not an evdev key name")
    code = ecodes.ecodes.get(name)
    if not isinstance(code, int) or not 0 < code <= ecodes.KEY_MAX:
        raise InputArgumentError(f"{name!r} is not an evdev key name")
    return code


def key_name(code: int) -> str | None:
    """Return the canonical evdev name of a key/button code."""

    preferred = _PREFERRED_NAMES.get(code)
    if preferred is not None:
        return preferred
    for table in (ecodes.KEY, ecodes.BTN):
        names = table.get(code)
        if isinstance(names, str):
            return names
        if names:
            return str(names[0])
    return None


def parse_trigger(trigger: str) -> tuple[str, int]:
    """Split ``"1532:028d/KEY_F1"`` into ``("1532:028d", KEY_F1)``."""

    if not isinstance(trigger, str):
        raise InputArgumentError("trigger must be text")
    usb_id, separator, name = trigger.partition("/")
    vid, colon, pid = usb_id.partition(":")
    if (
        not separator
        or not colon
        or len(vid) != 4
        or len(pid) != 4
        or any(char not in "0123456789abcdef" for char in vid + pid)
    ):
        raise InputArgumentError(f"trigger {trigger!r} must look like '1532:028d/KEY_F1'")
    return usb_id, key_code(name)


def format_trigger(usb_id: str, code: int) -> str:
    name = key_name(code)
    if name is None:
        raise InputArgumentError(f"key code {code} has no evdev name")
    return f"{usb_id}/{name}"


# ---------------------------------------------------------------------------
# Binding tables


@dataclass(frozen=True, slots=True)
class KeyAction:
    codes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class DisableAction:
    pass


@dataclass(frozen=True, slots=True)
class TextAction:
    text: str


@dataclass(frozen=True, slots=True)
class LaunchAction:
    argv: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MacroAction:
    macro_id: str
    mode: str


@dataclass(frozen=True, slots=True)
class LayerAction:
    layer_id: str
    mode: str


Action = KeyAction | DisableAction | TextAction | LaunchAction | MacroAction | LayerAction


@dataclass(frozen=True, slots=True)
class MacroStep:
    """One playable macro step: a key transition or a delay in seconds."""

    code: int = 0
    down: bool = False
    delay: float = 0.0


@dataclass(frozen=True, slots=True)
class BindingTables:
    """Lookup tables derived from one active profile state."""

    base_layer: str | None = None
    bindings: Mapping[tuple[str, str, int], Action] = field(default_factory=dict)
    macros: Mapping[str, tuple[MacroStep, ...]] = field(default_factory=dict)
    triggers: Mapping[str, frozenset[int]] = field(default_factory=dict)


def build_tables(state: Mapping[str, object]) -> BindingTables:
    """Derive lookup tables; malformed entries are skipped (fail closed) and logged."""

    if not isinstance(state, Mapping):
        LOG.warning("active profile state is not a mapping; no bindings are active")
        return BindingTables()
    layers: dict[str, bool] = {}
    for layer in _items(state.get("layers")):
        if isinstance(layer, Mapping) and isinstance(layer.get("id"), str):
            layers[layer["id"]] = layer.get("is_base") is True
    base = next((layer_id for layer_id, is_base in layers.items() if is_base), None)

    macros: dict[str, tuple[MacroStep, ...]] = {}
    for macro in _items(state.get("macros")):
        if not isinstance(macro, Mapping) or not isinstance(macro.get("id"), str):
            continue
        try:
            macros[macro["id"]] = parse_macro_events(macro.get("events"))
        except InputArgumentError as error:
            LOG.warning("ignoring macro %r: %s", macro["id"], error)

    bindings: dict[tuple[str, str, int], Action] = {}
    triggers: dict[str, set[int]] = {}
    if base is not None:
        for binding in _items(state.get("bindings")):
            if not isinstance(binding, Mapping):
                continue
            try:
                layer_id = binding.get("layer_id")
                if layer_id not in layers:
                    raise InputArgumentError(f"unknown layer {layer_id!r}")
                usb_id, code = parse_trigger(binding.get("trigger"))  # type: ignore[arg-type]
                action = parse_action(binding.get("action"), layers, macros)
            except InputArgumentError as error:
                LOG.warning("ignoring binding %r: %s", binding.get("id"), error)
                continue
            bindings[(str(layer_id), usb_id, code)] = action
            triggers.setdefault(usb_id, set()).add(code)
    elif state.get("bindings"):
        LOG.warning("active profile has no base layer; no bindings are active")
    return BindingTables(
        base_layer=base,
        bindings=bindings,
        macros=macros,
        triggers={usb_id: frozenset(codes) for usb_id, codes in triggers.items()},
    )


def parse_action(
    value: object, layers: Collection[str], macros: Mapping[str, object]
) -> Action:
    if not isinstance(value, Mapping):
        raise InputArgumentError("action must be an object")
    kind = value.get("type")
    if kind == "key":
        names = value.get("keys")
        if not isinstance(names, (list, tuple)) or not names:
            raise InputArgumentError("key action needs a non-empty key list")
        codes = tuple(_action_code(name) for name in names)
        if len(set(codes)) != len(codes):
            raise InputArgumentError("key action repeats a key")
        return KeyAction(codes)
    if kind == "mouse_button":
        button = value.get("button")
        if button not in MOUSE_BUTTONS:
            raise InputArgumentError(f"unknown mouse button {button!r}")
        return KeyAction((MOUSE_BUTTONS[str(button)],))
    if kind == "disable":
        return DisableAction()
    if kind == "text":
        text = value.get("text")
        if not isinstance(text, str) or not text or len(text) > 500:
            raise InputArgumentError("text action needs 1-500 characters")
        return TextAction(text)
    if kind == "launch":
        argv = value.get("argv")
        if (
            not isinstance(argv, (list, tuple))
            or not 1 <= len(argv) <= 32
            or not all(isinstance(item, str) and item for item in argv)
        ):
            raise InputArgumentError("launch action needs 1-32 non-empty argv strings")
        return LaunchAction(tuple(argv))
    if kind == "macro":
        macro_id, mode = value.get("macro_id"), value.get("mode")
        if macro_id not in macros:
            raise InputArgumentError(f"unknown macro {macro_id!r}")
        if mode not in _MACRO_MODES:
            raise InputArgumentError(f"unknown macro mode {mode!r}")
        return MacroAction(str(macro_id), str(mode))
    if kind == "layer":
        layer_id, mode = value.get("layer_id"), value.get("mode")
        if layer_id not in layers:
            raise InputArgumentError(f"unknown layer {layer_id!r}")
        if mode not in _LAYER_MODES:
            raise InputArgumentError(f"unknown layer mode {mode!r}")
        return LayerAction(str(layer_id), str(mode))
    raise InputArgumentError(f"unsupported action type {kind!r}")


def parse_macro_events(events: object) -> tuple[MacroStep, ...]:
    if not isinstance(events, (list, tuple)):
        raise InputArgumentError("macro events must be a list")
    steps: list[MacroStep] = []
    for event in events:
        if not isinstance(event, Mapping):
            raise InputArgumentError("macro event must be an object")
        kind = event.get("type")
        if kind in ("key_down", "key_up"):
            steps.append(MacroStep(code=_action_code(event.get("key")), down=kind == "key_down"))
        elif kind in ("mouse_down", "mouse_up"):
            button = event.get("button")
            if button not in MOUSE_BUTTONS:
                raise InputArgumentError(f"unknown mouse button {button!r}")
            steps.append(MacroStep(code=MOUSE_BUTTONS[str(button)], down=kind == "mouse_down"))
        elif kind == "delay":
            milliseconds = event.get("milliseconds")
            if (
                isinstance(milliseconds, bool)
                or not isinstance(milliseconds, int)
                or not 0 <= milliseconds <= MAX_MACRO_DELAY_MS
            ):
                raise InputArgumentError("macro delay must be 0-600000 milliseconds")
            steps.append(MacroStep(delay=milliseconds / 1000))
        else:
            raise InputArgumentError(f"unsupported macro event {kind!r}")
    return tuple(steps)


def text_steps(text: str) -> tuple[tuple[MacroStep, ...], str]:
    """Return US-layout key steps for ``text`` and the characters that were skipped."""

    shift = ecodes.KEY_LEFTSHIFT
    steps: list[MacroStep] = []
    skipped: list[str] = []
    for char in text:
        if char in _US_UNSHIFTED:
            code, shifted = ecodes.ecodes[_US_UNSHIFTED[char]], False
        elif char in _US_SHIFTED:
            code, shifted = ecodes.ecodes[_US_SHIFTED[char]], True
        else:
            if char not in skipped:
                skipped.append(char)
            continue
        if shifted:
            steps.append(MacroStep(code=shift, down=True))
        steps.append(MacroStep(code=code, down=True))
        steps.append(MacroStep(code=code, down=False))
        if shifted:
            steps.append(MacroStep(code=shift, down=False))
        steps.append(MacroStep(delay=_TEXT_KEY_DELAY))
    return tuple(steps), "".join(skipped)


def _action_code(name: object) -> int:
    code = key_code(name)  # type: ignore[arg-type]
    if code not in _ACTION_KEY_SET:
        raise InputArgumentError(f"{name!r} cannot be emitted")
    return code


def _items(value: object) -> Sequence[object]:
    return value if isinstance(value, (list, tuple)) else ()


# ---------------------------------------------------------------------------
# Failsafe and recording helpers


class FailsafeMonitor:
    """Detects the failsafe chord held for ``hold_seconds`` on physical keys."""

    def __init__(
        self,
        chord: Iterable[int],
        hold_seconds: float,
        clock: Callable[[], float],
    ) -> None:
        self._chord = frozenset(chord)
        self._hold = hold_seconds
        self._clock = clock
        self._held: set[tuple[object, int]] = set()
        self._since: float | None = None

    @property
    def armed(self) -> bool:
        """Whether the full chord is currently held."""

        return self._since is not None

    def key_event(self, source: object, code: int, value: int) -> bool:
        """Track one physical key event; return ``True`` once the hold time elapsed."""

        if code in self._chord:
            if value == 0:
                self._held.discard((source, code))
            else:
                self._held.add((source, code))
            self._update()
        return self.poll()

    def forget(self, source: object) -> None:
        self._held = {entry for entry in self._held if entry[0] != source}
        self._update()

    def reset(self) -> None:
        self._held.clear()
        self._since = None

    def poll(self) -> bool:
        return self._since is not None and self._clock() - self._since >= self._hold

    def _update(self) -> None:
        complete = {code for _, code in self._held} >= self._chord
        if not complete:
            self._since = None
        elif self._since is None:
            self._since = self._clock()


class MacroRecorder:
    """Accumulates physical key/button transitions as contract macro EVENTs."""

    def __init__(self) -> None:
        self._entries: list[tuple[float, dict[str, object]]] = []
        self._down: set[int] = set()

    def record(self, code: int, value: int, timestamp: float) -> bool:
        """Record one transition; return whether it was kept."""

        if value not in (0, 1):
            return False
        if value == 0 and code not in self._down:
            return False
        button = _RECORDED_BUTTONS.get(code)
        if button is not None:
            event: dict[str, object] = {
                "type": "mouse_down" if value else "mouse_up",
                "button": button,
            }
        else:
            name = key_name(code)
            if name is None:
                return False
            event = {"type": "key_down" if value else "key_up", "key": name}
        if value:
            self._down.add(code)
        else:
            self._down.discard(code)
        self._entries.append((timestamp, event))
        return True

    def events(self) -> list[dict[str, object]]:
        """Return the events with delays between them (never a leading delay)."""

        result: list[dict[str, object]] = []
        previous: float | None = None
        for timestamp, event in self._entries:
            if previous is not None:
                milliseconds = min(
                    MAX_MACRO_DELAY_MS, max(0, round((timestamp - previous) * 1000))
                )
                if milliseconds:
                    result.append({"type": "delay", "milliseconds": milliseconds})
            previous = timestamp
            result.append(dict(event))
        return result

    def stop(self) -> list[dict[str, object]]:
        return self.events()


# ---------------------------------------------------------------------------
# Engine


_CLOSED, _PASSIVE, _PENDING, _GRABBED = "closed", "passive", "pending", "grabbed"
_PASSTHROUGH, _CONSUMED, _KEYS, _LAYER_HOLD, _MACRO_HOLD = (
    "passthrough",
    "consumed",
    "keys",
    "layer_hold",
    "macro_hold",
)


class _MacroRun:
    __slots__ = ("done", "held", "task")

    def __init__(self) -> None:
        self.held: dict[int, int] = {}
        self.task: asyncio.Task[None] | None = None
        self.done = False


@dataclass(frozen=True, slots=True)
class _Route:
    """What a physical press did, so its release undoes exactly that."""

    kind: str
    codes: tuple[int, ...] = ()
    layer: str | None = None
    run: _MacroRun | None = None


_CONSUMED_ROUTE = _Route(_CONSUMED)
_PASSTHROUGH_ROUTE = _Route(_PASSTHROUGH)


class _Node:
    __slots__ = (
        "dropping",
        "grab_failed",
        "handle",
        "info",
        "mirror",
        "mirror_down",
        "mode",
        "output_fd",
    )

    def __init__(self, info: NodeInfo) -> None:
        self.info = info
        self.handle: InputNode | None = None
        self.mirror: VirtualDevice | None = None
        self.output_fd: int | None = None
        self.mode = _CLOSED
        self.mirror_down: set[int] = set()
        self.grab_failed = False
        self.dropping = False


class InputEngine:
    """Remaps bound Razer keys/buttons, plays macros and switches layers."""

    def __init__(
        self,
        source: BindingSource,
        *,
        device_factory: InputDeviceProvider | None = None,
        uinput_factory: UInputFactory | None = None,
        path_resolver: Callable[[str], str | None] | None = None,
        launcher: Callable[[Sequence[str]], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
        rescan_interval: float = 2.0,
        failsafe_hold_seconds: float = FAILSAFE_HOLD_SECONDS,
        recording_limit_seconds: float = RECORDING_LIMIT_SECONDS,
        progress_interval: float = 0.1,
    ) -> None:
        self._source = source
        self._provider = device_factory if device_factory is not None else EvdevDeviceProvider()
        self._uinput_factory = uinput_factory if uinput_factory is not None else create_uinput
        self._path_resolver = path_resolver
        self._launcher = launcher if launcher is not None else self._spawn
        self._clock = clock
        self._rescan_interval = rescan_interval
        self._failsafe_hold = failsafe_hold_seconds
        self._recording_limit = recording_limit_seconds
        self._progress_interval = progress_interval

        self._loop: asyncio.AbstractEventLoop | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._rescan_task: asyncio.Task[None] | None = None
        self._started = False
        self._closed = False
        self._enabled = True
        self._error: str | None = None
        self._generation = 0

        self._tables = BindingTables()
        self._nodes: dict[tuple[str, str], _Node] = {}
        self._routes: dict[tuple[tuple[str, str], int], _Route] = {}
        self._held_layers: list[str] = []
        self._toggled_layer: str | None = None

        self._actions: VirtualDevice | None = None
        self._action_holds: dict[int, int] = {}
        self._runs: set[_MacroRun] = set()
        self._once_runs: dict[tuple[str, int], _MacroRun] = {}
        self._toggle_runs: dict[tuple[str, int], _MacroRun] = {}
        self._reported_text: set[str] = set()
        self._children: list[subprocess.Popen[bytes]] = []

        self._failsafe = FailsafeMonitor(
            (ecodes.ecodes[name] for name in FAILSAFE_CHORD), failsafe_hold_seconds, clock
        )
        self._failsafe_codes = frozenset(ecodes.ecodes[name] for name in FAILSAFE_CHORD)
        self._failsafe_timer: asyncio.TimerHandle | None = None

        self._capture: asyncio.Future[str] | None = None
        self._recorder: MacroRecorder | None = None
        self._recorded: list[dict[str, object]] | None = None
        self._recording_timer: asyncio.TimerHandle | None = None
        self._progress_timer: asyncio.TimerHandle | None = None
        self._progress_last = float("-inf")
        self._recording_listeners: list[Callable[[list[dict[str, object]]], None]] = []

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        """Subscribe to profile changes, discover devices and apply bindings."""

        if self._started:
            return
        self._started = True
        self._loop = asyncio.get_running_loop()
        self._unsubscribe = self._source.subscribe_profile_changes(self._on_profile_changed)
        self._tables = build_tables(self._source.active_state())
        self.rescan()
        if self._rescan_interval > 0:
            self._rescan_task = self._loop.create_task(self._rescan_loop())

    async def stop(self) -> None:
        """Release every hold and grab, destroy virtual devices and stop."""

        if self._closed:
            return
        self._closed = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._rescan_task is not None:
            self._rescan_task.cancel()
            self._rescan_task = None
        self._teardown()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def recording(self) -> bool:
        return self._recorder is not None

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable remapping; enabling clears a reported error."""

        if enabled:
            self._enabled = True
            self._error = None
            for node in self._nodes.values():
                node.grab_failed = False
        else:
            self._enabled = False
            self._release_synthetic_holds()
        self._reconcile()

    def status(self) -> dict[str, object]:
        return {
            "enabled": self._enabled,
            "grabbed": sorted(
                {node.info.usb_id for node in self._nodes.values() if node.mode == _GRABBED}
            ),
            "recording": self._recorder is not None,
            "failsafe": {"chord": list(FAILSAFE_CHORD), "hold_seconds": FAILSAFE_HOLD_SECONDS},
            "error": self._error,
        }

    def list_devices(self) -> list[dict[str, object]]:
        groups: dict[str, list[NodeInfo]] = {}
        for node in self._usable_nodes():
            groups.setdefault(node.info.usb_id, []).append(node.info)
        grabbed = {node.info.usb_id for node in self._nodes.values() if node.mode == _GRABBED}
        devices: list[dict[str, object]] = []
        for usb_id in sorted(groups):
            infos = sorted(groups[usb_id], key=lambda info: (info.interface_number, info.path))
            primary = infos[0]
            path = self._path_resolver(usb_id) if self._path_resolver is not None else None
            codes = sorted(set().union(*(info.keys for info in infos)))
            devices.append(
                {
                    "usb_id": usb_id,
                    "name": _display_name(primary.name),
                    "kind": _device_kind(primary),
                    "device_path": path or "",
                    "triggers": [name for code in codes if (name := key_name(code))],
                    "grabbed": usb_id in grabbed,
                }
            )
        return devices

    def add_recording_listener(
        self, callback: Callable[[list[dict[str, object]]], None]
    ) -> Callable[[], None]:
        """Register a rate-limited recording progress listener; returns unsubscribe."""

        self._recording_listeners.append(callback)

        def unsubscribe() -> None:
            if callback in self._recording_listeners:
                self._recording_listeners.remove(callback)

        return unsubscribe

    # -- discovery ---------------------------------------------------------

    def rescan(self) -> None:
        """Synchronise known nodes with the provider and re-apply grabs."""

        if self._closed:
            return
        try:
            infos = self._provider.scan()
        except OSError as error:
            LOG.warning("could not enumerate input devices: %s", error)
            return
        present = {info.key: info for info in infos}
        for key in [key for key in self._nodes if key not in present]:
            self._drop_node(key)
        for key, info in present.items():
            if key not in self._nodes:
                self._nodes[key] = _Node(info)
        self._children = [child for child in self._children if child.poll() is None]
        self._reconcile()

    async def _rescan_loop(self) -> None:
        while True:
            await asyncio.sleep(self._rescan_interval)
            self.rescan()

    def _usable_nodes(self) -> list[_Node]:
        """Nodes of USB devices that look like a keyboard or a pointer."""

        usable_ids = {
            node.info.usb_id
            for node in self._nodes.values()
            if node.info.is_keyboard or node.info.is_pointer
        }
        return [node for node in self._nodes.values() if node.info.usb_id in usable_ids]

    # -- profile changes ---------------------------------------------------

    def _on_profile_changed(self) -> None:
        if self._closed:
            return
        tables = build_tables(self._source.active_state())
        if tables == self._tables:
            return
        self._release_synthetic_holds()
        self._tables = tables
        for node in self._nodes.values():
            node.grab_failed = False
        self._reconcile()

    # -- grab management ---------------------------------------------------

    def _reconcile(self) -> None:
        if self._closed or self._loop is None:
            return
        usable = self._usable_nodes()
        session = self._capture is not None or self._recorder is not None
        want_grab: set[tuple[str, str]] = set()
        for node in usable:
            if session:
                want_grab.add(node.info.key)
            elif self._enabled:
                bound = self._tables.triggers.get(node.info.usb_id)
                if bound and bound & node.info.keys:
                    want_grab.add(node.info.key)
        binding_grabs = bool(want_grab) and not session
        if binding_grabs and self._actions is None:
            try:
                self._ensure_actions()
            except InputEngineError:
                want_grab.clear()
                binding_grabs = False
        want_read = set(want_grab)
        if want_grab:
            want_read.update(
                node.info.key for node in usable if node.info.keys & self._failsafe_codes
            )
        generation = self._generation
        for node in list(self._nodes.values()):
            if self._generation != generation:
                return
            key = node.info.key
            if self._nodes.get(key) is not node:
                continue
            if key in want_grab:
                self._grab(node)
                continue
            if node.mode in (_GRABBED, _PENDING):
                self._ungrab(node)
            if key in want_read:
                self._open_node(node)
            else:
                self._close_node(node)
        if not session and not binding_grabs and not self._runs and self._actions is not None:
            self._close_actions()

    def _open_node(self, node: _Node) -> bool:
        if node.handle is not None:
            return True
        assert self._loop is not None
        try:
            handle = self._provider.open(node.info)
        except OSError as error:
            LOG.warning("could not open %s: %s", node.info.path, error)
            return False
        node.handle = handle
        node.mode = _PASSIVE
        self._loop.add_reader(handle.fileno(), self._on_readable, node)
        return True

    def _grab(self, node: _Node) -> None:
        if node.mode == _GRABBED or node.grab_failed or not self._open_node(node):
            return
        handle = node.handle
        assert handle is not None and self._loop is not None
        if node.mirror is None:
            try:
                node.mirror = self._uinput_factory(_mirror_spec(node.info))
            except OSError as error:
                self._error = f"cannot create virtual device for {node.info.name}: {error}"
                LOG.error("%s", self._error)
                node.grab_failed = True
                return
            node.output_fd = node.mirror.fileno()
            if node.output_fd is not None:
                self._loop.add_reader(node.output_fd, self._on_mirror_output, node)
        # Events already queued were delivered to the system as well.
        if not self._drain_passive(node):
            return
        if handle.active_keys():
            node.mode = _PENDING
            return
        try:
            handle.grab()
        except OSError as error:
            LOG.warning("could not grab %s: %s", node.info.path, error)
            node.grab_failed = True
            self._destroy_mirror(node)
            node.mode = _PASSIVE
            return
        node.mode = _GRABBED
        LOG.info("grabbed %s (%s)", node.info.path, node.info.usb_id)

    def _drain_passive(self, node: _Node) -> bool:
        handle = node.handle
        assert handle is not None
        try:
            events = handle.read()
        except OSError as error:
            LOG.info("input node %s went away: %s", node.info.path, error)
            self._drop_node(node.info.key)
            return False
        for ev_type, code, value, _ in events:
            if ev_type == EV_KEY and self._failsafe_event(node, code, value):
                return False
        return node.handle is not None

    def _ungrab(self, node: _Node) -> None:
        self._release_node_routes(node)
        if node.mode == _GRABBED and node.handle is not None:
            try:
                node.handle.ungrab()
            except OSError as error:
                LOG.debug("ungrab of %s failed: %s", node.info.path, error)
            LOG.info("released %s (%s)", node.info.path, node.info.usb_id)
        self._destroy_mirror(node)
        node.dropping = False
        node.mode = _PASSIVE if node.handle is not None else _CLOSED

    def _close_node(self, node: _Node) -> None:
        if node.mode in (_GRABBED, _PENDING):
            self._ungrab(node)
        handle = node.handle
        if handle is None:
            return
        node.handle = None
        node.mode = _CLOSED
        if self._loop is not None:
            self._loop.remove_reader(handle.fileno())
        try:
            handle.close()
        except OSError as error:
            LOG.debug("closing %s failed: %s", node.info.path, error)
        self._failsafe.forget(node.info.key)
        self._failsafe_rearm()

    def _destroy_mirror(self, node: _Node) -> None:
        mirror = node.mirror
        if mirror is None:
            return
        if node.mirror_down:
            for code in sorted(node.mirror_down):
                mirror.write(EV_KEY, code, 0)
            mirror.write(EV_SYN, SYN_REPORT, 0)
            node.mirror_down.clear()
        if node.output_fd is not None and self._loop is not None:
            self._loop.remove_reader(node.output_fd)
        node.output_fd = None
        node.mirror = None
        mirror.close()

    def _drop_node(self, key: tuple[str, str]) -> None:
        node = self._nodes.pop(key, None)
        if node is None:
            return
        self._release_node_routes(node)
        self._destroy_mirror(node)
        if node.mode == _GRABBED:
            node.mode = _PASSIVE
        self._close_node(node)

    def _unplugged(self, node: _Node, error: OSError) -> None:
        LOG.info("input node %s went away: %s", node.info.path, error)
        self._drop_node(node.info.key)
        self._reconcile()

    # -- event processing --------------------------------------------------

    def _on_readable(self, node: _Node) -> None:
        handle = node.handle
        if handle is None:
            return
        try:
            events = handle.read()
        except OSError as error:
            self._unplugged(node, error)
            return
        try:
            self._process(node, events)
        except Exception:
            # A failing handler must never leave a device grabbed and dead.
            LOG.exception("input engine failure; releasing every grab")
            self._emergency("input engine internal error; every grab was released")

    def _process(self, node: _Node, events: Sequence[RawEvent]) -> None:
        for ev_type, code, value, timestamp in events:
            if node.handle is None:
                return
            if ev_type == EV_KEY and self._failsafe_event(node, code, value):
                return
            if node.mode != _GRABBED:
                continue
            if node.dropping:
                if ev_type == EV_SYN and code == SYN_REPORT:
                    node.dropping = False
                    self._resync(node)
                    self._forward(node, ev_type, code, value)
                continue
            if ev_type == EV_SYN and code == SYN_DROPPED:
                node.dropping = True
                continue
            if ev_type != EV_KEY:
                if ev_type == EV_LED:
                    # LED state is output-only. The keyboard echoes every LED write we send it; forwarding the
                    # echo to the mirror makes the mirror hand it back as an output request, which
                    # _on_mirror_output writes to the keyboard again, and the two ping-pong endlessly.
                    continue
                self._forward(node, ev_type, code, value)
                continue
            if self._recorder is not None and self._recorder.record(code, value, timestamp):
                self._recording_changed()
            self._key_event(node, code, value)
        if node.mode == _PENDING and node.handle is not None:
            self._grab(node)

    def _key_event(self, node: _Node, code: int, value: int) -> None:
        route_key = (node.info.key, code)
        if value == 0:
            route = self._routes.pop(route_key, None)
            if route is not None:
                self._end_route(node, code, route)
            elif code in node.mirror_down:
                self._forward(node, EV_KEY, code, 0)
            return
        if value != 1:
            route = self._routes.get(route_key)
            if route is None or route.kind == _PASSTHROUGH:
                if code in node.mirror_down:
                    self._forward(node, EV_KEY, code, value)
            elif route.kind == _KEYS:
                self._action_repeat(route.codes[-1])
            return
        stale = self._routes.pop(route_key, None)
        if stale is not None:
            self._end_route(node, code, stale)
        if self._capture is not None:
            if not self._capture.done():
                self._capture.set_result(format_trigger(node.info.usb_id, code))
            self._routes[route_key] = _CONSUMED_ROUTE
            return
        if self._recorder is not None or not self._enabled:
            self._forward(node, EV_KEY, code, 1)
            self._routes[route_key] = _PASSTHROUGH_ROUTE
            return
        trigger = (node.info.usb_id, code)
        action = self._lookup(trigger)
        if action is None:
            self._forward(node, EV_KEY, code, 1)
            self._routes[route_key] = _PASSTHROUGH_ROUTE
            return
        self._routes[route_key] = self._start_action(trigger, action)

    def _forward(self, node: _Node, ev_type: int, code: int, value: int) -> None:
        mirror = node.mirror
        if mirror is None:
            return
        mirror.write(ev_type, code, value)
        if ev_type == EV_KEY:
            if value == 0:
                node.mirror_down.discard(code)
            elif value == 1:
                node.mirror_down.add(code)

    def _resync(self, node: _Node) -> None:
        """Release what the kernel says is no longer held after ``SYN_DROPPED``."""

        assert node.handle is not None
        held = set(node.handle.active_keys())
        for (node_key, code), route in list(self._routes.items()):
            if node_key == node.info.key and code not in held:
                del self._routes[(node_key, code)]
                self._end_route(node, code, route)
        for code in sorted(node.mirror_down - held):
            self._forward(node, EV_KEY, code, 0)

    def _on_mirror_output(self, node: _Node) -> None:
        mirror, handle = node.mirror, node.handle
        if mirror is None:
            return
        try:
            events = mirror.read_output()
        except OSError as error:
            LOG.debug("reading output events of %s failed: %s", node.info.name, error)
            return
        if handle is None:
            return
        for ev_type, code, value in events:
            if ev_type != EV_LED:
                continue
            try:
                handle.write(EV_LED, code, value)
                handle.write(EV_SYN, SYN_REPORT, 0)
            except OSError as error:
                LOG.debug("LED update for %s failed: %s", node.info.path, error)

    # -- actions -----------------------------------------------------------

    @property
    def active_layer(self) -> str | None:
        if self._held_layers:
            return self._held_layers[-1]
        if self._toggled_layer is not None:
            return self._toggled_layer
        return self._tables.base_layer

    def _lookup(self, trigger: tuple[str, int]) -> Action | None:
        base = self._tables.base_layer
        if base is None:
            return None
        layer = self.active_layer
        if layer is not None and layer != base:
            action = self._tables.bindings.get((layer, *trigger))
            if action is not None:
                return action
        return self._tables.bindings.get((base, *trigger))

    def _start_action(self, trigger: tuple[str, int], action: Action) -> _Route:
        if isinstance(action, KeyAction):
            try:
                self._ensure_actions()
            except InputEngineError:
                return _CONSUMED_ROUTE
            for code in action.codes:
                self._action_press(code)
            return _Route(_KEYS, codes=action.codes)
        if isinstance(action, LayerAction):
            if action.mode == "hold":
                self._held_layers.append(action.layer_id)
                return _Route(_LAYER_HOLD, layer=action.layer_id)
            if self._toggled_layer == action.layer_id:
                self._toggled_layer = None
            else:
                self._toggled_layer = action.layer_id
            return _CONSUMED_ROUTE
        if isinstance(action, MacroAction):
            return self._start_macro_action(trigger, action)
        if isinstance(action, TextAction):
            steps, skipped = text_steps(action.text)
            if skipped and action.text not in self._reported_text:
                self._reported_text.add(action.text)
                LOG.warning("text action cannot type %r with a US layout; skipped", skipped)
            if steps:
                self._try_start_run(steps, repeat=False)
            return _CONSUMED_ROUTE
        if isinstance(action, LaunchAction):
            try:
                self._launcher(action.argv)
            except OSError as error:
                LOG.warning("could not launch %s: %s", action.argv[0], error)
            return _CONSUMED_ROUTE
        return _CONSUMED_ROUTE

    def _start_macro_action(self, trigger: tuple[str, int], action: MacroAction) -> _Route:
        steps = self._tables.macros.get(action.macro_id)
        if not steps:
            return _CONSUMED_ROUTE
        if action.mode == "once":
            running = self._once_runs.get(trigger)
            if running is None or running.done:
                run = self._try_start_run(steps, repeat=False)
                if run is not None:
                    self._once_runs[trigger] = run
            return _CONSUMED_ROUTE
        if action.mode == "toggle_repeat":
            running = self._toggle_runs.pop(trigger, None)
            if running is not None and not running.done:
                self._cancel_run(running)
            else:
                run = self._try_start_run(steps, repeat=True)
                if run is not None:
                    self._toggle_runs[trigger] = run
            return _CONSUMED_ROUTE
        run = self._try_start_run(steps, repeat=True)
        return _Route(_MACRO_HOLD, run=run) if run is not None else _CONSUMED_ROUTE

    def _end_route(self, node: _Node, code: int, route: _Route) -> None:
        if route.kind == _PASSTHROUGH:
            if code in node.mirror_down:
                self._forward(node, EV_KEY, code, 0)
        elif route.kind == _KEYS:
            for output in reversed(route.codes):
                self._action_release(output)
        elif route.kind == _LAYER_HOLD:
            if route.layer in self._held_layers:
                index = len(self._held_layers) - 1 - self._held_layers[::-1].index(route.layer)
                del self._held_layers[index]
        elif route.kind == _MACRO_HOLD and route.run is not None:
            self._cancel_run(route.run)

    def _release_node_routes(self, node: _Node) -> None:
        for route_key in [key for key in self._routes if key[0] == node.info.key]:
            route = self._routes.pop(route_key)
            self._end_route(node, route_key[1], route)
        if node.mirror is not None and node.mirror_down:
            for code in sorted(node.mirror_down):
                node.mirror.write(EV_KEY, code, 0)
            node.mirror.write(EV_SYN, SYN_REPORT, 0)
            node.mirror_down.clear()

    def _release_synthetic_holds(self) -> None:
        """Release every synthetic hold and reset layers; physical keys stay tracked."""

        for route_key, route in list(self._routes.items()):
            if route.kind in (_PASSTHROUGH, _CONSUMED):
                continue
            node = self._nodes.get(route_key[0])
            if node is not None:
                self._end_route(node, route_key[1], route)
            self._routes[route_key] = _CONSUMED_ROUTE
        self.stop_macros()
        self._held_layers.clear()
        self._toggled_layer = None
        self._release_all_actions()

    # -- virtual action device ---------------------------------------------

    def _ensure_actions(self) -> bool:
        """Create the shared action device; return whether it was just created."""

        if self._actions is not None:
            return False
        try:
            self._actions = self._uinput_factory(_actions_spec())
        except OSError as error:
            self._error = f"cannot create the virtual input device: {error}"
            LOG.error("%s", self._error)
            raise InputEngineError(self._error) from error
        return True

    def _close_actions(self) -> None:
        self._release_all_actions()
        actions, self._actions = self._actions, None
        if actions is not None:
            actions.close()

    def _action_press(self, code: int) -> None:
        count = self._action_holds.get(code, 0)
        self._action_holds[code] = count + 1
        if count == 0 and self._actions is not None:
            self._actions.write(EV_KEY, code, 1)
            self._actions.write(EV_SYN, SYN_REPORT, 0)

    def _action_release(self, code: int) -> None:
        count = self._action_holds.get(code, 0)
        if count <= 0:
            return
        if count > 1:
            self._action_holds[code] = count - 1
            return
        del self._action_holds[code]
        if self._actions is not None:
            self._actions.write(EV_KEY, code, 0)
            self._actions.write(EV_SYN, SYN_REPORT, 0)

    def _action_repeat(self, code: int) -> None:
        if self._action_holds.get(code) and self._actions is not None:
            self._actions.write(EV_KEY, code, 2)
            self._actions.write(EV_SYN, SYN_REPORT, 0)

    def _release_all_actions(self) -> None:
        holds, self._action_holds = self._action_holds, {}
        if self._actions is None or not holds:
            return
        for code in reversed(list(holds)):
            self._actions.write(EV_KEY, code, 0)
        self._actions.write(EV_SYN, SYN_REPORT, 0)

    # -- macros ------------------------------------------------------------

    async def play_macro(self, macro_id: str) -> None:
        """Play one stored macro once (does not wait for it to finish)."""

        if not self._started or self._closed:
            raise InputEngineError("the input engine is not running")
        steps = self._tables.macros.get(macro_id)
        if steps is None:
            raise InputArgumentError(f"unknown macro {macro_id!r}")
        if self._ensure_actions():
            # Give the compositor time to add the new device before it types.
            await asyncio.sleep(0.2)
        self._start_run(steps, repeat=False)

    def stop_macros(self) -> None:
        """Cancel every running macro and text action, releasing their keys."""

        for run in list(self._runs):
            self._cancel_run(run)
        self._once_runs.clear()
        self._toggle_runs.clear()

    def _try_start_run(self, steps: tuple[MacroStep, ...], *, repeat: bool) -> _MacroRun | None:
        try:
            self._ensure_actions()
        except InputEngineError:
            return None
        return self._start_run(steps, repeat=repeat)

    def _start_run(self, steps: tuple[MacroStep, ...], *, repeat: bool) -> _MacroRun:
        assert self._loop is not None, "InputEngine.start() was not awaited"
        run = _MacroRun()
        self._runs.add(run)
        run.task = self._loop.create_task(self._play(run, steps, repeat))
        return run

    async def _play(self, run: _MacroRun, steps: tuple[MacroStep, ...], repeat: bool) -> None:
        paced = any(step.delay > 0 for step in steps)
        try:
            while True:
                for step in steps:
                    if step.delay or not step.code:
                        await asyncio.sleep(step.delay)
                    elif step.down:
                        run.held[step.code] = run.held.get(step.code, 0) + 1
                        self._action_press(step.code)
                    elif run.held.get(step.code):
                        run.held[step.code] -= 1
                        if not run.held[step.code]:
                            del run.held[step.code]
                        self._action_release(step.code)
                if not repeat:
                    break
                # A macro without delays must not flood the session when repeating.
                await asyncio.sleep(0 if paced else 0.01)
        finally:
            self._finish_run(run)

    def _cancel_run(self, run: _MacroRun) -> None:
        if run.task is not None and not run.task.done():
            run.task.cancel()
        self._finish_run(run)

    def _finish_run(self, run: _MacroRun) -> None:
        if run.done:
            return
        run.done = True
        for code, count in reversed(list(run.held.items())):
            for _ in range(count):
                self._action_release(code)
        run.held.clear()
        self._runs.discard(run)

    @staticmethod
    def _spawn_process(argv: Sequence[str]) -> subprocess.Popen[bytes]:
        return subprocess.Popen(  # noqa: S603 - argv from validated config, never a shell
            list(argv),
            shell=False,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _spawn(self, argv: Sequence[str]) -> None:
        self._children.append(self._spawn_process(argv))

    # -- capture -----------------------------------------------------------

    async def capture_next_trigger(self, timeout_ms: int) -> str:
        """Return the TRIGGER of the next physical press, or ``""`` on timeout."""

        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
            raise InputArgumentError("timeout_ms must be an integer")
        if not 1 <= timeout_ms <= MAX_CAPTURE_TIMEOUT_MS:
            raise InputArgumentError("timeout_ms must be 1-600000")
        self._require_idle_session()
        assert self._loop is not None, "InputEngine.start() was not awaited"
        future: asyncio.Future[str] = self._loop.create_future()
        self._capture = future
        self._release_synthetic_holds()
        self._reconcile()
        try:
            return await asyncio.wait_for(future, timeout_ms / 1000)
        except TimeoutError:
            return ""
        finally:
            if self._capture is future:
                self._capture = None
                self._reconcile()

    # -- recording ---------------------------------------------------------

    def start_recording(self) -> None:
        """Grab every Razer node and record key/button transitions (120 s cap)."""

        self._require_idle_session()
        assert self._loop is not None, "InputEngine.start() was not awaited"
        self._recorded = None
        self._recorder = MacroRecorder()
        self._progress_last = float("-inf")
        self._recording_timer = self._loop.call_later(
            self._recording_limit, self._finish_recording
        )
        self._release_synthetic_holds()
        self._reconcile()

    def stop_recording(self) -> list[dict[str, object]]:
        """Stop (or collect an auto-stopped) recording and return its EVENTs."""

        if self._recorder is not None:
            self._finish_recording()
        result, self._recorded = self._recorded, None
        if result is None:
            raise InputEngineError("no macro recording is in progress")
        return result

    def cancel_recording(self) -> None:
        self._recorded = None
        if self._recorder is None:
            return
        self._recorder = None
        self._cancel_recording_timers()
        self._reconcile()

    def _finish_recording(self) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        self._recorder = None
        self._cancel_recording_timers()
        self._recorded = recorder.stop()
        self._emit_progress(self._recorded)
        self._reconcile()

    def _cancel_recording_timers(self) -> None:
        for timer in (self._recording_timer, self._progress_timer):
            if timer is not None:
                timer.cancel()
        self._recording_timer = None
        self._progress_timer = None

    def _recording_changed(self) -> None:
        if self._progress_timer is not None:
            return
        elapsed = self._clock() - self._progress_last
        if elapsed >= self._progress_interval:
            self._flush_progress()
        else:
            assert self._loop is not None
            self._progress_timer = self._loop.call_later(
                self._progress_interval - elapsed, self._flush_progress
            )

    def _flush_progress(self) -> None:
        self._progress_timer = None
        if self._recorder is not None:
            self._progress_last = self._clock()
            self._emit_progress(self._recorder.events())

    def _emit_progress(self, events: list[dict[str, object]]) -> None:
        for listener in list(self._recording_listeners):
            listener(events)

    def _require_idle_session(self) -> None:
        if not self._started or self._closed:
            raise InputEngineError("the input engine is not running")
        if self._capture is not None:
            raise InputEngineError("a trigger capture is already in progress")
        if self._recorder is not None:
            raise InputEngineError("a macro recording is already in progress")

    # -- failsafe ----------------------------------------------------------

    def _failsafe_event(self, node: _Node, code: int, value: int) -> bool:
        if code not in self._failsafe_codes:
            return False
        fired = self._failsafe.key_event(node.info.key, code, value)
        if fired:
            self._trigger_failsafe()
            return True
        self._failsafe_rearm()
        return False

    def _failsafe_rearm(self) -> None:
        if not self._failsafe.armed:
            if self._failsafe_timer is not None:
                self._failsafe_timer.cancel()
                self._failsafe_timer = None
        elif self._failsafe_timer is None and self._loop is not None:
            self._failsafe_timer = self._loop.call_later(
                self._failsafe_hold + 0.05, self._failsafe_timeout
            )

    def _failsafe_timeout(self) -> None:
        self._failsafe_timer = None
        if self._failsafe.poll():
            self._trigger_failsafe()
        else:
            self._failsafe_rearm()

    def _trigger_failsafe(self) -> None:
        LOG.error("%s", FAILSAFE_ERROR)
        self._emergency(FAILSAFE_ERROR)

    def _emergency(self, error: str) -> None:
        self._enabled = False
        self._error = error
        self._teardown()

    def _teardown(self) -> None:
        """Release everything synchronously: holds, macros, grabs and devices."""

        self._generation += 1
        if self._capture is not None and not self._capture.done():
            self._capture.set_result("")
        self._capture = None
        self._recorder = None
        self._cancel_recording_timers()
        self._release_synthetic_holds()
        for node in list(self._nodes.values()):
            self._release_node_routes(node)
            self._close_node(node)
        self._routes.clear()
        self._close_actions()
        self._failsafe.reset()
        if self._failsafe_timer is not None:
            self._failsafe_timer.cancel()
            self._failsafe_timer = None


# ---------------------------------------------------------------------------
# Device classification helpers


def _display_name(name: str) -> str:
    return name[len("Razer ") :] if name.startswith("Razer Razer ") else name


def _device_kind(primary: NodeInfo) -> str:
    """Classify a USB device from its interface-0 node.

    A keyboard's first interface is the keyboard; a mouse (or a dock carrying a
    mouse) presents the pointer first. Docks are told apart by their name since
    a docked mouse reports the dock's USB id with identical capabilities.
    """

    if primary.is_pointer:
        return "dock" if "dock" in primary.name.lower() else "mouse"
    return "keyboard"


def _mirror_spec(info: NodeInfo) -> VirtualDeviceSpec:
    # EV_REP is left out on purpose: the physical node's repeats are forwarded,
    # and kernel autorepeat on the mirror would double them. EV_FF needs upload
    # handling that Razer keyboards and mice do not use.
    capabilities = {
        ev_type: tuple(codes)
        for ev_type, codes in info.capabilities.items()
        if ev_type not in (EV_SYN, EV_REP, EV_FF) and codes
    }
    return VirtualDeviceSpec(
        name=f"{VIRTUAL_DEVICE_PREFIX} {info.name}"[:79],
        capabilities=capabilities,
        absinfo=dict(info.absinfo),
        vendor=info.vendor,
        product=info.product,
        version=info.version,
        bustype=info.bustype,
        phys=f"{VIRTUAL_DEVICE_PREFIX}/{info.phys}"[:63],
        input_props=info.input_props,
    )


def _actions_spec() -> VirtualDeviceSpec:
    return VirtualDeviceSpec(
        name=ACTIONS_DEVICE_NAME,
        capabilities={
            EV_KEY: _ACTION_KEYS,
            EV_REL: (ecodes.REL_X, ecodes.REL_Y, ecodes.REL_HWHEEL, ecodes.REL_WHEEL),
        },
    )


# ---------------------------------------------------------------------------
# Real evdev / uinput backends


class EvdevDeviceProvider:
    """Enumerate Razer evdev nodes via sysfs without opening unrelated devices."""

    def __init__(
        self,
        *,
        sys_class_input: str = "/sys/class/input",
        by_id_dir: str = "/dev/input/by-id",
    ) -> None:
        self._sys = sys_class_input
        self._by_id = by_id_dir
        self._cache: dict[tuple[str, str], NodeInfo] = {}
        self._failed: set[tuple[str, str]] = set()

    def scan(self) -> Sequence[NodeInfo]:
        import evdev

        labels = self._by_id_labels()
        found: list[NodeInfo] = []
        seen: set[tuple[str, str]] = set()
        for path in evdev.list_devices():
            device_dir = os.path.join(self._sys, os.path.basename(path), "device")
            try:
                vendor = int(_read_text(os.path.join(device_dir, "id", "vendor")), 16)
                name = _read_text(os.path.join(device_dir, "name"))
                sys_id = os.path.realpath(device_dir)
            except (OSError, ValueError):
                continue
            if (
                vendor != RAZER_VENDOR_ID
                or name.startswith(VIRTUAL_DEVICE_PREFIX)
                or "/virtual/" in sys_id
            ):
                continue
            key = (path, sys_id)
            seen.add(key)
            info = self._cache.get(key)
            if info is None and key not in self._failed:
                info = self._probe(path, sys_id, labels.get(os.path.realpath(path), ""))
                if info is None:
                    self._failed.add(key)
                else:
                    self._cache[key] = info
            if info is not None:
                found.append(info)
        self._cache = {key: info for key, info in self._cache.items() if key in seen}
        self._failed &= seen
        return found

    def open(self, info: NodeInfo) -> InputNode:
        import evdev

        device = evdev.InputDevice(info.path)
        if (
            device.info.vendor != info.vendor
            or device.info.product != info.product
            or device.name != info.name
        ):
            device.close()
            raise OSError(errno.ENODEV, f"{info.path} now belongs to another device")
        return EvdevNode(device)

    def _probe(self, path: str, sys_id: str, label: str) -> NodeInfo | None:
        import evdev

        try:
            device = evdev.InputDevice(path)
        except OSError as error:
            LOG.warning("cannot open %s: %s", path, error)
            return None
        try:
            raw = device.capabilities(absinfo=True)
            capabilities: dict[int, tuple[int, ...]] = {}
            absinfo: dict[int, tuple[int, int, int, int, int, int]] = {}
            for ev_type, codes in raw.items():
                if ev_type == EV_SYN:
                    continue
                if ev_type == EV_ABS:
                    for code, info in codes:
                        absinfo[code] = tuple(info)  # type: ignore[assignment]
                    capabilities[ev_type] = tuple(code for code, _ in codes)
                else:
                    capabilities[ev_type] = tuple(codes)
            return NodeInfo(
                path=path,
                sys_id=sys_id,
                name=device.name,
                vendor=device.info.vendor,
                product=device.info.product,
                version=device.info.version,
                bustype=device.info.bustype,
                phys=device.phys or "",
                label=label,
                capabilities=capabilities,
                absinfo=absinfo,
                input_props=tuple(device.input_props()),
            )
        except OSError as error:
            LOG.warning("cannot probe %s: %s", path, error)
            return None
        finally:
            device.close()

    def _by_id_labels(self) -> dict[str, str]:
        try:
            entries = os.listdir(self._by_id)
        except OSError:
            return {}
        return {
            os.path.realpath(os.path.join(self._by_id, entry)): entry
            for entry in entries
            if "-event-" in entry
        }


class EvdevNode:
    """:class:`InputNode` over an ``evdev.InputDevice``."""

    def __init__(self, device: object) -> None:
        self._device = device

    def fileno(self) -> int:
        return self._device.fd  # type: ignore[attr-defined, no-any-return]

    def read(self) -> Sequence[RawEvent]:
        try:
            return [
                (event.type, event.code, event.value, event.timestamp())
                for event in self._device.read()  # type: ignore[attr-defined]
            ]
        except BlockingIOError:
            return []

    def active_keys(self) -> Collection[int]:
        return self._device.active_keys()  # type: ignore[attr-defined, no-any-return]

    def grab(self) -> None:
        self._device.grab()  # type: ignore[attr-defined]

    def ungrab(self) -> None:
        self._device.ungrab()  # type: ignore[attr-defined]

    def write(self, ev_type: int, code: int, value: int) -> None:
        self._device.write(ev_type, code, value)  # type: ignore[attr-defined]

    def close(self) -> None:
        self._device.close()  # type: ignore[attr-defined]


class EvdevVirtualDevice:
    """:class:`VirtualDevice` over ``evdev.UInput``."""

    def __init__(self, uinput: object) -> None:
        self._uinput = uinput

    def write(self, ev_type: int, code: int, value: int) -> None:
        self._uinput.write(ev_type, code, value)  # type: ignore[attr-defined]

    def fileno(self) -> int | None:
        return self._uinput.fd  # type: ignore[attr-defined, no-any-return]

    def read_output(self) -> Sequence[OutputEvent]:
        try:
            return [
                (event.type, event.code, event.value)
                for event in self._uinput.read()  # type: ignore[attr-defined]
            ]
        except BlockingIOError:
            return []

    def close(self) -> None:
        self._uinput.close()  # type: ignore[attr-defined]


def create_uinput(spec: VirtualDeviceSpec) -> VirtualDevice:
    """Default ``uinput_factory``: create an ``evdev.UInput`` from ``spec``."""

    from evdev import AbsInfo, UInput, UInputError

    class _UInput(UInput):  # type: ignore[misc]
        # The created node is not readable by the session user (only the
        # compositor opens it); upstream would sleep two seconds then fail.
        def _find_device(self, fd: int) -> None:  # noqa: ARG002
            return None

    events: dict[int, list[object]] = {}
    for ev_type, codes in spec.capabilities.items():
        if ev_type == EV_ABS:
            events[ev_type] = [
                (code, AbsInfo(*spec.absinfo.get(code, (0, 0, 0, 0, 0, 0)))) for code in codes
            ]
        else:
            events[ev_type] = list(codes)
    try:
        uinput = _UInput(
            events=events,
            name=spec.name,
            vendor=spec.vendor,
            product=spec.product,
            version=spec.version,
            bustype=spec.bustype,
            phys=spec.phys,
            input_props=list(spec.input_props),
        )
    except UInputError as error:
        raise OSError(errno.EACCES, str(error)) from error
    return EvdevVirtualDevice(uinput)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read().strip()


__all__ = [
    "ACTIONS_DEVICE_NAME",
    "FAILSAFE_CHORD",
    "FAILSAFE_HOLD_SECONDS",
    "MOUSE_BUTTONS",
    "RAZER_VENDOR_ID",
    "VIRTUAL_DEVICE_PREFIX",
    "BindingSource",
    "BindingTables",
    "EvdevDeviceProvider",
    "FailsafeMonitor",
    "InputArgumentError",
    "InputDeviceProvider",
    "InputEngine",
    "InputEngineError",
    "InputNode",
    "MacroRecorder",
    "NodeInfo",
    "VirtualDevice",
    "VirtualDeviceSpec",
    "build_tables",
    "create_uinput",
    "format_trigger",
    "key_code",
    "key_name",
    "parse_trigger",
    "text_steps",
]
