"""The strict, versioned canonical configuration schema.

The schema deliberately contains only immutable data.  It describes intent;
hardware access belongs to the OpenRazer transport layer.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, TypeAlias

SCHEMA_VERSION: Final = 2

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]

_IDENTIFIER_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")

TRIGGER_RE: Final = re.compile(r"[0-9a-f]{4}:[0-9a-f]{4}/[A-Z0-9_]+\Z")
"""A trigger: lowercase ``vid:pid`` of the input device, ``/``, an evdev key name."""

HARDWARE_EFFECT_IDS: Final = frozenset(
    {
        "none",
        "static",
        "spectrum",
        "wave",
        "breathing_single",
        "breathing_dual",
        "breathing_random",
        "reactive",
        "starlight_single",
        "starlight_dual",
        "starlight_random",
        "ripple",
        "ripple_random",
    }
)
LIGHTING_DIRECTIONS: Final = frozenset({"left", "right"})
MOUSE_BUTTONS: Final = frozenset({"left", "right", "middle", "back", "forward"})
MACRO_MODES: Final = frozenset({"once", "repeat_while_held", "toggle_repeat"})
LAYER_MODES: Final = frozenset({"hold", "toggle"})

LED_MATRIX_MAX_ROWS: Final = 32
LED_MATRIX_MAX_COLUMNS: Final = 64
MAX_LED_CELLS: Final = 2_048
MAX_TEXT_ACTION_LENGTH: Final = 500
MAX_LAUNCH_ARGUMENTS: Final = 32
MAX_LAUNCH_ARGUMENT_LENGTH: Final = 4_096
OSPROFILE_FORMAT: Final = "osprofile"
OSPROFILE_VERSION: Final = 2
MAX_PROFILE_DOCUMENT_LENGTH: Final = 4 * 1024 * 1024


class ConfigError(ValueError):
    """Base class for canonical configuration failures."""


class SchemaValidationError(ConfigError):
    """The document or a schema object violates the canonical contract."""


class UnsupportedSchemaVersionError(ConfigError):
    """The document version is not safe for this version of the application."""


class UnknownDiscriminatorError(SchemaValidationError):
    """A tagged union contains an implementation the application does not know."""


class MigrationError(ConfigError):
    """A supported historical document cannot be migrated safely."""


def _require_text(value: object, path: str, *, identifier: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaValidationError(f"{path} must be a non-empty string")
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise SchemaValidationError(f"{path} must not contain Unicode surrogates")
    if identifier and not _IDENTIFIER_RE.fullmatch(value):
        raise SchemaValidationError(
            f"{path} must use only letters, numbers, '.', '_', ':', or '-'"
        )
    return value


def _require_bool(value: object, path: str) -> bool:
    if type(value) is not bool:
        raise SchemaValidationError(f"{path} must be a boolean")
    return value


def _require_int(
    value: object,
    path: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if type(value) is not int:
        raise SchemaValidationError(f"{path} must be an integer")
    if minimum is not None and value < minimum:
        raise SchemaValidationError(f"{path} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise SchemaValidationError(f"{path} must be at most {maximum}")
    return value


def _require_optional_int(
    value: object,
    path: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    if value is None:
        return None
    return _require_int(value, path, minimum=minimum, maximum=maximum)


def _require_choice(value: object, path: str, choices: frozenset[str]) -> str:
    if type(value) is not str or value not in choices:
        expected = ", ".join(repr(choice) for choice in sorted(choices))
        raise SchemaValidationError(f"{path} must be one of {expected}")
    return value


def require_trigger(value: object, path: str = "trigger") -> str:
    """Return ``value`` if it is a canonical ``vid:pid/KEY_NAME`` trigger."""

    trigger = _require_text(value, path)
    if not TRIGGER_RE.fullmatch(trigger):
        raise SchemaValidationError(
            f"{path} must look like '1532:028d/KEY_F1' (lowercase USB "
            "vendor:product id of the input device, '/', evdev key name)"
        )
    return trigger


def _as_immutable_tuple(
    value: object,
    expected_type: type[object],
    path: str,
) -> tuple[object, ...]:
    if isinstance(value, tuple):
        items = value
    elif isinstance(value, list):
        items = tuple(value)
    else:
        raise SchemaValidationError(f"{path} must be a tuple or list")
    for index, item in enumerate(items):
        if not isinstance(item, expected_type):
            raise SchemaValidationError(
                f"{path}[{index}] must be a {expected_type.__name__}"
            )
    return items


def _ensure_unique(values: tuple[str, ...], path: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise SchemaValidationError(f"{path} contains duplicate stable id {value!r}")
        seen.add(value)


def _as_object(value: object, path: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise SchemaValidationError(f"{path} must be an object")
    for key in value:
        if type(key) is not str:
            raise SchemaValidationError(f"{path} has a non-string key")
    return value


def _as_array(value: object, path: str) -> list[object]:
    if not isinstance(value, list):
        raise SchemaValidationError(f"{path} must be an array")
    return value


def _require_exact_keys(
    value: Mapping[str, object],
    path: str,
    required: frozenset[str],
) -> None:
    actual = set(value)
    missing = required - actual
    if missing:
        names = ", ".join(sorted(missing))
        raise SchemaValidationError(f"{path} is missing required keys: {names}")
    unknown = actual - required
    if unknown:
        names = ", ".join(sorted(unknown))
        raise SchemaValidationError(f"{path} contains unknown keys: {names}")


def _require_discriminator(document: Mapping[str, object], path: str) -> str:
    if "type" not in document:
        raise SchemaValidationError(f"{path} is missing required key: type")
    return _require_text(document["type"], f"{path}.type")


@dataclass(frozen=True, slots=True)
class DeviceAssociation:
    """The model and USB product ID that identify a configured device class."""

    model: str
    pid: int

    def __post_init__(self) -> None:
        _require_text(self.model, "device association.model")
        _require_int(self.pid, "device association.pid", minimum=0, maximum=0xFFFF)


@dataclass(frozen=True, slots=True)
class PerformanceSettings:
    """Optional hardware performance controls, expressed in physical units."""

    dpi: int | None = None
    polling_rate_hz: int | None = None
    idle_timeout_seconds: int | None = None

    def __post_init__(self) -> None:
        _require_optional_int(self.dpi, "performance.dpi", minimum=100, maximum=30_000)
        _require_optional_int(
            self.polling_rate_hz,
            "performance.polling_rate_hz",
            minimum=125,
            maximum=8_000,
        )
        _require_optional_int(
            self.idle_timeout_seconds,
            "performance.idle_timeout_seconds",
            minimum=1,
            maximum=86_400,
        )


@dataclass(frozen=True, slots=True)
class RgbColor:
    """An RGB color expressed as three 8-bit channels."""

    red: int
    green: int
    blue: int

    def __post_init__(self) -> None:
        _require_int(self.red, "color.red", minimum=0, maximum=255)
        _require_int(self.green, "color.green", minimum=0, maximum=255)
        _require_int(self.blue, "color.blue", minimum=0, maximum=255)


def _require_optional_color(value: object, path: str) -> None:
    if value is not None and not isinstance(value, RgbColor):
        raise SchemaValidationError(f"{path} must be an RgbColor or null")


class LightingEffect(ABC):
    """A lighting-effect interface serialized with a ``type`` discriminator."""

    __slots__ = ()

    @property
    @abstractmethod
    def discriminator(self) -> str:
        """Return the stable JSON discriminator for this implementation."""


@dataclass(frozen=True, slots=True)
class HardwareLightingEffect(LightingEffect):
    """A native effect that the OpenRazer daemon can apply to hardware."""

    effect: str
    color: RgbColor | None = None
    speed: int | None = None
    direction: str | None = None
    secondary_color: RgbColor | None = None

    def __post_init__(self) -> None:
        _require_choice(
            self.effect,
            "hardware lighting effect.effect",
            HARDWARE_EFFECT_IDS,
        )
        _require_optional_color(self.color, "hardware lighting effect.color")
        _require_optional_color(
            self.secondary_color,
            "hardware lighting effect.secondary_color",
        )
        _require_optional_int(
            self.speed,
            "hardware lighting effect.speed",
            minimum=1,
            maximum=255,
        )
        if self.direction is not None:
            _require_choice(
                self.direction,
                "hardware lighting effect.direction",
                LIGHTING_DIRECTIONS,
            )

    @property
    def discriminator(self) -> str:
        return "hardware"


@dataclass(frozen=True, slots=True)
class LedCell:
    """One LED of a device's OpenRazer lighting matrix."""

    row: int
    col: int
    color: RgbColor

    def __post_init__(self) -> None:
        _require_int(self.row, "led cell.row", minimum=0, maximum=LED_MATRIX_MAX_ROWS - 1)
        _require_int(
            self.col,
            "led cell.col",
            minimum=0,
            maximum=LED_MATRIX_MAX_COLUMNS - 1,
        )
        if not isinstance(self.color, RgbColor):
            raise SchemaValidationError("led cell.color must be an RgbColor")


@dataclass(frozen=True, slots=True)
class PerKeyLightingEffect(LightingEffect):
    """Static per-LED colors; ``background`` fills every LED without a cell."""

    background: RgbColor | None = None
    cells: tuple[LedCell, ...] = ()

    def __post_init__(self) -> None:
        _require_optional_color(self.background, "per-key lighting effect.background")
        cells = _as_immutable_tuple(self.cells, LedCell, "per-key lighting effect.cells")
        if len(cells) > MAX_LED_CELLS:
            raise SchemaValidationError(
                f"per-key lighting effect.cells must contain at most {MAX_LED_CELLS} cells"
            )
        positions: set[tuple[int, int]] = set()
        for cell in cells:
            position = (cell.row, cell.col)
            if position in positions:
                raise SchemaValidationError(
                    "per-key lighting effect.cells contains duplicate cell at "
                    f"row {cell.row}, col {cell.col}"
                )
            positions.add(position)
        object.__setattr__(self, "cells", cells)

    @property
    def discriminator(self) -> str:
        return "per_key"


_LIGHTING_EFFECT_TYPES: Final = (HardwareLightingEffect, PerKeyLightingEffect)


@dataclass(frozen=True, slots=True)
class DeviceSettings:
    """Per-profile settings for one model/PID association."""

    id: str
    association: DeviceAssociation
    performance: PerformanceSettings = field(default_factory=PerformanceSettings)
    lighting: LightingEffect | None = None
    brightness: int | None = None

    def __post_init__(self) -> None:
        _require_text(self.id, "device settings.id", identifier=True)
        if not isinstance(self.association, DeviceAssociation):
            raise SchemaValidationError(
                "device settings.association must be a DeviceAssociation"
            )
        if not isinstance(self.performance, PerformanceSettings):
            raise SchemaValidationError(
                "device settings.performance must be PerformanceSettings"
            )
        if self.lighting is not None and not isinstance(
            self.lighting,
            _LIGHTING_EFFECT_TYPES,
        ):
            raise SchemaValidationError(
                "device settings.lighting must be a hardware or per-key lighting "
                "effect or null"
            )
        _require_optional_int(
            self.brightness,
            "device settings.brightness",
            minimum=0,
            maximum=100,
        )


@dataclass(frozen=True, slots=True)
class BindingLayer:
    """A named binding layer; exactly one layer in a profile is the base layer."""

    id: str
    name: str
    is_base: bool = False

    def __post_init__(self) -> None:
        _require_text(self.id, "binding layer.id", identifier=True)
        _require_text(self.name, "binding layer.name")
        _require_bool(self.is_base, "binding layer.is_base")


class BindingAction(ABC):
    """An action assigned to an input binding."""

    __slots__ = ()

    @property
    @abstractmethod
    def discriminator(self) -> str:
        """Return the stable JSON discriminator for this implementation."""


@dataclass(frozen=True, slots=True)
class KeyAction(BindingAction):
    """Emit one or more named key events."""

    keys: tuple[str, ...]

    def __post_init__(self) -> None:
        keys = _as_immutable_tuple(self.keys, str, "key action.keys")
        if not keys:
            raise SchemaValidationError("key action.keys must not be empty")
        for index, key in enumerate(keys):
            _require_text(key, f"key action.keys[{index}]")
        object.__setattr__(self, "keys", keys)

    @property
    def discriminator(self) -> str:
        return "key"


@dataclass(frozen=True, slots=True)
class MacroAction(BindingAction):
    """Invoke a reusable macro by stable ID."""

    macro_id: str
    mode: str = "once"

    def __post_init__(self) -> None:
        _require_text(self.macro_id, "macro action.macro_id", identifier=True)
        _require_choice(self.mode, "macro action.mode", MACRO_MODES)

    @property
    def discriminator(self) -> str:
        return "macro"


@dataclass(frozen=True, slots=True)
class DisableAction(BindingAction):
    """Swallow the trigger so it has no effect."""

    @property
    def discriminator(self) -> str:
        return "disable"


@dataclass(frozen=True, slots=True)
class MouseButtonAction(BindingAction):
    """Emit one mouse button."""

    button: str

    def __post_init__(self) -> None:
        _require_choice(self.button, "mouse button action.button", MOUSE_BUTTONS)

    @property
    def discriminator(self) -> str:
        return "mouse_button"


@dataclass(frozen=True, slots=True)
class TextAction(BindingAction):
    """Type a short text."""

    text: str

    def __post_init__(self) -> None:
        if type(self.text) is not str or not self.text:
            raise SchemaValidationError("text action.text must be a non-empty string")
        if len(self.text) > MAX_TEXT_ACTION_LENGTH:
            raise SchemaValidationError(
                f"text action.text must be at most {MAX_TEXT_ACTION_LENGTH} characters"
            )
        for character in self.text:
            if 0xD800 <= ord(character) <= 0xDFFF:
                raise SchemaValidationError(
                    "text action.text must not contain Unicode surrogates"
                )
            if character not in "\t\n" and unicodedata.category(character) == "Cc":
                raise SchemaValidationError(
                    "text action.text must not contain control characters other "
                    "than tab and newline"
                )

    @property
    def discriminator(self) -> str:
        return "text"


@dataclass(frozen=True, slots=True)
class LaunchAction(BindingAction):
    """Start a program from an argument vector, never through a shell."""

    argv: tuple[str, ...]

    def __post_init__(self) -> None:
        argv = _as_immutable_tuple(self.argv, str, "launch action.argv")
        if not argv:
            raise SchemaValidationError("launch action.argv must not be empty")
        if len(argv) > MAX_LAUNCH_ARGUMENTS:
            raise SchemaValidationError(
                f"launch action.argv must contain at most {MAX_LAUNCH_ARGUMENTS} items"
            )
        for index, argument in enumerate(argv):
            path = f"launch action.argv[{index}]"
            _require_text(argument, path)
            if "\x00" in argument:
                raise SchemaValidationError(f"{path} must not contain NUL characters")
            if len(argument) > MAX_LAUNCH_ARGUMENT_LENGTH:
                raise SchemaValidationError(
                    f"{path} must be at most {MAX_LAUNCH_ARGUMENT_LENGTH} characters"
                )
        object.__setattr__(self, "argv", argv)

    @property
    def discriminator(self) -> str:
        return "launch"


@dataclass(frozen=True, slots=True)
class LayerAction(BindingAction):
    """Switch to another layer of the same profile (Hypershift-style)."""

    layer_id: str
    mode: str = "hold"

    def __post_init__(self) -> None:
        _require_text(self.layer_id, "layer action.layer_id", identifier=True)
        _require_choice(self.mode, "layer action.mode", LAYER_MODES)

    @property
    def discriminator(self) -> str:
        return "layer"


_BINDING_ACTION_TYPES: Final = (
    KeyAction,
    MacroAction,
    DisableAction,
    MouseButtonAction,
    TextAction,
    LaunchAction,
    LayerAction,
)


@dataclass(frozen=True, slots=True)
class Binding:
    """A physical trigger mapped to one action within a binding layer."""

    id: str
    layer_id: str
    trigger: str
    action: BindingAction

    def __post_init__(self) -> None:
        _require_text(self.id, "binding.id", identifier=True)
        _require_text(self.layer_id, "binding.layer_id", identifier=True)
        require_trigger(self.trigger, "binding.trigger")
        if not isinstance(self.action, _BINDING_ACTION_TYPES):
            raise SchemaValidationError(
                "binding.action must be a supported binding action"
            )


class MacroEvent(ABC):
    """A timed input event that is part of a reusable macro."""

    __slots__ = ()

    @property
    @abstractmethod
    def discriminator(self) -> str:
        """Return the stable JSON discriminator for this implementation."""


@dataclass(frozen=True, slots=True)
class KeyDownEvent(MacroEvent):
    """Press a named key as part of a macro."""

    key: str

    def __post_init__(self) -> None:
        _require_text(self.key, "key-down event.key")

    @property
    def discriminator(self) -> str:
        return "key_down"


@dataclass(frozen=True, slots=True)
class KeyUpEvent(MacroEvent):
    """Release a named key as part of a macro."""

    key: str

    def __post_init__(self) -> None:
        _require_text(self.key, "key-up event.key")

    @property
    def discriminator(self) -> str:
        return "key_up"


@dataclass(frozen=True, slots=True)
class DelayEvent(MacroEvent):
    """Wait for a duration in milliseconds as part of a macro."""

    milliseconds: int

    def __post_init__(self) -> None:
        _require_int(
            self.milliseconds,
            "delay event.milliseconds",
            minimum=0,
            maximum=600_000,
        )

    @property
    def discriminator(self) -> str:
        return "delay"


@dataclass(frozen=True, slots=True)
class MouseDownEvent(MacroEvent):
    """Press a mouse button as part of a macro."""

    button: str

    def __post_init__(self) -> None:
        _require_choice(self.button, "mouse-down event.button", MOUSE_BUTTONS)

    @property
    def discriminator(self) -> str:
        return "mouse_down"


@dataclass(frozen=True, slots=True)
class MouseUpEvent(MacroEvent):
    """Release a mouse button as part of a macro."""

    button: str

    def __post_init__(self) -> None:
        _require_choice(self.button, "mouse-up event.button", MOUSE_BUTTONS)

    @property
    def discriminator(self) -> str:
        return "mouse_up"


_MACRO_EVENT_TYPES: Final = (
    KeyDownEvent,
    KeyUpEvent,
    DelayEvent,
    MouseDownEvent,
    MouseUpEvent,
)


@dataclass(frozen=True, slots=True)
class Macro:
    """A reusable, immutable sequence of key, mouse, and delay events."""

    id: str
    name: str
    events: tuple[MacroEvent, ...]

    def __post_init__(self) -> None:
        _require_text(self.id, "macro.id", identifier=True)
        _require_text(self.name, "macro.name")
        events = _as_immutable_tuple(self.events, MacroEvent, "macro.events")
        if not events:
            raise SchemaValidationError("macro.events must not be empty")
        for index, event in enumerate(events):
            if type(event) not in _MACRO_EVENT_TYPES:
                raise SchemaValidationError(
                    f"macro.events[{index}] must be a supported macro event"
                )
        object.__setattr__(self, "events", events)


@dataclass(frozen=True, slots=True)
class AppRule:
    """Select a named profile when an application identifier is active."""

    id: str
    application: str
    profile_id: str

    def __post_init__(self) -> None:
        _require_text(self.id, "app rule.id", identifier=True)
        _require_text(self.application, "app rule.application")
        _require_text(self.profile_id, "app rule.profile_id", identifier=True)


@dataclass(frozen=True, slots=True)
class Profile:
    """A named profile containing device settings and layer-aware bindings.

    ``devices`` may be empty: device settings are created when first saved.
    """

    id: str
    name: str
    devices: tuple[DeviceSettings, ...]
    layers: tuple[BindingLayer, ...]
    bindings: tuple[Binding, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.id, "profile.id", identifier=True)
        _require_text(self.name, "profile.name")
        devices = _as_immutable_tuple(self.devices, DeviceSettings, "profile.devices")
        layers = _as_immutable_tuple(self.layers, BindingLayer, "profile.layers")
        bindings = _as_immutable_tuple(self.bindings, Binding, "profile.bindings")
        if not layers:
            raise SchemaValidationError("profile.layers must not be empty")
        if sum(layer.is_base for layer in layers) != 1:
            raise SchemaValidationError(
                "profile.layers must contain exactly one base-capable layer"
            )
        _ensure_unique(tuple(device.id for device in devices), "profile.devices")
        _ensure_unique(tuple(layer.id for layer in layers), "profile.layers")
        _ensure_unique(tuple(binding.id for binding in bindings), "profile.bindings")

        associations: set[tuple[str, int]] = set()
        for device in devices:
            association = (device.association.model, device.association.pid)
            if association in associations:
                raise SchemaValidationError(
                    "profile.devices contains duplicate model/PID association "
                    f"{association[0]!r}/{association[1]:#06x}"
                )
            associations.add(association)

        layer_ids = {layer.id for layer in layers}
        assigned_triggers: set[tuple[str, str]] = set()
        for binding in bindings:
            if binding.layer_id not in layer_ids:
                raise SchemaValidationError(
                    f"binding {binding.id!r} references unknown layer "
                    f"{binding.layer_id!r}"
                )
            action = binding.action
            if isinstance(action, LayerAction) and action.layer_id not in layer_ids:
                raise SchemaValidationError(
                    f"binding {binding.id!r} switches to unknown layer "
                    f"{action.layer_id!r}"
                )
            target = (binding.layer_id, binding.trigger)
            if target in assigned_triggers:
                raise SchemaValidationError(
                    "profile.bindings contains duplicate trigger "
                    f"{binding.trigger!r} in layer {binding.layer_id!r}"
                )
            assigned_triggers.add(target)

        object.__setattr__(self, "devices", devices)
        object.__setattr__(self, "layers", layers)
        object.__setattr__(self, "bindings", bindings)


@dataclass(frozen=True, slots=True)
class Config:
    """The complete canonical configuration document (schema version 2)."""

    profiles: tuple[Profile, ...] = ()
    macros: tuple[Macro, ...] = ()
    app_rules: tuple[AppRule, ...] = ()
    schema_version: int = SCHEMA_VERSION
    active_profile_id: str | None = None

    def __post_init__(self) -> None:
        version = _require_int(self.schema_version, "config.schema_version", minimum=0)
        if version != SCHEMA_VERSION:
            raise UnsupportedSchemaVersionError(
                f"config.schema_version {version} is not supported; "
                f"expected {SCHEMA_VERSION}"
            )
        profiles = _as_immutable_tuple(self.profiles, Profile, "config.profiles")
        macros = _as_immutable_tuple(self.macros, Macro, "config.macros")
        app_rules = _as_immutable_tuple(self.app_rules, AppRule, "config.app_rules")
        _ensure_unique(tuple(profile.id for profile in profiles), "config.profiles")
        _ensure_unique(tuple(macro.id for macro in macros), "config.macros")
        _ensure_unique(tuple(rule.id for rule in app_rules), "config.app_rules")

        profile_names: set[str] = set()
        for profile in profiles:
            if profile.name in profile_names:
                raise SchemaValidationError(
                    f"config.profiles contains duplicate profile name {profile.name!r}"
                )
            profile_names.add(profile.name)

        profile_ids = {profile.id for profile in profiles}
        macro_ids = {macro.id for macro in macros}
        for profile in profiles:
            for binding in profile.bindings:
                if isinstance(binding.action, MacroAction):
                    macro_id = binding.action.macro_id
                    if macro_id not in macro_ids:
                        raise SchemaValidationError(
                            f"binding {binding.id!r} references unknown macro "
                            f"{macro_id!r}"
                        )
        for rule in app_rules:
            if rule.profile_id not in profile_ids:
                raise SchemaValidationError(
                    f"app rule {rule.id!r} references unknown profile "
                    f"{rule.profile_id!r}"
                )
        if self.active_profile_id is not None:
            _require_text(
                self.active_profile_id,
                "config.active_profile_id",
                identifier=True,
            )
            if self.active_profile_id not in profile_ids:
                raise SchemaValidationError(
                    "config.active_profile_id references unknown profile "
                    f"{self.active_profile_id!r}"
                )

        object.__setattr__(self, "profiles", profiles)
        object.__setattr__(self, "macros", macros)
        object.__setattr__(self, "app_rules", app_rules)


def _encode_color(color: RgbColor) -> JsonObject:
    return {
        "blue": color.blue,
        "green": color.green,
        "red": color.red,
    }


def _encode_optional_color(color: RgbColor | None) -> JsonObject | None:
    return None if color is None else _encode_color(color)


def _encode_lighting(effect: LightingEffect | None) -> JsonObject | None:
    if effect is None:
        return None
    if isinstance(effect, HardwareLightingEffect):
        return {
            "color": _encode_optional_color(effect.color),
            "direction": effect.direction,
            "effect": effect.effect,
            "secondary_color": _encode_optional_color(effect.secondary_color),
            "speed": effect.speed,
            "type": effect.discriminator,
        }
    if isinstance(effect, PerKeyLightingEffect):
        return {
            "background": _encode_optional_color(effect.background),
            "cells": [
                {"col": cell.col, "color": _encode_color(cell.color), "row": cell.row}
                for cell in effect.cells
            ],
            "type": effect.discriminator,
        }
    raise SchemaValidationError("unsupported lighting effect implementation")


def _encode_device(device: DeviceSettings) -> JsonObject:
    return {
        "association": {
            "model": device.association.model,
            "pid": device.association.pid,
        },
        "brightness": device.brightness,
        "id": device.id,
        "lighting": _encode_lighting(device.lighting),
        "performance": {
            "dpi": device.performance.dpi,
            "idle_timeout_seconds": device.performance.idle_timeout_seconds,
            "polling_rate_hz": device.performance.polling_rate_hz,
        },
    }


def _encode_layer(layer: BindingLayer) -> JsonObject:
    return {
        "id": layer.id,
        "is_base": layer.is_base,
        "name": layer.name,
    }


def _encode_action(action: BindingAction) -> JsonObject:
    if isinstance(action, KeyAction):
        return {"keys": list(action.keys), "type": action.discriminator}
    if isinstance(action, MacroAction):
        return {
            "macro_id": action.macro_id,
            "mode": action.mode,
            "type": action.discriminator,
        }
    if isinstance(action, DisableAction):
        return {"type": action.discriminator}
    if isinstance(action, MouseButtonAction):
        return {"button": action.button, "type": action.discriminator}
    if isinstance(action, TextAction):
        return {"text": action.text, "type": action.discriminator}
    if isinstance(action, LaunchAction):
        return {"argv": list(action.argv), "type": action.discriminator}
    if isinstance(action, LayerAction):
        return {
            "layer_id": action.layer_id,
            "mode": action.mode,
            "type": action.discriminator,
        }
    raise SchemaValidationError("unsupported binding action implementation")


def _encode_binding(binding: Binding) -> JsonObject:
    return {
        "action": _encode_action(binding.action),
        "id": binding.id,
        "layer_id": binding.layer_id,
        "trigger": binding.trigger,
    }


def _encode_event(event: MacroEvent) -> JsonObject:
    if isinstance(event, (KeyDownEvent, KeyUpEvent)):
        return {"key": event.key, "type": event.discriminator}
    if isinstance(event, DelayEvent):
        return {"milliseconds": event.milliseconds, "type": event.discriminator}
    if isinstance(event, (MouseDownEvent, MouseUpEvent)):
        return {"button": event.button, "type": event.discriminator}
    raise SchemaValidationError("unsupported macro event implementation")


def _encode_macro(macro: Macro) -> JsonObject:
    return {
        "events": [_encode_event(event) for event in macro.events],
        "id": macro.id,
        "name": macro.name,
    }


def _encode_profile(profile: Profile) -> JsonObject:
    return {
        "bindings": [_encode_binding(binding) for binding in profile.bindings],
        "devices": [_encode_device(device) for device in profile.devices],
        "id": profile.id,
        "layers": [_encode_layer(layer) for layer in profile.layers],
        "name": profile.name,
    }


def _encode_app_rule(rule: AppRule) -> JsonObject:
    return {
        "application": rule.application,
        "id": rule.id,
        "profile_id": rule.profile_id,
    }


def config_to_document(config: Config) -> JsonObject:
    """Encode a :class:`Config` as a fresh JSON-primitive document."""

    if not isinstance(config, Config):
        raise SchemaValidationError("config must be a Config")
    return {
        "active_profile_id": config.active_profile_id,
        "app_rules": [_encode_app_rule(rule) for rule in config.app_rules],
        "macros": [_encode_macro(macro) for macro in config.macros],
        "profiles": [_encode_profile(profile) for profile in config.profiles],
        "schema_version": config.schema_version,
    }


def profile_to_document(profile: Profile) -> JsonObject:
    """Encode one :class:`Profile` exactly as it appears inside a config document."""

    if not isinstance(profile, Profile):
        raise SchemaValidationError("profile must be a Profile")
    return _encode_profile(profile)


def layer_to_document(layer: BindingLayer) -> JsonObject:
    """Encode one :class:`BindingLayer` as a fresh JSON object."""

    if not isinstance(layer, BindingLayer):
        raise SchemaValidationError("layer must be a BindingLayer")
    return _encode_layer(layer)


def binding_to_document(binding: Binding) -> JsonObject:
    """Encode one :class:`Binding` as a fresh JSON object."""

    if not isinstance(binding, Binding):
        raise SchemaValidationError("binding must be a Binding")
    return _encode_binding(binding)


def binding_action_to_document(action: BindingAction) -> JsonObject:
    """Encode one binding action with its ``type`` discriminator."""

    return _encode_action(action)


def macro_to_document(macro: Macro) -> JsonObject:
    """Encode one :class:`Macro` as a fresh JSON object."""

    if not isinstance(macro, Macro):
        raise SchemaValidationError("macro must be a Macro")
    return _encode_macro(macro)


def lighting_to_document(effect: LightingEffect | None) -> JsonObject | None:
    """Encode a lighting effect (or ``None``) with its ``type`` discriminator."""

    return _encode_lighting(effect)


def serialize_config(config: Config) -> str:
    """Return a deterministic, compact JSON representation of ``config``."""

    return json.dumps(
        config_to_document(config),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _decode_color(value: object, path: str) -> RgbColor:
    document = _as_object(value, path)
    _require_exact_keys(document, path, frozenset({"red", "green", "blue"}))
    return RgbColor(
        red=_require_int(document["red"], f"{path}.red", minimum=0, maximum=255),
        green=_require_int(
            document["green"],
            f"{path}.green",
            minimum=0,
            maximum=255,
        ),
        blue=_require_int(document["blue"], f"{path}.blue", minimum=0, maximum=255),
    )


def _decode_optional_color(value: object, path: str) -> RgbColor | None:
    return None if value is None else _decode_color(value, path)


def _decode_led_cell(value: object, path: str) -> LedCell:
    document = _as_object(value, path)
    _require_exact_keys(document, path, frozenset({"row", "col", "color"}))
    return LedCell(
        row=_require_int(
            document["row"],
            f"{path}.row",
            minimum=0,
            maximum=LED_MATRIX_MAX_ROWS - 1,
        ),
        col=_require_int(
            document["col"],
            f"{path}.col",
            minimum=0,
            maximum=LED_MATRIX_MAX_COLUMNS - 1,
        ),
        color=_decode_color(document["color"], f"{path}.color"),
    )


def _decode_lighting(value: object, path: str) -> LightingEffect | None:
    if value is None:
        return None
    document = _as_object(value, path)
    discriminator = _require_discriminator(document, path)
    if discriminator == "hardware":
        _require_exact_keys(
            document,
            path,
            frozenset(
                {"type", "effect", "color", "secondary_color", "speed", "direction"}
            ),
        )
        return HardwareLightingEffect(
            effect=_require_choice(
                document["effect"],
                f"{path}.effect",
                HARDWARE_EFFECT_IDS,
            ),
            color=_decode_optional_color(document["color"], f"{path}.color"),
            secondary_color=_decode_optional_color(
                document["secondary_color"],
                f"{path}.secondary_color",
            ),
            speed=_require_optional_int(
                document["speed"],
                f"{path}.speed",
                minimum=1,
                maximum=255,
            ),
            direction=(
                None
                if document["direction"] is None
                else _require_choice(
                    document["direction"],
                    f"{path}.direction",
                    LIGHTING_DIRECTIONS,
                )
            ),
        )
    if discriminator == "per_key":
        _require_exact_keys(document, path, frozenset({"type", "background", "cells"}))
        cells = _as_array(document["cells"], f"{path}.cells")
        if len(cells) > MAX_LED_CELLS:
            raise SchemaValidationError(
                f"{path}.cells must contain at most {MAX_LED_CELLS} cells"
            )
        return PerKeyLightingEffect(
            background=_decode_optional_color(
                document["background"],
                f"{path}.background",
            ),
            cells=tuple(
                _decode_led_cell(cell, f"{path}.cells[{index}]")
                for index, cell in enumerate(cells)
            ),
        )
    raise UnknownDiscriminatorError(
        f"{path}.type has unknown discriminator {discriminator!r}"
    )


def _decode_device(value: object, path: str) -> DeviceSettings:
    document = _as_object(value, path)
    _require_exact_keys(
        document,
        path,
        frozenset({"id", "association", "performance", "lighting", "brightness"}),
    )
    association_document = _as_object(document["association"], f"{path}.association")
    _require_exact_keys(
        association_document,
        f"{path}.association",
        frozenset({"model", "pid"}),
    )
    performance_document = _as_object(document["performance"], f"{path}.performance")
    _require_exact_keys(
        performance_document,
        f"{path}.performance",
        frozenset({"dpi", "polling_rate_hz", "idle_timeout_seconds"}),
    )
    return DeviceSettings(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        association=DeviceAssociation(
            model=_require_text(
                association_document["model"],
                f"{path}.association.model",
            ),
            pid=_require_int(
                association_document["pid"],
                f"{path}.association.pid",
                minimum=0,
                maximum=0xFFFF,
            ),
        ),
        performance=PerformanceSettings(
            dpi=_require_optional_int(
                performance_document["dpi"],
                f"{path}.performance.dpi",
                minimum=100,
                maximum=30_000,
            ),
            polling_rate_hz=_require_optional_int(
                performance_document["polling_rate_hz"],
                f"{path}.performance.polling_rate_hz",
                minimum=125,
                maximum=8_000,
            ),
            idle_timeout_seconds=_require_optional_int(
                performance_document["idle_timeout_seconds"],
                f"{path}.performance.idle_timeout_seconds",
                minimum=1,
                maximum=86_400,
            ),
        ),
        lighting=_decode_lighting(document["lighting"], f"{path}.lighting"),
        brightness=_require_optional_int(
            document["brightness"],
            f"{path}.brightness",
            minimum=0,
            maximum=100,
        ),
    )


def _decode_layer(value: object, path: str) -> BindingLayer:
    document = _as_object(value, path)
    _require_exact_keys(document, path, frozenset({"id", "name", "is_base"}))
    return BindingLayer(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        name=_require_text(document["name"], f"{path}.name"),
        is_base=_require_bool(document["is_base"], f"{path}.is_base"),
    )


def _decode_text_list(value: object, path: str) -> tuple[str, ...]:
    items = _as_array(value, path)
    return tuple(
        _require_text(item, f"{path}[{index}]") for index, item in enumerate(items)
    )


def _decode_action(value: object, path: str) -> BindingAction:
    document = _as_object(value, path)
    discriminator = _require_discriminator(document, path)
    if discriminator == "key":
        _require_exact_keys(document, path, frozenset({"type", "keys"}))
        return KeyAction(keys=_decode_text_list(document["keys"], f"{path}.keys"))
    if discriminator == "macro":
        _require_exact_keys(document, path, frozenset({"type", "macro_id", "mode"}))
        return MacroAction(
            macro_id=_require_text(
                document["macro_id"],
                f"{path}.macro_id",
                identifier=True,
            ),
            mode=_require_choice(document["mode"], f"{path}.mode", MACRO_MODES),
        )
    if discriminator == "disable":
        _require_exact_keys(document, path, frozenset({"type"}))
        return DisableAction()
    if discriminator == "mouse_button":
        _require_exact_keys(document, path, frozenset({"type", "button"}))
        return MouseButtonAction(
            button=_require_choice(document["button"], f"{path}.button", MOUSE_BUTTONS)
        )
    if discriminator == "text":
        _require_exact_keys(document, path, frozenset({"type", "text"}))
        if type(document["text"]) is not str:
            raise SchemaValidationError(f"{path}.text must be a string")
        return TextAction(text=document["text"])
    if discriminator == "launch":
        _require_exact_keys(document, path, frozenset({"type", "argv"}))
        return LaunchAction(argv=_decode_text_list(document["argv"], f"{path}.argv"))
    if discriminator == "layer":
        _require_exact_keys(document, path, frozenset({"type", "layer_id", "mode"}))
        return LayerAction(
            layer_id=_require_text(
                document["layer_id"],
                f"{path}.layer_id",
                identifier=True,
            ),
            mode=_require_choice(document["mode"], f"{path}.mode", LAYER_MODES),
        )
    raise UnknownDiscriminatorError(
        f"{path}.type has unknown discriminator {discriminator!r}"
    )


def _decode_binding(value: object, path: str) -> Binding:
    document = _as_object(value, path)
    _require_exact_keys(
        document,
        path,
        frozenset({"id", "layer_id", "trigger", "action"}),
    )
    return Binding(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        layer_id=_require_text(
            document["layer_id"],
            f"{path}.layer_id",
            identifier=True,
        ),
        trigger=require_trigger(document["trigger"], f"{path}.trigger"),
        action=_decode_action(document["action"], f"{path}.action"),
    )


def _decode_event(value: object, path: str) -> MacroEvent:
    document = _as_object(value, path)
    discriminator = _require_discriminator(document, path)
    if discriminator == "key_down":
        _require_exact_keys(document, path, frozenset({"type", "key"}))
        return KeyDownEvent(key=_require_text(document["key"], f"{path}.key"))
    if discriminator == "key_up":
        _require_exact_keys(document, path, frozenset({"type", "key"}))
        return KeyUpEvent(key=_require_text(document["key"], f"{path}.key"))
    if discriminator == "delay":
        _require_exact_keys(document, path, frozenset({"type", "milliseconds"}))
        return DelayEvent(
            milliseconds=_require_int(
                document["milliseconds"],
                f"{path}.milliseconds",
                minimum=0,
                maximum=600_000,
            )
        )
    if discriminator == "mouse_down":
        _require_exact_keys(document, path, frozenset({"type", "button"}))
        return MouseDownEvent(
            button=_require_choice(document["button"], f"{path}.button", MOUSE_BUTTONS)
        )
    if discriminator == "mouse_up":
        _require_exact_keys(document, path, frozenset({"type", "button"}))
        return MouseUpEvent(
            button=_require_choice(document["button"], f"{path}.button", MOUSE_BUTTONS)
        )
    raise UnknownDiscriminatorError(
        f"{path}.type has unknown discriminator {discriminator!r}"
    )


def _decode_macro(value: object, path: str) -> Macro:
    document = _as_object(value, path)
    _require_exact_keys(document, path, frozenset({"id", "name", "events"}))
    events = _as_array(document["events"], f"{path}.events")
    return Macro(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        name=_require_text(document["name"], f"{path}.name"),
        events=tuple(
            _decode_event(event, f"{path}.events[{index}]")
            for index, event in enumerate(events)
        ),
    )


def _decode_profile(value: object, path: str) -> Profile:
    document = _as_object(value, path)
    _require_exact_keys(
        document,
        path,
        frozenset({"id", "name", "devices", "layers", "bindings"}),
    )
    devices = _as_array(document["devices"], f"{path}.devices")
    layers = _as_array(document["layers"], f"{path}.layers")
    bindings = _as_array(document["bindings"], f"{path}.bindings")
    return Profile(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        name=_require_text(document["name"], f"{path}.name"),
        devices=tuple(
            _decode_device(device, f"{path}.devices[{index}]")
            for index, device in enumerate(devices)
        ),
        layers=tuple(
            _decode_layer(layer, f"{path}.layers[{index}]")
            for index, layer in enumerate(layers)
        ),
        bindings=tuple(
            _decode_binding(binding, f"{path}.bindings[{index}]")
            for index, binding in enumerate(bindings)
        ),
    )


def _decode_app_rule(value: object, path: str) -> AppRule:
    document = _as_object(value, path)
    _require_exact_keys(
        document,
        path,
        frozenset({"id", "application", "profile_id"}),
    )
    return AppRule(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        application=_require_text(document["application"], f"{path}.application"),
        profile_id=_require_text(
            document["profile_id"],
            f"{path}.profile_id",
            identifier=True,
        ),
    )


def _decode_current_document(document: Mapping[str, object]) -> Config:
    _require_exact_keys(
        document,
        "configuration",
        frozenset(
            {"schema_version", "profiles", "macros", "app_rules", "active_profile_id"}
        ),
    )
    version = _require_int(
        document["schema_version"],
        "configuration.schema_version",
        minimum=0,
    )
    if version != SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"configuration.schema_version {version} is not supported; "
            f"expected {SCHEMA_VERSION}"
        )
    profiles = _as_array(document["profiles"], "configuration.profiles")
    macros = _as_array(document["macros"], "configuration.macros")
    app_rules = _as_array(document["app_rules"], "configuration.app_rules")
    active_profile_id = document["active_profile_id"]
    return Config(
        profiles=tuple(
            _decode_profile(profile, f"configuration.profiles[{index}]")
            for index, profile in enumerate(profiles)
        ),
        macros=tuple(
            _decode_macro(macro, f"configuration.macros[{index}]")
            for index, macro in enumerate(macros)
        ),
        app_rules=tuple(
            _decode_app_rule(rule, f"configuration.app_rules[{index}]")
            for index, rule in enumerate(app_rules)
        ),
        schema_version=version,
        active_profile_id=(
            None
            if active_profile_id is None
            else _require_text(
                active_profile_id,
                "configuration.active_profile_id",
                identifier=True,
            )
        ),
    )


def parse_profile(document: object, path: str = "profile") -> Profile:
    """Strictly decode one current-version profile object."""

    return _decode_profile(document, path)


def parse_macro(document: object, path: str = "macro") -> Macro:
    """Strictly decode one current-version macro object."""

    return _decode_macro(document, path)


def parse_binding_action(document: object, path: str = "action") -> BindingAction:
    """Strictly decode one current-version binding action object."""

    return _decode_action(document, path)


def parse_lighting(document: object, path: str = "lighting") -> LightingEffect | None:
    """Strictly decode one current-version lighting effect object (or ``None``)."""

    return _decode_lighting(document, path)


def _copy_json_value(value: object, path: str) -> JsonValue:
    """Deep-copy and validate a JSON-only value without mutating its source."""

    if value is None or type(value) in {bool, int, str}:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise SchemaValidationError(f"{path} contains a non-finite JSON number")
        return value
    if isinstance(value, Mapping):
        copied: JsonObject = {}
        for key, item in value.items():
            if type(key) is not str:
                raise SchemaValidationError(f"{path} has a non-string key")
            copied[key] = _copy_json_value(item, f"{path}.{key}")
        return copied
    if isinstance(value, list):
        return [
            _copy_json_value(item, f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    raise SchemaValidationError(f"{path} contains a value that is not JSON")


def _migrate_v0_to_v1(document: JsonObject) -> JsonObject:
    """Rename v0's ``application_rules`` collection without mutating ``document``."""

    _require_exact_keys(
        document,
        "v0 configuration",
        frozenset(
            {
                "schema_version",
                "profiles",
                "macros",
                "application_rules",
            }
        ),
    )
    return {
        "app_rules": _copy_json_value(
            document["application_rules"],
            "v0 configuration.application_rules",
        ),
        "macros": _copy_json_value(document["macros"], "v0 configuration.macros"),
        "profiles": _copy_json_value(
            document["profiles"],
            "v0 configuration.profiles",
        ),
        "schema_version": 1,
    }


def _json_object(value: object, path: str) -> JsonObject:
    if not isinstance(value, dict):
        raise SchemaValidationError(f"{path} must be an object")
    return value


def _json_array(value: object, path: str) -> list[JsonValue]:
    if not isinstance(value, list):
        raise SchemaValidationError(f"{path} must be an array")
    return value


_V1_LIGHTING_KEYS: Final = frozenset({"type", "effect", "color", "speed", "direction"})
_V1_ACTION_TYPES: Final = frozenset({"key", "macro"})
_V1_EVENT_TYPES: Final = frozenset({"key_down", "key_up", "delay"})


def _migrate_v1_lighting(lighting: JsonObject, path: str) -> None:
    discriminator = _require_discriminator(lighting, path)
    if discriminator != "hardware":
        raise UnknownDiscriminatorError(
            f"{path}.type has unknown discriminator {discriminator!r}"
        )
    _require_exact_keys(lighting, path, _V1_LIGHTING_KEYS)
    effect = _require_text(lighting["effect"], f"{path}.effect")
    if effect not in HARDWARE_EFFECT_IDS:
        raise MigrationError(
            f"{path}.effect {effect!r} cannot be migrated: schema version 2 "
            "accepts only known OpenRazer effects; choose a supported effect"
        )
    direction = lighting["direction"]
    if direction is not None:
        direction = _require_text(direction, f"{path}.direction")
        if direction not in LIGHTING_DIRECTIONS:
            raise MigrationError(
                f"{path}.direction {direction!r} cannot be migrated: schema "
                "version 2 accepts only 'left' or 'right'"
            )
    lighting["secondary_color"] = None


def _migrate_v1_binding(binding: JsonObject, path: str) -> None:
    _require_exact_keys(binding, path, frozenset({"id", "layer_id", "trigger", "action"}))
    trigger = _require_text(binding["trigger"], f"{path}.trigger")
    if not TRIGGER_RE.fullmatch(trigger):
        raise MigrationError(
            f"{path}.trigger {trigger!r} cannot be migrated: schema version 2 "
            "triggers must name the input device as '<vid>:<pid>/<KEY_NAME>' "
            "(for example '1532:028d/KEY_F1'); the device cannot be inferred, "
            "so recreate this binding"
        )
    action = _json_object(binding["action"], f"{path}.action")
    discriminator = _require_discriminator(action, f"{path}.action")
    if discriminator not in _V1_ACTION_TYPES:
        raise UnknownDiscriminatorError(
            f"{path}.action.type has unknown discriminator {discriminator!r}"
        )
    if discriminator == "macro":
        _require_exact_keys(action, f"{path}.action", frozenset({"type", "macro_id"}))
        action["mode"] = "once"


def _migrate_v1_to_v2(document: JsonObject) -> JsonObject:
    """Add v2's explicit defaults to a v1 document without mutating ``document``.

    v1 accepted any trigger text, effect name, and direction text; values that
    cannot be represented in v2 fail with :class:`MigrationError` instead of
    being guessed.
    """

    _require_exact_keys(
        document,
        "v1 configuration",
        frozenset({"schema_version", "profiles", "macros", "app_rules"}),
    )
    migrated = _json_object(
        _copy_json_value(document, "v1 configuration"),
        "v1 configuration",
    )
    profiles = _json_array(migrated["profiles"], "v1 configuration.profiles")
    for profile_index, profile_value in enumerate(profiles):
        profile_path = f"v1 configuration.profiles[{profile_index}]"
        profile = _json_object(profile_value, profile_path)
        _require_exact_keys(
            profile,
            profile_path,
            frozenset({"id", "name", "devices", "layers", "bindings"}),
        )
        devices = _json_array(profile["devices"], f"{profile_path}.devices")
        for device_index, device_value in enumerate(devices):
            device_path = f"{profile_path}.devices[{device_index}]"
            device = _json_object(device_value, device_path)
            _require_exact_keys(
                device,
                device_path,
                frozenset({"id", "association", "performance", "lighting"}),
            )
            if device["lighting"] is not None:
                _migrate_v1_lighting(
                    _json_object(device["lighting"], f"{device_path}.lighting"),
                    f"{device_path}.lighting",
                )
            device["brightness"] = None
        bindings = _json_array(profile["bindings"], f"{profile_path}.bindings")
        for binding_index, binding_value in enumerate(bindings):
            binding_path = f"{profile_path}.bindings[{binding_index}]"
            _migrate_v1_binding(_json_object(binding_value, binding_path), binding_path)
    macros = _json_array(migrated["macros"], "v1 configuration.macros")
    for macro_index, macro_value in enumerate(macros):
        macro_path = f"v1 configuration.macros[{macro_index}]"
        macro = _json_object(macro_value, macro_path)
        _require_exact_keys(macro, macro_path, frozenset({"id", "name", "events"}))
        events = _json_array(macro["events"], f"{macro_path}.events")
        for event_index, event_value in enumerate(events):
            event_path = f"{macro_path}.events[{event_index}]"
            event = _json_object(event_value, event_path)
            discriminator = _require_discriminator(event, event_path)
            if discriminator not in _V1_EVENT_TYPES:
                raise UnknownDiscriminatorError(
                    f"{event_path}.type has unknown discriminator {discriminator!r}"
                )
    migrated["active_profile_id"] = None
    migrated["schema_version"] = 2
    return migrated


MIGRATIONS: Final[Mapping[int, Callable[[JsonObject], JsonObject]]] = MappingProxyType(
    {0: _migrate_v0_to_v1, 1: _migrate_v1_to_v2}
)


def migrate_document(document: Mapping[str, object]) -> JsonObject:
    """Return a new current-version document from one supported historical version.

    The supplied mapping and all nested JSON values are never mutated.
    """

    copied = _copy_json_value(document, "configuration")
    if not isinstance(copied, dict):
        raise SchemaValidationError("configuration must be an object")
    if "schema_version" not in copied:
        raise SchemaValidationError("configuration is missing required key: schema_version")
    version = _require_int(
        copied["schema_version"],
        "configuration.schema_version",
        minimum=0,
    )
    if version > SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"configuration.schema_version {version} is newer than supported "
            f"version {SCHEMA_VERSION}"
        )

    current = copied
    while version != SCHEMA_VERSION:
        migration = MIGRATIONS.get(version)
        if migration is None:
            raise UnsupportedSchemaVersionError(
                f"configuration.schema_version {version} has no supported migration"
            )
        migrated = migration(current)
        next_version = _require_int(
            migrated.get("schema_version"),
            "migrated configuration.schema_version",
            minimum=0,
        )
        if next_version != version + 1:
            raise MigrationError(
                f"migration from version {version} produced version {next_version}"
            )
        current = migrated
        version = next_version
    return current


def parse_document(document: Mapping[str, object]) -> Config:
    """Migrate then strictly decode a JSON-primitive document into a Config."""

    return _decode_current_document(migrate_document(document))


def load_json_text(payload: str, path: str = "configuration") -> object:
    """Strictly parse JSON text: no duplicate keys, no NaN/Infinity constants."""

    if not isinstance(payload, str):
        raise SchemaValidationError(f"{path} payload must be a string")

    def reject_constant(value: str) -> object:
        raise SchemaValidationError(
            f"{path} contains unsupported JSON constant {value!r}"
        )

    def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise SchemaValidationError(
                    f"{path} contains duplicate JSON object key {key!r}"
                )
            result[key] = value
        return result

    try:
        return json.loads(
            payload,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_constant,
        )
    except ConfigError:
        raise
    except (ValueError, RecursionError) as exc:
        raise SchemaValidationError(
            f"{path} is not valid JSON or exceeds decoder limits"
        ) from exc


def deserialize_config(payload: str) -> Config:
    """Strictly parse and migrate a JSON string into a canonical ``Config``."""

    document = load_json_text(payload, "configuration")
    if not isinstance(document, dict):
        raise SchemaValidationError("configuration must be a JSON object")
    try:
        return parse_document(document)
    except RecursionError as exc:
        raise SchemaValidationError(
            "configuration is not valid JSON or exceeds decoder limits"
        ) from exc


def serialize_profile_document(profile: Profile, macros: tuple[Macro, ...]) -> str:
    """Return a portable ``.osprofile`` JSON document for ``profile``.

    ``macros`` must contain exactly the macros the profile's bindings reference.
    """

    if not isinstance(profile, Profile):
        raise SchemaValidationError("profile must be a Profile")
    macros = _as_immutable_tuple(macros, Macro, "profile document.macros")
    _validate_profile_document_macros(profile, macros, "profile document")
    return json.dumps(
        {
            "format": OSPROFILE_FORMAT,
            "macros": [_encode_macro(macro) for macro in macros],
            "profile": _encode_profile(profile),
            "version": OSPROFILE_VERSION,
        },
        allow_nan=False,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )


def deserialize_profile_document(payload: str) -> tuple[Profile, tuple[Macro, ...]]:
    """Strictly parse a ``.osprofile`` document into its profile and macros."""

    if not isinstance(payload, str):
        raise SchemaValidationError("profile document must be a string")
    if len(payload) > MAX_PROFILE_DOCUMENT_LENGTH:
        raise SchemaValidationError(
            f"profile document must be at most {MAX_PROFILE_DOCUMENT_LENGTH} characters"
        )
    path = "profile document"
    document = _as_object(load_json_text(payload, path), path)
    _require_exact_keys(
        document, path, frozenset({"format", "version", "profile", "macros"})
    )
    if document["format"] != OSPROFILE_FORMAT:
        raise SchemaValidationError(f"{path}.format must be {OSPROFILE_FORMAT!r}")
    version = _require_int(document["version"], f"{path}.version", minimum=0)
    if version != OSPROFILE_VERSION:
        raise UnsupportedSchemaVersionError(
            f"{path}.version {version} is not supported; expected {OSPROFILE_VERSION}"
        )
    macro_documents = _as_array(document["macros"], f"{path}.macros")
    try:
        profile = _decode_profile(document["profile"], f"{path}.profile")
        macros = tuple(
            _decode_macro(macro, f"{path}.macros[{index}]")
            for index, macro in enumerate(macro_documents)
        )
    except RecursionError as exc:
        raise SchemaValidationError(f"{path} exceeds decoder limits") from exc
    _validate_profile_document_macros(profile, macros, path)
    return profile, macros


def _validate_profile_document_macros(
    profile: Profile,
    macros: tuple[Macro, ...],
    path: str,
) -> None:
    _ensure_unique(tuple(macro.id for macro in macros), f"{path}.macros")
    included = {macro.id for macro in macros}
    for binding in profile.bindings:
        if isinstance(binding.action, MacroAction) and (
            binding.action.macro_id not in included
        ):
            raise SchemaValidationError(
                f"{path}: binding {binding.id!r} references macro "
                f"{binding.action.macro_id!r}, which the document does not include"
            )


__all__ = [
    "HARDWARE_EFFECT_IDS",
    "LAYER_MODES",
    "LED_MATRIX_MAX_COLUMNS",
    "LED_MATRIX_MAX_ROWS",
    "LIGHTING_DIRECTIONS",
    "MACRO_MODES",
    "MAX_LAUNCH_ARGUMENTS",
    "MAX_LAUNCH_ARGUMENT_LENGTH",
    "MAX_LED_CELLS",
    "MAX_PROFILE_DOCUMENT_LENGTH",
    "MAX_TEXT_ACTION_LENGTH",
    "MOUSE_BUTTONS",
    "OSPROFILE_FORMAT",
    "OSPROFILE_VERSION",
    "SCHEMA_VERSION",
    "TRIGGER_RE",
    "AppRule",
    "Binding",
    "BindingAction",
    "BindingLayer",
    "Config",
    "ConfigError",
    "DelayEvent",
    "DeviceAssociation",
    "DeviceSettings",
    "DisableAction",
    "HardwareLightingEffect",
    "KeyAction",
    "KeyDownEvent",
    "KeyUpEvent",
    "LaunchAction",
    "LayerAction",
    "LedCell",
    "LightingEffect",
    "MIGRATIONS",
    "Macro",
    "MacroAction",
    "MacroEvent",
    "MigrationError",
    "MouseButtonAction",
    "MouseDownEvent",
    "MouseUpEvent",
    "PerKeyLightingEffect",
    "PerformanceSettings",
    "Profile",
    "RgbColor",
    "SchemaValidationError",
    "TextAction",
    "UnknownDiscriminatorError",
    "UnsupportedSchemaVersionError",
    "binding_action_to_document",
    "binding_to_document",
    "config_to_document",
    "deserialize_config",
    "deserialize_profile_document",
    "layer_to_document",
    "lighting_to_document",
    "load_json_text",
    "macro_to_document",
    "migrate_document",
    "parse_binding_action",
    "parse_document",
    "parse_lighting",
    "parse_macro",
    "parse_profile",
    "profile_to_document",
    "require_trigger",
    "serialize_config",
    "serialize_profile_document",
]
