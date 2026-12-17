"""Runtime owner of the canonical configuration.

:class:`ConfigService` serializes every read-modify-write behind one
``asyncio.Lock``, persists each change atomically through :class:`ConfigStore`
(in a worker thread, so the event loop never blocks on ``fsync``), and keeps a
cached JSON view of the active profile for the input engine and D-Bus clients.
It satisfies the lighting ``LightingStore`` and input ``BindingSource``
protocols.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Final, TypeVar

from .config import DEFAULT_CONFIG_PATH, ConfigNotFoundError, ConfigStore
from .schema import (
    Binding,
    BindingLayer,
    Config,
    ConfigError,
    DeviceAssociation,
    DeviceSettings,
    LayerAction,
    Macro,
    MacroAction,
    Profile,
    SchemaValidationError,
    binding_to_document,
    deserialize_profile_document,
    layer_to_document,
    lighting_to_document,
    macro_to_document,
    parse_binding_action,
    parse_lighting,
    parse_macro,
    require_trigger,
    serialize_profile_document,
)

DEFAULT_PROFILE_ID: Final = "default"
DEFAULT_PROFILE_NAME: Final = "Default"
BASE_LAYER_ID: Final = "base"
HYPERSHIFT_LAYER_ID: Final = "hypershift"

_T = TypeVar("_T")
_MAX_LISTED_ASSIGNMENTS: Final = 5


class ConfigServiceError(ConfigError):
    """A requested profile, binding, macro, or lighting change was refused."""


def default_layers() -> tuple[BindingLayer, ...]:
    """Return the layers of a fresh profile: ``base`` and ``hypershift``."""

    return (
        BindingLayer(id=BASE_LAYER_ID, name="Base", is_base=True),
        BindingLayer(id=HYPERSHIFT_LAYER_ID, name="Hypershift"),
    )


def default_profile(
    profile_id: str = DEFAULT_PROFILE_ID,
    name: str = DEFAULT_PROFILE_NAME,
) -> Profile:
    """Return an empty profile with the default layers and no device settings."""

    return Profile(id=profile_id, name=name, devices=(), layers=default_layers())


def default_config() -> Config:
    """Return the configuration created when no configuration file exists."""

    return Config(profiles=(default_profile(),), active_profile_id=DEFAULT_PROFILE_ID)


def _active_profile(config: Config) -> Profile:
    if config.active_profile_id is not None:
        for profile in config.profiles:
            if profile.id == config.active_profile_id:
                return profile
    return config.profiles[0]


def _active_state_document(config: Config) -> dict[str, object]:
    profile = _active_profile(config)
    return {
        "active_profile_id": profile.id,
        "profiles": [{"id": item.id, "name": item.name} for item in config.profiles],
        "layers": [layer_to_document(layer) for layer in profile.layers],
        "bindings": [binding_to_document(binding) for binding in profile.bindings],
        "macros": [macro_to_document(macro) for macro in config.macros],
    }


def _find_profile(config: Config, profile_id: str) -> Profile:
    for profile in config.profiles:
        if profile.id == profile_id:
            return profile
    raise ConfigServiceError(f"profile {profile_id!r} does not exist")


def _find_macro(config: Config, macro_id: str) -> Macro:
    for macro in config.macros:
        if macro.id == macro_id:
            return macro
    raise ConfigServiceError(f"macro {macro_id!r} does not exist")


def _find_device(profile: Profile, model: str, pid: int) -> DeviceSettings | None:
    for device in profile.devices:
        if device.association.model == model and device.association.pid == pid:
            return device
    return None


def _require_layer(profile: Profile, layer_id: str, what: str = "layer") -> None:
    if not any(layer.id == layer_id for layer in profile.layers):
        raise ConfigServiceError(
            f"{what} {layer_id!r} does not exist in profile {profile.name!r}"
        )


def _replace_profile(config: Config, profile: Profile) -> Config:
    return replace(
        config,
        profiles=tuple(
            profile if item.id == profile.id else item for item in config.profiles
        ),
    )


def _profile_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ConfigServiceError("profile name must not be empty")
    return name.strip()


def _unique_name(name: str, taken: set[str]) -> str:
    if name not in taken:
        return name
    number = 2
    while f"{name} ({number})" in taken:
        number += 1
    return f"{name} ({number})"


def _random_id(prefix: str, taken: set[str]) -> str:
    while True:
        candidate = f"{prefix}-{secrets.token_hex(4)}"
        if candidate not in taken:
            return candidate


def _suffixed_id(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    number = 2
    while f"{base}-{number}" in taken:
        number += 1
    return f"{base}-{number}"


def _macro_assignments(config: Config, macro_id: str) -> list[str]:
    return [
        f"profile {profile.name!r} {binding.trigger} (layer {binding.layer_id!r})"
        for profile in config.profiles
        for binding in profile.bindings
        if isinstance(binding.action, MacroAction) and binding.action.macro_id == macro_id
    ]


class ConfigService:
    """Serialized, atomically persisted owner of the canonical configuration.

    Mutations run one at a time; each one validates the complete resulting
    :class:`Config` before it is saved, so a refused change leaves both memory
    and disk untouched.  Profile-change subscribers are scheduled on the event
    loop after every mutation that changes :meth:`active_state` (activation,
    bindings, layers, macros, profile list) and never for lighting saves.
    """

    def __init__(self, path: Path | str = DEFAULT_CONFIG_PATH) -> None:
        self._store = ConfigStore(Path(path))
        self._lock = asyncio.Lock()
        self._config: Config | None = None
        self._state: dict[str, object] = {}
        self._state_json = ""
        self._subscribers: dict[object, Callable[[], None]] = {}

    @property
    def path(self) -> Path:
        """Return the configuration file this service persists to."""

        return self._store.path

    @property
    def config(self) -> Config:
        """Return the current immutable configuration."""

        return self._require_config()

    async def start(self) -> None:
        """Load the configuration, creating and saving the default when missing.

        A present but invalid file is reported and never overwritten.
        """

        async with self._lock:
            if self._config is not None:
                return
            try:
                config = await asyncio.to_thread(self._store.load)
            except ConfigNotFoundError:
                config = default_config()
                await asyncio.to_thread(self._store.save, config)
            else:
                if not config.profiles:
                    config = replace(
                        config,
                        profiles=(default_profile(),),
                        active_profile_id=DEFAULT_PROFILE_ID,
                    )
                    await asyncio.to_thread(self._store.save, config)
            self._config = config
            self._refresh_state()
        self._notify()

    def active_state(self) -> Mapping[str, object]:
        """Return the cached active-profile state; callers must not mutate it."""

        self._require_config()
        return self._state

    def active_state_json(self) -> str:
        """Return the cached active-profile state as canonical compact JSON."""

        self._require_config()
        return self._state_json

    def subscribe_profile_changes(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` (on the event loop) whenever the active state changes.

        Returns a function that removes this subscription.
        """

        token = object()
        self._subscribers[token] = callback

        def unsubscribe() -> None:
            self._subscribers.pop(token, None)

        return unsubscribe

    async def create_profile(self, name: str, copy_from_id: str = "") -> str:
        """Add a profile and return its id; an empty ``copy_from_id`` starts fresh.

        The name is made unique by appending `` (2)``, `` (3)``, ...
        """

        requested = _profile_name(name)

        def change(config: Config) -> tuple[Config, str]:
            profile_id = _random_id("profile", {item.id for item in config.profiles})
            unique_name = _unique_name(requested, {item.name for item in config.profiles})
            if copy_from_id:
                source = _find_profile(config, copy_from_id)
                profile = Profile(
                    id=profile_id,
                    name=unique_name,
                    devices=source.devices,
                    layers=source.layers,
                    bindings=source.bindings,
                )
            else:
                profile = default_profile(profile_id, unique_name)
            return replace(config, profiles=(*config.profiles, profile)), profile_id

        return await self._mutate(change)

    async def rename_profile(self, profile_id: str, name: str) -> None:
        """Rename a profile; another profile must not already use the name."""

        requested = _profile_name(name)

        def change(config: Config) -> tuple[Config, None]:
            profile = _find_profile(config, profile_id)
            if any(
                item.name == requested and item.id != profile_id
                for item in config.profiles
            ):
                raise ConfigServiceError(f"a profile named {requested!r} already exists")
            return _replace_profile(config, replace(profile, name=requested)), None

        await self._mutate(change)

    async def delete_profile(self, profile_id: str) -> None:
        """Delete a profile; the last profile can never be deleted.

        Deleting the active profile activates the first remaining one.
        """

        def change(config: Config) -> tuple[Config, None]:
            profile = _find_profile(config, profile_id)
            if len(config.profiles) == 1:
                raise ConfigServiceError("the last profile cannot be deleted")
            applications = [
                rule.application for rule in config.app_rules if rule.profile_id == profile_id
            ]
            if applications:
                raise ConfigServiceError(
                    f"profile {profile.name!r} is selected by application rules for "
                    f"{', '.join(applications)}; remove those rules first"
                )
            remaining = tuple(item for item in config.profiles if item.id != profile_id)
            active_profile_id = config.active_profile_id
            if _active_profile(config).id == profile_id:
                active_profile_id = remaining[0].id
            return (
                replace(config, profiles=remaining, active_profile_id=active_profile_id),
                None,
            )

        await self._mutate(change)

    async def activate_profile(self, profile_id: str) -> None:
        """Make ``profile_id`` the active profile."""

        def change(config: Config) -> tuple[Config, None]:
            _find_profile(config, profile_id)
            return replace(config, active_profile_id=profile_id), None

        await self._mutate(change)

    async def set_binding(
        self,
        layer_id: str,
        trigger: str,
        action: Mapping[str, object],
    ) -> None:
        """Bind ``trigger`` in ``layer_id`` of the active profile to an action document."""

        require_trigger(trigger)
        parsed = parse_binding_action(action)

        def change(config: Config) -> tuple[Config, None]:
            profile = _active_profile(config)
            _require_layer(profile, layer_id)
            if isinstance(parsed, LayerAction):
                _require_layer(profile, parsed.layer_id, "target layer")
            if isinstance(parsed, MacroAction):
                _find_macro(config, parsed.macro_id)
            bindings: list[Binding] = []
            replaced = False
            for binding in profile.bindings:
                if binding.layer_id == layer_id and binding.trigger == trigger:
                    bindings.append(replace(binding, action=parsed))
                    replaced = True
                else:
                    bindings.append(binding)
            if not replaced:
                bindings.append(
                    Binding(
                        id=_random_id("binding", {item.id for item in profile.bindings}),
                        layer_id=layer_id,
                        trigger=trigger,
                        action=parsed,
                    )
                )
            return _replace_profile(config, replace(profile, bindings=tuple(bindings))), None

        await self._mutate(change)

    async def clear_binding(self, layer_id: str, trigger: str) -> None:
        """Remove the binding of ``trigger`` in ``layer_id``; unbound is a no-op."""

        require_trigger(trigger)

        def change(config: Config) -> tuple[Config, None]:
            profile = _active_profile(config)
            _require_layer(profile, layer_id)
            bindings = tuple(
                binding
                for binding in profile.bindings
                if binding.layer_id != layer_id or binding.trigger != trigger
            )
            if len(bindings) == len(profile.bindings):
                return config, None
            return _replace_profile(config, replace(profile, bindings=bindings)), None

        await self._mutate(change)

    async def save_macro(self, macro: Mapping[str, object]) -> str:
        """Create (empty ``id``) or replace a macro document; return its id."""

        if not isinstance(macro, Mapping):
            raise SchemaValidationError("macro must be an object")
        if "id" not in macro:
            raise SchemaValidationError("macro is missing required key: id")
        requested_id = macro["id"]
        if type(requested_id) is not str:
            raise SchemaValidationError("macro.id must be a string")
        creating = requested_id == ""
        parsed = parse_macro({**macro, "id": "new"} if creating else macro)

        def change(config: Config) -> tuple[Config, str]:
            if creating:
                saved = replace(parsed, id=_random_id("macro", {m.id for m in config.macros}))
                return replace(config, macros=(*config.macros, saved)), saved.id
            _find_macro(config, requested_id)
            macros = tuple(parsed if item.id == requested_id else item for item in config.macros)
            return replace(config, macros=macros), requested_id

        return await self._mutate(change)

    async def delete_macro(self, macro_id: str) -> None:
        """Delete a macro unless a binding in any profile still uses it."""

        def change(config: Config) -> tuple[Config, None]:
            macro = _find_macro(config, macro_id)
            assignments = _macro_assignments(config, macro_id)
            if assignments:
                listed = ", ".join(assignments[:_MAX_LISTED_ASSIGNMENTS])
                hidden = len(assignments) - _MAX_LISTED_ASSIGNMENTS
                if hidden > 0:
                    listed = f"{listed}, and {hidden} more"
                raise ConfigServiceError(
                    f"macro {macro.name!r} cannot be deleted while it is assigned to "
                    f"{listed}; remove those assignments first"
                )
            return replace(config, macros=tuple(m for m in config.macros if m.id != macro_id)), None

        await self._mutate(change)

    def export_profile(self, profile_id: str) -> str:
        """Return the ``.osprofile`` document of a profile and the macros it uses."""

        config = self._require_config()
        profile = _find_profile(config, profile_id)
        used = {
            binding.action.macro_id
            for binding in profile.bindings
            if isinstance(binding.action, MacroAction)
        }
        return serialize_profile_document(
            profile,
            tuple(macro for macro in config.macros if macro.id in used),
        )

    async def import_profile(self, document: str) -> str:
        """Validate and add an ``.osprofile`` document; return the new profile id.

        Colliding profile and macro ids are regenerated, names are made unique,
        and a macro identical to an existing one (same id, name, events) is reused.
        The imported profile is not activated.
        """

        profile, macros = deserialize_profile_document(document)

        def change(config: Config) -> tuple[Config, str]:
            existing = {macro.id: macro for macro in config.macros}
            taken_ids = set(existing)
            taken_names = {macro.name for macro in config.macros}
            macro_ids: dict[str, str] = {}
            added: list[Macro] = []
            for macro in macros:
                current = existing.get(macro.id)
                if current is not None and current == macro:
                    macro_ids[macro.id] = macro.id
                    continue
                new_id = macro.id if macro.id not in taken_ids else _random_id("macro", taken_ids)
                new_name = _unique_name(macro.name, taken_names)
                taken_ids.add(new_id)
                taken_names.add(new_name)
                added.append(Macro(id=new_id, name=new_name, events=macro.events))
                macro_ids[macro.id] = new_id
            bindings = tuple(
                replace(
                    binding,
                    action=replace(binding.action, macro_id=macro_ids[binding.action.macro_id]),
                )
                if isinstance(binding.action, MacroAction)
                else binding
                for binding in profile.bindings
            )
            profile_ids = {item.id for item in config.profiles}
            profile_id = (
                profile.id if profile.id not in profile_ids else _random_id("profile", profile_ids)
            )
            imported = Profile(
                id=profile_id,
                name=_unique_name(profile.name, {item.name for item in config.profiles}),
                devices=profile.devices,
                layers=profile.layers,
                bindings=bindings,
            )
            return (
                replace(
                    config,
                    profiles=(*config.profiles, imported),
                    macros=(*config.macros, *added),
                ),
                profile_id,
            )

        return await self._mutate(change)

    async def load_lighting(
        self,
        model: str,
        pid: int,
    ) -> tuple[Mapping[str, object] | None, int | None]:
        """Return the active profile's stored (effect document, brightness)."""

        device = _find_device(_active_profile(self._require_config()), model, pid)
        if device is None:
            return None, None
        return lighting_to_document(device.lighting), device.brightness

    async def save_lighting(
        self,
        model: str,
        pid: int,
        effect: Mapping[str, object] | None,
        brightness: int | None,
    ) -> None:
        """Replace the active profile's stored effect and brightness for a device.

        The device settings entry is created on the first non-empty save.
        """

        association = DeviceAssociation(model=model, pid=pid)
        lighting = parse_lighting(effect)
        if brightness is not None and (
            type(brightness) is not int or not 0 <= brightness <= 100
        ):
            raise SchemaValidationError("brightness must be an integer from 0 to 100")

        def change(config: Config) -> tuple[Config, None]:
            profile = _active_profile(config)
            device = _find_device(profile, model, pid)
            if device is None:
                if lighting is None and brightness is None:
                    return config, None
                created = DeviceSettings(
                    id=_suffixed_id(f"device-{pid:04x}", {item.id for item in profile.devices}),
                    association=association,
                    lighting=lighting,
                    brightness=brightness,
                )
                devices = (*profile.devices, created)
            else:
                devices = tuple(
                    replace(item, lighting=lighting, brightness=brightness)
                    if item is device
                    else item
                    for item in profile.devices
                )
            return _replace_profile(config, replace(profile, devices=devices)), None

        await self._mutate(change)

    def _require_config(self) -> Config:
        if self._config is None:
            raise RuntimeError("ConfigService.start() must complete before use")
        return self._config

    async def _mutate(self, change: Callable[[Config], tuple[Config, _T]]) -> _T:
        async with self._lock:
            current = self._require_config()
            updated, result = change(current)
            changed = False
            if updated != current:
                await asyncio.to_thread(self._store.save, updated)
                self._config = updated
                changed = self._refresh_state()
        if changed:
            self._notify()
        return result

    def _refresh_state(self) -> bool:
        state = _active_state_document(self._require_config())
        payload = json.dumps(
            state,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        if payload == self._state_json:
            return False
        self._state = state
        self._state_json = payload
        return True

    def _notify(self) -> None:
        loop = asyncio.get_running_loop()
        for token in tuple(self._subscribers):
            loop.call_soon(self._deliver, token)

    def _deliver(self, token: object) -> None:
        callback = self._subscribers.get(token)
        if callback is not None:
            callback()


__all__ = [
    "BASE_LAYER_ID",
    "DEFAULT_PROFILE_ID",
    "DEFAULT_PROFILE_NAME",
    "HYPERSHIFT_LAYER_ID",
    "ConfigService",
    "ConfigServiceError",
    "default_config",
    "default_layers",
    "default_profile",
]
