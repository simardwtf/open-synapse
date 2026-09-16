"""The strict, versioned canonical configuration schema.

The schema deliberately contains only immutable data.  It describes intent;
hardware access belongs to the OpenRazer transport layer.
"""

from __future__ import annotations

import json
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, TypeAlias

SCHEMA_VERSION: Final = 1

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]

_IDENTIFIER_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


class ConfigError(ValueError):
    """Base class for canonical configuration failures."""


class SchemaValidationError(ConfigError):
    """The document or a schema object violates the v1 contract."""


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

    def __post_init__(self) -> None:
        _require_text(self.effect, "hardware lighting effect.effect")
        if self.color is not None and not isinstance(self.color, RgbColor):
            raise SchemaValidationError(
                "hardware lighting effect.color must be an RgbColor or null"
            )
        _require_optional_int(
            self.speed,
            "hardware lighting effect.speed",
            minimum=1,
            maximum=255,
        )
        if self.direction is not None:
            _require_text(
                self.direction,
                "hardware lighting effect.direction",
            )

    @property
    def discriminator(self) -> str:
        return "hardware"


@dataclass(frozen=True, slots=True)
class DeviceSettings:
    """Per-profile settings for one model/PID association."""

    id: str
    association: DeviceAssociation
    performance: PerformanceSettings = field(default_factory=PerformanceSettings)
    lighting: LightingEffect | None = None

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
            HardwareLightingEffect,
        ):
            raise SchemaValidationError(
                "device settings.lighting must be a hardware lighting effect or null"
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

    def __post_init__(self) -> None:
        _require_text(self.macro_id, "macro action.macro_id", identifier=True)

    @property
    def discriminator(self) -> str:
        return "macro"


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
        _require_text(self.trigger, "binding.trigger")
        if not isinstance(self.action, (KeyAction, MacroAction)):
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
class Macro:
    """A reusable, immutable sequence of key and delay events."""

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
            if type(event) not in (KeyDownEvent, KeyUpEvent, DelayEvent):
                raise SchemaValidationError(
                    f"macro.events[{index}] must be a supported v1 macro event"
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
    """A named profile containing device settings and layer-aware bindings."""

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
        if not devices:
            raise SchemaValidationError("profile.devices must not be empty")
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
    """The complete v1 canonical configuration document."""

    profiles: tuple[Profile, ...] = ()
    macros: tuple[Macro, ...] = ()
    app_rules: tuple[AppRule, ...] = ()
    schema_version: int = SCHEMA_VERSION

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

        object.__setattr__(self, "profiles", profiles)
        object.__setattr__(self, "macros", macros)
        object.__setattr__(self, "app_rules", app_rules)


def _encode_color(color: RgbColor) -> JsonObject:
    return {
        "blue": color.blue,
        "green": color.green,
        "red": color.red,
    }


def _encode_lighting(effect: LightingEffect | None) -> JsonObject | None:
    if effect is None:
        return None
    if isinstance(effect, HardwareLightingEffect):
        return {
            "color": None if effect.color is None else _encode_color(effect.color),
            "direction": effect.direction,
            "effect": effect.effect,
            "speed": effect.speed,
            "type": effect.discriminator,
        }
    raise SchemaValidationError("unsupported lighting effect implementation")


def _encode_device(device: DeviceSettings) -> JsonObject:
    return {
        "association": {
            "model": device.association.model,
            "pid": device.association.pid,
        },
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
        return {
            "keys": list(action.keys),
            "type": action.discriminator,
        }
    if isinstance(action, MacroAction):
        return {
            "macro_id": action.macro_id,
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
    if isinstance(event, KeyDownEvent):
        return {"key": event.key, "type": event.discriminator}
    if isinstance(event, KeyUpEvent):
        return {"key": event.key, "type": event.discriminator}
    if isinstance(event, DelayEvent):
        return {"milliseconds": event.milliseconds, "type": event.discriminator}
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
        "app_rules": [_encode_app_rule(rule) for rule in config.app_rules],
        "macros": [_encode_macro(macro) for macro in config.macros],
        "profiles": [_encode_profile(profile) for profile in config.profiles],
        "schema_version": config.schema_version,
    }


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


def _decode_lighting(value: object, path: str) -> LightingEffect | None:
    if value is None:
        return None
    document = _as_object(value, path)
    if "type" not in document:
        raise SchemaValidationError(f"{path} is missing required key: type")
    discriminator = _require_text(document["type"], f"{path}.type")
    if discriminator != "hardware":
        raise UnknownDiscriminatorError(
            f"{path}.type has unknown discriminator {discriminator!r}"
        )
    _require_exact_keys(
        document,
        path,
        frozenset({"type", "effect", "color", "speed", "direction"}),
    )
    color = None
    if document["color"] is not None:
        color = _decode_color(document["color"], f"{path}.color")
    return HardwareLightingEffect(
        effect=_require_text(document["effect"], f"{path}.effect"),
        color=color,
        speed=_require_optional_int(
            document["speed"],
            f"{path}.speed",
            minimum=1,
            maximum=255,
        ),
        direction=(
            None
            if document["direction"] is None
            else _require_text(document["direction"], f"{path}.direction")
        ),
    )


def _decode_device(value: object, path: str) -> DeviceSettings:
    document = _as_object(value, path)
    _require_exact_keys(
        document,
        path,
        frozenset({"id", "association", "performance", "lighting"}),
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
    )


def _decode_layer(value: object, path: str) -> BindingLayer:
    document = _as_object(value, path)
    _require_exact_keys(document, path, frozenset({"id", "name", "is_base"}))
    return BindingLayer(
        id=_require_text(document["id"], f"{path}.id", identifier=True),
        name=_require_text(document["name"], f"{path}.name"),
        is_base=_require_bool(document["is_base"], f"{path}.is_base"),
    )


def _decode_action(value: object, path: str) -> BindingAction:
    document = _as_object(value, path)
    if "type" not in document:
        raise SchemaValidationError(f"{path} is missing required key: type")
    discriminator = _require_text(document["type"], f"{path}.type")
    if discriminator == "key":
        _require_exact_keys(document, path, frozenset({"type", "keys"}))
        keys = _as_array(document["keys"], f"{path}.keys")
        return KeyAction(
            keys=tuple(
                _require_text(key, f"{path}.keys[{index}]")
                for index, key in enumerate(keys)
            )
        )
    if discriminator == "macro":
        _require_exact_keys(document, path, frozenset({"type", "macro_id"}))
        return MacroAction(
            macro_id=_require_text(
                document["macro_id"],
                f"{path}.macro_id",
                identifier=True,
            )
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
        trigger=_require_text(document["trigger"], f"{path}.trigger"),
        action=_decode_action(document["action"], f"{path}.action"),
    )


def _decode_event(value: object, path: str) -> MacroEvent:
    document = _as_object(value, path)
    if "type" not in document:
        raise SchemaValidationError(f"{path} is missing required key: type")
    discriminator = _require_text(document["type"], f"{path}.type")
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


def _decode_v1_document(document: Mapping[str, object]) -> Config:
    _require_exact_keys(
        document,
        "configuration",
        frozenset({"schema_version", "profiles", "macros", "app_rules"}),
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
    )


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
        "schema_version": SCHEMA_VERSION,
    }


MIGRATIONS: Final[Mapping[int, Callable[[JsonObject], JsonObject]]] = MappingProxyType(
    {0: _migrate_v0_to_v1}
)


def migrate_document(document: Mapping[str, object]) -> JsonObject:
    """Return a new v1 document from one exact supported historical version.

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

    return _decode_v1_document(migrate_document(document))


def _reject_json_constant(value: str) -> object:
    raise SchemaValidationError(
        f"configuration contains unsupported JSON constant {value!r}"
    )


def _no_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SchemaValidationError(
                f"configuration contains duplicate JSON object key {key!r}"
            )
        result[key] = value
    return result


def deserialize_config(payload: str) -> Config:
    """Strictly parse and migrate a JSON string into a canonical ``Config``."""

    if not isinstance(payload, str):
        raise SchemaValidationError("configuration payload must be a string")
    try:
        document = json.loads(
            payload,
            object_pairs_hook=_no_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
        if not isinstance(document, dict):
            raise SchemaValidationError("configuration must be a JSON object")
        return parse_document(document)
    except ConfigError:
        raise
    except (ValueError, RecursionError) as exc:
        raise SchemaValidationError(
            "configuration is not valid JSON or exceeds decoder limits"
        ) from exc


__all__ = [
    "SCHEMA_VERSION",
    "AppRule",
    "Binding",
    "BindingAction",
    "BindingLayer",
    "Config",
    "ConfigError",
    "DelayEvent",
    "DeviceAssociation",
    "DeviceSettings",
    "HardwareLightingEffect",
    "KeyAction",
    "KeyDownEvent",
    "KeyUpEvent",
    "LightingEffect",
    "MIGRATIONS",
    "Macro",
    "MacroAction",
    "MacroEvent",
    "MigrationError",
    "PerformanceSettings",
    "Profile",
    "RgbColor",
    "SchemaValidationError",
    "UnknownDiscriminatorError",
    "UnsupportedSchemaVersionError",
    "config_to_document",
    "deserialize_config",
    "migrate_document",
    "parse_document",
    "serialize_config",
]