"""Pure device layouts, key naming and binding summaries (no Qt).

The keyboard geometry is a full ANSI board with the BlackWidow V4 Pro extras
(macro column, side buttons, command dial, media keys).  Lighting cells use
OpenRazer's matrix coordinates from ``openrazer_daemon.keyboard.KEY_MAPPING``
(the map the daemon's ripple effect uses for ``RazerBlackWidowV4Pro``); the
ANSI backslash, which OpenRazer only lists as the ISO key, uses the free
ANSI slot ``(2, 14)``.  Keys without a matrix cell are drawn but marked as
not lightable.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class KeySpec:
    """One drawable key or button, in layout units (1u = one standard key)."""

    label: str
    code: str | None
    x: float
    y: float
    w: float = 1.0
    h: float = 1.0
    matrix: tuple[int, int] | None = None
    shape: str = "key"


def _row(
    y: float,
    x: float,
    items: Iterable[tuple[str, str | None, float, tuple[int, int] | None]],
) -> list[KeySpec]:
    keys: list[KeySpec] = []
    for label, code, width, cell in items:
        keys.append(KeySpec(label, code, x, y, width, 1.0, cell))
        x += width
    return keys


def _build_keyboard() -> tuple[KeySpec, ...]:
    keys: list[KeySpec] = []
    main_x = 1.25
    # Command dial (button reported as F24 by the OpenRazer driver).
    keys.append(KeySpec("DIAL", "KEY_F24", 0.0, 0.0, 1.0, 1.0, None, "dial"))
    # Side buttons on the left edge of the case (F18-F20).
    for index in range(3):
        keys.append(
            KeySpec(f"S{index + 1}", f"KEY_F{18 + index}", -0.8, 1.25 + index * 1.15, 0.55, 1.0)
        )
    # Dedicated macro column, top to bottom: M5–M1 (F17–F13).
    for index in range(5):
        keys.append(
            KeySpec(f"M{5 - index}", f"KEY_F{17 - index}", 0.0, 1.25 + index, 1.0, 1.0, (index + 1, 0))
        )
    # Function row.
    keys.append(KeySpec("ESC", "KEY_ESC", main_x, 0.0, 1.0, 1.0, (0, 1)))
    for group, start in ((range(1, 5), 3.25), (range(5, 9), 7.75), (range(9, 13), 12.25)):
        x = start
        for number in group:
            keys.append(KeySpec(f"F{number}", f"KEY_F{number}", x, 0.0, 1.0, 1.0, (0, number + 2)))
            x += 1.0
    keys += _row(
        0.0,
        16.5,
        (
            ("PRT\nSC", "KEY_SYSRQ", 1.0, (0, 15)),
            ("SCR\nLK", "KEY_SCROLLLOCK", 1.0, (0, 16)),
            ("PAUSE", "KEY_PAUSE", 1.0, (0, 17)),
        ),
    )
    keys += _row(
        0.0,
        19.75,
        (
            ("MUTE", "KEY_MUTE", 1.0, None),
            ("◀◀", "KEY_PREVIOUSSONG", 1.0, None),
            ("▶❙❙", "KEY_PLAYPAUSE", 1.0, None),
            ("▶▶", "KEY_NEXTSONG", 1.0, None),
        ),
    )
    # Number row.
    number_items: list[tuple[str, str | None, float, tuple[int, int] | None]] = [
        ("`", "KEY_GRAVE", 1.0, (1, 1))
    ]
    for index, digit in enumerate("1234567890"):
        number_items.append((digit, f"KEY_{digit}", 1.0, (1, index + 2)))
    number_items += [
        ("-", "KEY_MINUS", 1.0, (1, 12)),
        ("=", "KEY_EQUAL", 1.0, (1, 13)),
        ("BACKSPACE", "KEY_BACKSPACE", 2.0, (1, 14)),
    ]
    keys += _row(1.25, main_x, number_items)
    # QWERTY row.
    qwerty: list[tuple[str, str | None, float, tuple[int, int] | None]] = [
        ("TAB", "KEY_TAB", 1.5, (2, 1))
    ]
    for index, letter in enumerate("QWERTYUIOP"):
        qwerty.append((letter, f"KEY_{letter}", 1.0, (2, index + 2)))
    qwerty += [
        ("[", "KEY_LEFTBRACE", 1.0, (2, 12)),
        ("]", "KEY_RIGHTBRACE", 1.0, (2, 13)),
        ("\\", "KEY_BACKSLASH", 1.5, (2, 14)),
    ]
    keys += _row(2.25, main_x, qwerty)
    # Home row.
    home: list[tuple[str, str | None, float, tuple[int, int] | None]] = [
        ("CAPS LOCK", "KEY_CAPSLOCK", 1.75, (3, 1))
    ]
    for index, letter in enumerate("ASDFGHJKL"):
        home.append((letter, f"KEY_{letter}", 1.0, (3, index + 2)))
    home += [
        (";", "KEY_SEMICOLON", 1.0, (3, 11)),
        ("'", "KEY_APOSTROPHE", 1.0, (3, 12)),
        ("ENTER", "KEY_ENTER", 2.25, (3, 14)),
    ]
    keys += _row(3.25, main_x, home)
    # Shift row.
    shift: list[tuple[str, str | None, float, tuple[int, int] | None]] = [
        ("SHIFT", "KEY_LEFTSHIFT", 2.25, (4, 1))
    ]
    for index, letter in enumerate("ZXCVBNM"):
        shift.append((letter, f"KEY_{letter}", 1.0, (4, index + 3)))
    shift += [
        (",", "KEY_COMMA", 1.0, (4, 10)),
        (".", "KEY_DOT", 1.0, (4, 11)),
        ("/", "KEY_SLASH", 1.0, (4, 12)),
        ("SHIFT", "KEY_RIGHTSHIFT", 2.75, (4, 14)),
    ]
    keys += _row(4.25, main_x, shift)
    # Bottom row.
    keys += _row(
        5.25,
        main_x,
        (
            ("CTRL", "KEY_LEFTCTRL", 1.25, (5, 1)),
            ("WIN", "KEY_LEFTMETA", 1.25, (5, 2)),
            ("ALT", "KEY_LEFTALT", 1.25, (5, 3)),
            ("", "KEY_SPACE", 6.25, (5, 7)),
            ("ALT", "KEY_RIGHTALT", 1.25, (5, 11)),
            ("FN", None, 1.25, (5, 12)),
            ("MENU", "KEY_COMPOSE", 1.25, (5, 13)),
            ("CTRL", "KEY_RIGHTCTRL", 1.25, (5, 14)),
        ),
    )
    # Navigation cluster.
    keys += _row(
        1.25,
        16.5,
        (
            ("INS", "KEY_INSERT", 1.0, (1, 15)),
            ("HOME", "KEY_HOME", 1.0, (1, 16)),
            ("PG\nUP", "KEY_PAGEUP", 1.0, (1, 17)),
        ),
    )
    keys += _row(
        2.25,
        16.5,
        (
            ("DEL", "KEY_DELETE", 1.0, (2, 15)),
            ("END", "KEY_END", 1.0, (2, 16)),
            ("PG\nDN", "KEY_PAGEDOWN", 1.0, (2, 17)),
        ),
    )
    keys.append(KeySpec("▲", "KEY_UP", 17.5, 4.25, 1.0, 1.0, (4, 16)))
    keys += _row(
        5.25,
        16.5,
        (
            ("◀", "KEY_LEFT", 1.0, (5, 15)),
            ("▼", "KEY_DOWN", 1.0, (5, 16)),
            ("▶", "KEY_RIGHT", 1.0, (5, 17)),
        ),
    )
    # Numeric keypad.
    pad_x = 19.75
    keys += _row(
        1.25,
        pad_x,
        (
            ("NUM\nLK", "KEY_NUMLOCK", 1.0, (1, 18)),
            ("/", "KEY_KPSLASH", 1.0, (1, 19)),
            ("*", "KEY_KPASTERISK", 1.0, (1, 20)),
            ("-", "KEY_KPMINUS", 1.0, (1, 21)),
        ),
    )
    keys += _row(
        2.25, pad_x, (("7", "KEY_KP7", 1.0, (2, 18)), ("8", "KEY_KP8", 1.0, (2, 19)), ("9", "KEY_KP9", 1.0, (2, 20)))
    )
    keys.append(KeySpec("+", "KEY_KPPLUS", pad_x + 3, 2.25, 1.0, 2.0, (2, 21)))
    keys += _row(
        3.25, pad_x, (("4", "KEY_KP4", 1.0, (3, 18)), ("5", "KEY_KP5", 1.0, (3, 19)), ("6", "KEY_KP6", 1.0, (3, 20)))
    )
    keys += _row(
        4.25, pad_x, (("1", "KEY_KP1", 1.0, (4, 18)), ("2", "KEY_KP2", 1.0, (4, 19)), ("3", "KEY_KP3", 1.0, (4, 20)))
    )
    keys.append(KeySpec("ENTER", "KEY_KPENTER", pad_x + 3, 4.25, 1.0, 2.0, (4, 21)))
    keys += _row(5.25, pad_x, (("0", "KEY_KP0", 2.0, (5, 19)), (".", "KEY_KPDOT", 1.0, (5, 20))))
    return tuple(keys)


KEYBOARD_KEYS: tuple[KeySpec, ...] = _build_keyboard()
KEYBOARD_BOUNDS: tuple[float, float, float, float] = (
    min(key.x for key in KEYBOARD_KEYS),
    min(key.y for key in KEYBOARD_KEYS),
    max(key.x + key.w for key in KEYBOARD_KEYS),
    max(key.y + key.h for key in KEYBOARD_KEYS),
)
# Named LEDs from OpenRazer's KEY_MAPPING that are not keys on this board.
NAMED_EXTRA_LEDS: tuple[tuple[str, tuple[int, int]], ...] = (("LOGO", (0, 20)),)
KEY_ROWS = 6


def extra_led_cells(rows: int, cols: int) -> tuple[tuple[str, tuple[int, int]], ...]:
    """Matrix cells outside the key rows: named LEDs plus every underglow cell."""

    cells: list[tuple[str, tuple[int, int]]] = [
        (name, cell) for name, cell in NAMED_EXTRA_LEDS if cell[0] < rows and cell[1] < cols
    ]
    for row in range(KEY_ROWS, rows):
        for col in range(cols):
            cells.append((f"R{row}·{col}", (row, col)))
    return tuple(cells)


def lightable_cells(rows: int, cols: int) -> frozenset[tuple[int, int]]:
    """All matrix cells the per-key editor can paint for a ``rows x cols`` matrix."""

    cells = {
        key.matrix
        for key in KEYBOARD_KEYS
        if key.matrix is not None and key.matrix[0] < rows and key.matrix[1] < cols
    }
    cells.update(cell for _, cell in extra_led_cells(rows, cols))
    return frozenset(cells)


def keyboard_layout(triggers: Sequence[str]) -> tuple[tuple[KeySpec, ...], tuple[str, ...]]:
    """Split trigger names into keys on the drawn board and an extra cluster."""

    on_board = {key.code for key in KEYBOARD_KEYS if key.code is not None}
    extras = tuple(trigger for trigger in triggers if trigger not in on_board)
    return KEYBOARD_KEYS, extras


_COMMON_EXTRAS = frozenset(
    {
        "KEY_MUTE",
        "KEY_VOLUMEUP",
        "KEY_VOLUMEDOWN",
        "KEY_PLAYPAUSE",
        "KEY_NEXTSONG",
        "KEY_PREVIOUSSONG",
        "KEY_STOPCD",
        *(f"KEY_F{number}" for number in range(13, 25)),
        *(f"KEY_PROG{number}" for number in range(1, 5)),
    }
)


def split_extras(extras: Sequence[str], *, buttons_only: bool = False) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split off-layout triggers into likely physical extras and everything else.

    Input nodes advertise their whole key bitmap (hundreds of codes); only
    mouse buttons (and, for keyboards, macro keys, F13-F24 and media keys) are
    shown as chips.
    """

    common = tuple(
        code
        for code in extras
        if code.startswith("BTN_") or not buttons_only and (code in _COMMON_EXTRAS or code.startswith("KEY_MACRO"))
    )
    common_set = set(common)
    return common, tuple(code for code in extras if code not in common_set)


_KEYPAD_COLUMNS = 5
_KEYPAD_MAX_KEYS = 30
_KEYPAD_CORE: tuple[str, ...] = (
    # What Tartarus/Orbweaver-style keypads physically carry, row by row.
    *(f"KEY_{digit}" for digit in "12345"),
    "KEY_TAB", "KEY_Q", "KEY_W", "KEY_E", "KEY_R",
    "KEY_CAPSLOCK", "KEY_A", "KEY_S", "KEY_D", "KEY_F",
    "KEY_LEFTSHIFT", "KEY_Z", "KEY_X", "KEY_C",
    "KEY_SPACE", "KEY_LEFTALT",
    "KEY_UP", "KEY_LEFT", "KEY_DOWN", "KEY_RIGHT",
)
_KEYPAD_ORDER: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *_KEYPAD_CORE,
            *(f"KEY_{letter}" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
            *(f"KEY_{digit}" for digit in "67890"),
            *(f"KEY_F{number}" for number in range(1, 25)),
            "KEY_ESC",
            "KEY_BACKSPACE",
            "KEY_ENTER",
        )
    )
)
_KEYPAD_LABELS: dict[str, str] = {
    "KEY_LEFTSHIFT": "SHIFT",
    "KEY_LEFTALT": "ALT",
    "KEY_UP": "ARROW UP",
    "KEY_DOWN": "ARROW DOWN",
    "KEY_LEFT": "ARROW LEFT",
    "KEY_RIGHT": "ARROW RIGHT",
}


def keypad_layout(triggers: Sequence[str]) -> tuple[tuple[KeySpec, ...], tuple[str, ...]]:
    """Grid of the remappable keys of a keypad, plus the remaining extras.

    A keypad's input node advertises its whole key bitmap, so only a curated
    set is drawn, at most 30 keys in five columns: the keys keypads carry first
    (1-5, Tab, QWER, Caps, ASDF, Shift, ZXC, Space, Alt, arrows), then the rest
    of the letters, digits and F-keys, then buttons.  Left Shift and Left Alt
    are drawn because keypads have them; other modifiers and everything else
    stay available as extras.
    """

    advertised = set(triggers)
    shown = [code for code in _KEYPAD_ORDER if code in advertised]
    shown += [code for code in dict.fromkeys(triggers) if code.startswith("BTN_")]
    shown = shown[:_KEYPAD_MAX_KEYS]
    keys = tuple(
        KeySpec(_KEYPAD_LABELS.get(code) or code.split("_", 1)[1], code, float(index % _KEYPAD_COLUMNS), float(index // _KEYPAD_COLUMNS))
        for index, code in enumerate(shown)
    )
    taken = set(shown)
    return keys, tuple(code for code in triggers if code not in taken)


# Naga-style mouse: top buttons and a 12-button thumb grid in layout units of a
# 10 x 16 canvas (the view scales it).
MOUSE_TOP_BUTTONS: tuple[KeySpec, ...] = (
    KeySpec("LEFT", "BTN_LEFT", 0.6, 0.4, 3.0, 5.2),
    KeySpec("RIGHT", "BTN_RIGHT", 4.4, 0.4, 3.0, 5.2),
    KeySpec("WHEEL", "BTN_MIDDLE", 3.65, 1.2, 0.7, 2.2, None, "wheel"),
    KeySpec("FWD", "BTN_EXTRA", -0.35, 5.6, 0.7, 1.6, None, "side"),
    KeySpec("BACK", "BTN_SIDE", -0.35, 7.4, 0.7, 1.6, None, "side"),
)
MOUSE_GRID: tuple[KeySpec, ...] = tuple(
    KeySpec(label, code, (index % 3) * 1.0, (index // 3) * 1.0)
    for index, (label, code) in enumerate(
        (
            ("1", "KEY_1"), ("2", "KEY_2"), ("3", "KEY_3"),
            ("4", "KEY_4"), ("5", "KEY_5"), ("6", "KEY_6"),
            ("7", "KEY_7"), ("8", "KEY_8"), ("9", "KEY_9"),
            ("10", "KEY_0"), ("11", "KEY_MINUS"), ("12", "KEY_EQUAL"),
        )
    )
)


def mouse_layout(triggers: Sequence[str]) -> tuple[tuple[KeySpec, ...], tuple[KeySpec, ...], tuple[str, ...]]:
    """Top buttons, thumb grid buttons and extra triggers for a mouse."""

    known = {key.code for key in (*MOUSE_TOP_BUTTONS, *MOUSE_GRID)}
    extras = tuple(trigger for trigger in triggers if trigger not in known)
    return MOUSE_TOP_BUTTONS, MOUSE_GRID, extras


# --------------------------------------------------------------------------
# Naming and summaries
# --------------------------------------------------------------------------

_KEY_NAMES: dict[str, str] = {
    "KEY_LEFTCTRL": "Ctrl",
    "KEY_RIGHTCTRL": "Right Ctrl",
    "KEY_LEFTSHIFT": "Shift",
    "KEY_RIGHTSHIFT": "Right Shift",
    "KEY_LEFTALT": "Alt",
    "KEY_RIGHTALT": "AltGr",
    "KEY_LEFTMETA": "Super",
    "KEY_RIGHTMETA": "Right Super",
    "KEY_ESC": "Esc",
    "KEY_GRAVE": "`",
    "KEY_MINUS": "-",
    "KEY_EQUAL": "=",
    "KEY_LEFTBRACE": "[",
    "KEY_RIGHTBRACE": "]",
    "KEY_BACKSLASH": "\\",
    "KEY_SEMICOLON": ";",
    "KEY_APOSTROPHE": "'",
    "KEY_COMMA": ",",
    "KEY_DOT": ".",
    "KEY_SLASH": "/",
    "KEY_CAPSLOCK": "Caps Lock",
    "KEY_BACKSPACE": "Backspace",
    "KEY_ENTER": "Enter",
    "KEY_SPACE": "Space",
    "KEY_TAB": "Tab",
    "KEY_SYSRQ": "Print Screen",
    "KEY_SCROLLLOCK": "Scroll Lock",
    "KEY_PAUSE": "Pause",
    "KEY_INSERT": "Insert",
    "KEY_DELETE": "Delete",
    "KEY_HOME": "Home",
    "KEY_END": "End",
    "KEY_PAGEUP": "Page Up",
    "KEY_PAGEDOWN": "Page Down",
    "KEY_UP": "Up",
    "KEY_DOWN": "Down",
    "KEY_LEFT": "Left",
    "KEY_RIGHT": "Right",
    "KEY_NUMLOCK": "Num Lock",
    "KEY_KPSLASH": "Num /",
    "KEY_KPASTERISK": "Num *",
    "KEY_KPMINUS": "Num -",
    "KEY_KPPLUS": "Num +",
    "KEY_KPENTER": "Num Enter",
    "KEY_KPDOT": "Num .",
    "KEY_COMPOSE": "Menu",
    "KEY_MUTE": "Mute",
    "KEY_VOLUMEUP": "Volume Up",
    "KEY_VOLUMEDOWN": "Volume Down",
    "KEY_PLAYPAUSE": "Play/Pause",
    "KEY_NEXTSONG": "Next Track",
    "KEY_PREVIOUSSONG": "Previous Track",
    "BTN_LEFT": "Left Click",
    "BTN_RIGHT": "Right Click",
    "BTN_MIDDLE": "Middle Click",
    "BTN_SIDE": "Mouse Back",
    "BTN_EXTRA": "Mouse Forward",
    "BTN_FORWARD": "Mouse Forward",
    "BTN_BACK": "Mouse Back",
}

MOUSE_BUTTONS: tuple[tuple[str, str], ...] = (
    ("left", "Left Click"),
    ("right", "Right Click"),
    ("middle", "Middle Click"),
    ("back", "Mouse Back"),
    ("forward", "Mouse Forward"),
)
MACRO_MODES: tuple[tuple[str, str], ...] = (
    ("once", "Play once"),
    ("repeat_while_held", "Repeat while held"),
    ("toggle_repeat", "Toggle repeat"),
)
LAYER_MODES: tuple[tuple[str, str], ...] = (("hold", "Hold"), ("toggle", "Toggle"))


def key_name(code: str) -> str:
    """Human-readable name of an evdev key/button name."""

    if code in _KEY_NAMES:
        return _KEY_NAMES[code]
    if code.startswith("KEY_KP") and len(code) == 7:
        return f"Num {code[-1]}"
    if code.startswith("BTN_") and code[4:].isdigit():
        return f"Button {code[4:]}"
    for prefix in ("KEY_", "BTN_"):
        if code.startswith(prefix):
            rest = code[len(prefix):]
            if len(rest) <= 3:
                return rest
            return rest.replace("_", " ").title()
    return code


def chord_text(keys: Sequence[str]) -> str:
    return " + ".join(key_name(key) for key in keys)


def split_trigger(trigger: str) -> tuple[str, str]:
    """``"1532:028d/KEY_F1"`` -> ``("1532:028d", "KEY_F1")``."""

    usb_id, _, code = trigger.partition("/")
    return usb_id, code


def make_trigger(usb_id: str, code: str) -> str:
    return f"{usb_id.lower()}/{code}"


def describe_action(
    action: Mapping[str, object],
    macro_names: Mapping[str, str] | None = None,
    layer_names: Mapping[str, str] | None = None,
) -> str:
    """One-line summary of a binding action."""

    kind = action.get("type")
    if kind == "key":
        keys = action.get("keys")
        return chord_text([str(key) for key in keys]) if isinstance(keys, list) else "Key"
    if kind == "macro":
        macro_id = str(action.get("macro_id", ""))
        name = (macro_names or {}).get(macro_id, macro_id)
        mode = dict(MACRO_MODES).get(str(action.get("mode")), "")
        return f"Macro: {name}" + (f" ({mode.lower()})" if mode and action.get("mode") != "once" else "")
    if kind == "disable":
        return "Disabled"
    if kind == "mouse_button":
        return dict(MOUSE_BUTTONS).get(str(action.get("button")), "Mouse button")
    if kind == "text":
        text = str(action.get("text", ""))
        return f'Text: "{text if len(text) <= 18 else text[:17] + "…"}"'
    if kind == "launch":
        argv = action.get("argv")
        program = str(argv[0]) if isinstance(argv, list) and argv else "program"
        return f"Launch: {program.rsplit('/', 1)[-1]}"
    if kind == "layer":
        layer_id = str(action.get("layer_id", ""))
        name = (layer_names or {}).get(layer_id, layer_id.title())
        mode = "hold" if action.get("mode") == "hold" else "toggle"
        if layer_id == "hypershift" and mode == "hold":
            return "Hypershift"
        return f"{name} ({mode})"
    return "Custom"


def short_action(action: Mapping[str, object], macro_names: Mapping[str, str] | None = None) -> str:
    """Very short label drawn under a key legend."""

    kind = action.get("type")
    if kind == "key":
        keys = action.get("keys")
        if isinstance(keys, list):
            return "+".join(key_name(str(key)) for key in keys)
    if kind == "macro":
        name = (macro_names or {}).get(str(action.get("macro_id", "")), "Macro")
        return name
    if kind == "disable":
        return "Off"
    if kind == "mouse_button":
        return {"left": "LMB", "right": "RMB", "middle": "MMB", "back": "Back", "forward": "Fwd"}.get(
            str(action.get("button")), "Mouse"
        )
    if kind == "text":
        return "Text"
    if kind == "launch":
        return "Launch"
    if kind == "layer":
        return "HS" if action.get("layer_id") == "hypershift" else "Layer"
    return "•"


def describe_event(event: Mapping[str, object]) -> tuple[str, str]:
    """Macro event -> (action column text, value column text)."""

    kind = event.get("type")
    if kind == "key_down":
        return "Key Press", key_name(str(event.get("key", "")))
    if kind == "key_up":
        return "Key Release", key_name(str(event.get("key", "")))
    if kind == "mouse_down":
        return "Mouse Press", dict(MOUSE_BUTTONS).get(str(event.get("button")), "")
    if kind == "mouse_up":
        return "Mouse Release", dict(MOUSE_BUTTONS).get(str(event.get("button")), "")
    if kind == "delay":
        return "Delay", f"{event.get('milliseconds', 0)} ms"
    return str(kind), ""


__all__ = [
    "KEYBOARD_BOUNDS",
    "KEYBOARD_KEYS",
    "KeySpec",
    "LAYER_MODES",
    "MACRO_MODES",
    "MOUSE_BUTTONS",
    "MOUSE_GRID",
    "MOUSE_TOP_BUTTONS",
    "chord_text",
    "describe_action",
    "describe_event",
    "extra_led_cells",
    "key_name",
    "keyboard_layout",
    "lightable_cells",
    "make_trigger",
    "mouse_layout",
    "short_action",
    "split_extras",
    "split_trigger",
]
