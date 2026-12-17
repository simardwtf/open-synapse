"""The ``net.it247.OpenSynapse.Profiles`` D-Bus interface.

:class:`ProfilesEndpoint` implements every method with JSON strings in and out
and needs no bus.  ``dbus-next`` is imported only when the service interface is
created, following :mod:`open_synapse.ipc`.  Configuration errors become D-Bus
errors whose text is the readable validation message.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Final

from .config import ConfigStorageError
from .config_service import ConfigService
from .ipc import DBusDependencyError
from .schema import ConfigError, SchemaValidationError, load_json_text

PROFILES_INTERFACE: Final = "net.it247.OpenSynapse.Profiles"
PROFILES_OBJECT_PATH: Final = "/net/it247/OpenSynapse"
INVALID_ARGUMENT_ERROR: Final = "net.it247.OpenSynapse.Error.InvalidArgument"
STORAGE_ERROR: Final = "net.it247.OpenSynapse.Error.Storage"


def dbus_error_name(error: ConfigError) -> str:
    """Return the D-Bus error name used to report ``error``."""

    if isinstance(error, ConfigStorageError):
        return STORAGE_ERROR
    return INVALID_ARGUMENT_ERROR


def _json_object_argument(payload: str, path: str) -> Mapping[str, object]:
    value = load_json_text(payload, path)
    if not isinstance(value, dict):
        raise SchemaValidationError(f"{path} must be a JSON object")
    return value


class ProfilesEndpoint:
    """Bus-independent implementation of the Profiles interface methods.

    Every method raises :class:`~open_synapse.schema.ConfigError` subclasses
    with readable messages for refused or invalid requests.
    """

    def __init__(self, service: ConfigService) -> None:
        self._service = service

    def get_state(self) -> str:
        return self._service.active_state_json()

    async def create_profile(self, name: str, copy_from_id: str) -> str:
        return await self._service.create_profile(name, copy_from_id)

    async def rename_profile(self, profile_id: str, name: str) -> None:
        await self._service.rename_profile(profile_id, name)

    async def delete_profile(self, profile_id: str) -> None:
        await self._service.delete_profile(profile_id)

    async def activate_profile(self, profile_id: str) -> None:
        await self._service.activate_profile(profile_id)

    async def set_binding(self, layer_id: str, trigger: str, action_json: str) -> None:
        action = _json_object_argument(action_json, "action")
        await self._service.set_binding(layer_id, trigger, action)

    async def clear_binding(self, layer_id: str, trigger: str) -> None:
        await self._service.clear_binding(layer_id, trigger)

    async def save_macro(self, macro_json: str) -> str:
        return await self._service.save_macro(_json_object_argument(macro_json, "macro"))

    async def delete_macro(self, macro_id: str) -> None:
        await self._service.delete_macro(macro_id)

    def export_profile(self, profile_id: str) -> str:
        return self._service.export_profile(profile_id)

    async def import_profile(self, document: str) -> str:
        return await self._service.import_profile(document)


def create_profiles_interface(service: ConfigService) -> object:
    """Create the lazily imported ``dbus-next`` Profiles interface for ``service``."""

    ServiceInterface, method, signal, DBusError = _load_dbus_next()
    endpoint = ProfilesEndpoint(service)

    @contextmanager
    def dbus_errors() -> Iterator[None]:
        try:
            yield
        except ConfigError as error:
            raise DBusError(dbus_error_name(error), str(error)) from error

    class ProfilesInterface(ServiceInterface):
        def __init__(self) -> None:
            super().__init__(PROFILES_INTERFACE)

        @method()
        def GetState(self) -> "s":
            return endpoint.get_state()

        @method()
        async def CreateProfile(self, name: "s", copy_from_id: "s") -> "s":
            with dbus_errors():
                return await endpoint.create_profile(name, copy_from_id)

        @method()
        async def RenameProfile(self, profile_id: "s", name: "s") -> "":
            with dbus_errors():
                await endpoint.rename_profile(profile_id, name)

        @method()
        async def DeleteProfile(self, profile_id: "s") -> "":
            with dbus_errors():
                await endpoint.delete_profile(profile_id)

        @method()
        async def ActivateProfile(self, profile_id: "s") -> "":
            with dbus_errors():
                await endpoint.activate_profile(profile_id)

        @method()
        async def SetBinding(self, layer_id: "s", trigger: "s", action_json: "s") -> "":
            with dbus_errors():
                await endpoint.set_binding(layer_id, trigger, action_json)

        @method()
        async def ClearBinding(self, layer_id: "s", trigger: "s") -> "":
            with dbus_errors():
                await endpoint.clear_binding(layer_id, trigger)

        @method()
        async def SaveMacro(self, macro_json: "s") -> "s":
            with dbus_errors():
                return await endpoint.save_macro(macro_json)

        @method()
        async def DeleteMacro(self, macro_id: "s") -> "":
            with dbus_errors():
                await endpoint.delete_macro(macro_id)

        @method()
        def ExportProfile(self, profile_id: "s") -> "s":
            with dbus_errors():
                return endpoint.export_profile(profile_id)

        @method()
        async def ImportProfile(self, document: "s") -> "s":
            with dbus_errors():
                return await endpoint.import_profile(document)

        @signal()
        def ProfileChanged(self) -> "":
            return None

    return ProfilesInterface()


async def export_profiles(bus: object, service: ConfigService) -> object:
    """Export the Profiles interface and forward profile changes as signals.

    The well-known bus name is owned and requested by the caller.
    """

    interface = create_profiles_interface(service)
    bus.export(PROFILES_OBJECT_PATH, interface)  # type: ignore[attr-defined]
    service.subscribe_profile_changes(interface.ProfileChanged)  # type: ignore[attr-defined]
    return interface


def _load_dbus_next() -> tuple[type, Callable[..., object], Callable[..., object], type]:
    try:
        from dbus_next.errors import DBusError
        from dbus_next.service import ServiceInterface, method, signal
    except ModuleNotFoundError as error:
        if error.name == "dbus_next":
            raise DBusDependencyError(
                "dbus-next is required to create the D-Bus service interface"
            ) from error
        raise
    return ServiceInterface, method, signal, DBusError


__all__ = [
    "INVALID_ARGUMENT_ERROR",
    "PROFILES_INTERFACE",
    "PROFILES_OBJECT_PATH",
    "STORAGE_ERROR",
    "ProfilesEndpoint",
    "create_profiles_interface",
    "dbus_error_name",
    "export_profiles",
]
