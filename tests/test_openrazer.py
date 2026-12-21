"""Focused fake-transport coverage for OpenRazer discovery."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, dataclass
import unittest

from open_synapse.openrazer import (
    CAPABILITY_BATTERY,
    CAPABILITY_BRIGHTNESS,
    CAPABILITY_CHARGING,
    CAPABILITY_DEDICATED_MACRO_KEYS,
    CAPABILITY_DPI,
    CAPABILITY_HARDWARE_LIGHTING,
    CAPABILITY_IDLE_SLEEP,
    CAPABILITY_KEYBOARD_TOGGLES,
    CAPABILITY_MACRO_DEVICE_CONTROLS,
    CAPABILITY_POLLING_RATE,
    DBusNextTransport,
    DEVICE_MANAGER_INTERFACE,
    DEVICE_MANAGER_PATH,
    DEVICE_ROOT,
    MISC_INTERFACE,
    OPENRAZER_SERVICE,
    DeviceEventKind,
    DeviceWatcher,
    discover_devices,
)


_MISSING = object()


@dataclass(frozen=True)
class _FakeDevice:
    interface_names: frozenset[str] | BaseException
    misc: dict[str, object]


class _FakeTransport:
    def __init__(self, snapshots: list[dict[str, _FakeDevice]]) -> None:
        self._snapshots = snapshots
        self._snapshot_index = 0
        self.misc_calls: list[tuple[str, str]] = []

    async def list_device_paths(self) -> tuple[str, ...]:
        return tuple(self._current_snapshot)

    async def get_interface_names(self, object_path: str) -> frozenset[str]:
        names = self._current_snapshot[object_path].interface_names
        if isinstance(names, BaseException):
            raise names
        return names

    async def call_misc(self, object_path: str, method: str) -> object:
        self.misc_calls.append((object_path, method))
        result = self._current_snapshot[object_path].misc.get(method, _MISSING)
        if result is _MISSING:
            raise RuntimeError(f"{method} is not implemented")
        if isinstance(result, BaseException):
            raise result
        return result

    def advance(self) -> None:
        self._snapshot_index += 1

    @property
    def _current_snapshot(self) -> dict[str, _FakeDevice]:
        return self._snapshots[self._snapshot_index]


class _FakeDeviceManager:
    def __init__(self, serials: list[object]) -> None:
        self._serials = serials

    async def call_get_devices(self) -> list[object]:
        return self._serials


class _FakeManagerProxy:
    def __init__(self, manager: _FakeDeviceManager) -> None:
        self._manager = manager

    def get_interface(self, interface_name: str) -> _FakeDeviceManager:
        if interface_name != DEVICE_MANAGER_INTERFACE:
            raise AssertionError(f"Unexpected interface: {interface_name}")
        return self._manager


class _FakeManagerBus:
    def __init__(self, serials: list[object]) -> None:
        self._manager = _FakeDeviceManager(serials)
        self.introspection_calls: list[tuple[str, str]] = []
        self.proxy_requests: list[tuple[str, str]] = []

    async def introspect(self, service_name: str, object_path: str) -> object:
        self.introspection_calls.append((service_name, object_path))
        return object()

    def get_proxy_object(
        self,
        service_name: str,
        object_path: str,
        node: object,
    ) -> _FakeManagerProxy:
        self.proxy_requests.append((service_name, object_path))
        return _FakeManagerProxy(self._manager)


def _device(
    *,
    name: str = "Test Device",
    firmware: object = "1.0.0",
    interface_names: frozenset[str] | None = None,
    misc_overrides: dict[str, object] | None = None,
) -> _FakeDevice:
    misc: dict[str, object] = {
        "getDeviceName": name,
        "getVidPid": [0x1532, 0x028D],
        "getSerial": "SERIAL-1",
        "getFirmware": firmware,
        "getDeviceType": "keyboard",
        "hasMatrix": False,
        "hasDedicatedMacroKeys": False,
    }
    if misc_overrides is not None:
        misc.update(misc_overrides)
    return _FakeDevice(
        interface_names=(
            interface_names if interface_names is not None else frozenset({MISC_INTERFACE})
        ),
        misc=misc,
    )


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_zone_lighting_requires_its_static_method(self) -> None:
        methods = {
            "full": ("razer.device.lighting.backlight", {"setBacklightStatic", "setBacklightNone"}),
            "toggle": ("razer.device.lighting.backlight", {"setBacklightNone", "setBacklightOn"}),
            "logo": ("razer.device.lighting.logo", {"setLogoStatic"}),
            "scroll": ("razer.device.lighting.scroll", {"setScrollNone", "setScrollOn"}),
        }

        class Transport(_FakeTransport):
            async def get_interface_methods(self, object_path: str) -> dict[str, frozenset[str]]:
                interface, found = methods[object_path.rsplit("/", 1)[1]]
                return {interface: frozenset(found)}

        transport = Transport(
            [
                {
                    f"{DEVICE_ROOT}/{key}": _device(
                        name=key, interface_names=frozenset({MISC_INTERFACE, interface})
                    )
                    for key, (interface, _) in methods.items()
                }
            ]
        )
        by_path = {d.object_path.rsplit("/", 1)[1]: d for d in await discover_devices(transport)}
        for key, lit in {"full": True, "toggle": False, "logo": True, "scroll": False}.items():
            with self.subTest(device=key):
                self.assertEqual(CAPABILITY_HARDWARE_LIGHTING in by_path[key].capabilities, lit)

    async def test_zone_introspection_is_skipped_when_lighting_is_already_granted(self) -> None:
        chroma = "razer.device.lighting.chroma"
        logo = "razer.device.lighting.logo"

        class Transport(_FakeTransport):
            calls = 0
            fail = False

            async def get_interface_methods(self, object_path: str) -> dict[str, frozenset[str]]:
                self.calls += 1
                if self.fail:
                    raise RuntimeError("introspection failed")
                return {logo: frozenset({"setLogoStatic"})}

        def build(interfaces: frozenset[str]) -> Transport:
            return Transport([{f"{DEVICE_ROOT}/d": _device(name="D", interface_names=interfaces)}])

        granted = build(frozenset({MISC_INTERFACE, chroma, logo}))
        granted.fail = True
        devices = await discover_devices(granted)
        self.assertEqual(granted.calls, 0)
        self.assertEqual(len(devices), 1)
        self.assertIn(CAPABILITY_HARDWARE_LIGHTING, devices[0].capabilities)

        zone_only = build(frozenset({MISC_INTERFACE, logo}))
        devices = await discover_devices(zone_only)
        self.assertEqual(zone_only.calls, 1)
        self.assertIn(CAPABILITY_HARDWARE_LIGHTING, devices[0].capabilities)

    async def test_failed_zone_introspection_leaves_device_unresolved(self) -> None:
        backlight = "razer.device.lighting.backlight"
        path = f"{DEVICE_ROOT}/mamba"

        class Transport(_FakeTransport):
            async def get_interface_methods(self, object_path: str) -> dict[str, frozenset[str]]:
                raise RuntimeError("introspection failed")

        transport = Transport(
            [{path: _device(name="Mamba", interface_names=frozenset({MISC_INTERFACE, backlight}))}]
        )
        self.assertEqual(await discover_devices(transport), ())

    async def test_discovers_metadata_and_interface_capabilities(self) -> None:
        path = f"{DEVICE_ROOT}/naga"
        transport = _FakeTransport(
            [
                {
                    path: _device(
                        name="Naga V2 Pro",
                        interface_names=frozenset(
                            {
                                MISC_INTERFACE,
                                "razer.device.power",
                                "razer.device.dpi",
                                "razer.device.lighting.chroma",
                                "razer.device.lighting.brightness",
                                "razer.device.led.gamemode",
                                "razer.device.macro",
                            }
                        ),
                        misc_overrides={
                            "getVidPid": [0x1532, 0x00A8],
                            "getSerial": "NAGA-1",
                            "getFirmware": "v2.4.1",
                            "getDeviceType": "mouse",
                            "hasMatrix": True,
                            "getMatrixDimensions": [8, 12],
                            "getPollRate": 1000,
                            "getSupportedPollRates": [125, 500, 1000],
                            "hasDedicatedMacroKeys": True,
                        },
                    )
                }
            ]
        )

        (device,) = await discover_devices(transport)

        self.assertEqual(device.object_path, path)
        self.assertEqual(device.name, "Naga V2 Pro")
        self.assertEqual((device.usb_vid, device.usb_pid), (0x1532, 0x00A8))
        self.assertEqual(device.serial, "NAGA-1")
        self.assertEqual(device.firmware, "v2.4.1")
        self.assertEqual(device.device_type, "mouse")
        self.assertEqual(device.matrix_dimensions, (8, 12))
        self.assertEqual(
            device.capabilities,
            frozenset(
                {
                    CAPABILITY_BATTERY,
                    CAPABILITY_CHARGING,
                    CAPABILITY_IDLE_SLEEP,
                    CAPABILITY_DPI,
                    CAPABILITY_POLLING_RATE,
                    CAPABILITY_HARDWARE_LIGHTING,
                    CAPABILITY_BRIGHTNESS,
                    CAPABILITY_KEYBOARD_TOGGLES,
                    CAPABILITY_MACRO_DEVICE_CONTROLS,
                    CAPABILITY_DEDICATED_MACRO_KEYS,
                }
            ),
        )
        self.assertIsInstance(device.capabilities, frozenset)
        with self.assertRaises(FrozenInstanceError):
            device.name = "Changed"
        self.assertTrue(
            all(method.startswith(("get", "has")) for _, method in transport.misc_calls)
        )

    async def test_optional_property_failure_preserves_healthy_devices(self) -> None:
        path = f"{DEVICE_ROOT}/keyboard"
        healthy_path = f"{DEVICE_ROOT}/mousemat"
        transport = _FakeTransport(
            [
                {
                    path: _device(
                        name="BlackWidow V4 Pro",
                        firmware=RuntimeError("firmware unavailable"),
                        misc_overrides={
                            "hasMatrix": True,
                            "getMatrixDimensions": RuntimeError("matrix unavailable"),
                        },
                    ),
                    healthy_path: _device(name="Goliathus Chroma 3XL"),
                }
            ]
        )

        devices = {device.object_path: device for device in await discover_devices(transport)}

        self.assertEqual(set(devices), {path, healthy_path})
        self.assertEqual(devices[path].name, "BlackWidow V4 Pro")
        self.assertIsNone(devices[path].firmware)
        self.assertIsNone(devices[path].matrix_dimensions)
        self.assertEqual(devices[healthy_path].name, "Goliathus Chroma 3XL")


class DeviceWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_events_report_initial_connect_disconnect_and_change_in_order(self) -> None:
        path_a = f"{DEVICE_ROOT}/a"
        path_b = f"{DEVICE_ROOT}/b"
        device_a = _device(name="A", firmware="1.0.0")
        device_b = _device(name="B", firmware="1.0.0")
        changed_device_b = _device(name="B", firmware="1.1.0")
        transport = _FakeTransport(
            [
                {path_a: device_a},
                {path_a: device_a, path_b: device_b},
                {path_b: device_b},
                {path_b: changed_device_b},
            ]
        )
        watcher = DeviceWatcher(transport, poll_interval=0)
        stream = watcher.events()

        initial = await anext(stream)
        transport.advance()
        connected = await anext(stream)
        transport.advance()
        disconnected = await anext(stream)
        transport.advance()
        changed = await anext(stream)
        await stream.aclose()

        self.assertEqual(
            [event.kind for event in (initial, connected, disconnected, changed)],
            [
                DeviceEventKind.INITIAL,
                DeviceEventKind.CONNECTED,
                DeviceEventKind.DISCONNECTED,
                DeviceEventKind.CHANGED,
            ],
        )
        self.assertEqual(
            [event.device.object_path for event in (initial, connected, disconnected, changed)],
            [path_a, path_b, path_a, path_b],
        )
        self.assertEqual(changed.previous.firmware if changed.previous else None, "1.0.0")
        self.assertEqual(changed.device.firmware, "1.1.0")

    async def test_preserves_snapshot_when_introspection_races_unplug(self) -> None:
        path = f"{DEVICE_ROOT}/keyboard"
        original = _device(name="BlackWidow V4 Pro")
        transport = _FakeTransport(
            [
                {path: original},
                {
                    path: _FakeDevice(
                        interface_names=RuntimeError("object disappeared"),
                        misc={},
                    )
                },
                {},
            ]
        )
        watcher = DeviceWatcher(transport)

        (initial,) = await watcher.poll()
        transport.advance()
        transient_events = await watcher.poll()
        transport.advance()
        (disconnected,) = await watcher.poll()

        self.assertEqual(initial.kind, DeviceEventKind.INITIAL)
        self.assertEqual(transient_events, ())
        self.assertEqual(disconnected.kind, DeviceEventKind.DISCONNECTED)
        self.assertEqual(disconnected.device.name, "BlackWidow V4 Pro")


class DBusNextTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_enumerates_direct_device_paths_via_the_daemon_manager(self) -> None:
        bus = _FakeManagerBus(["keyboard", "mouse", "nested/path", 7])

        paths = await DBusNextTransport(bus).list_device_paths()

        self.assertEqual(paths, (f"{DEVICE_ROOT}/keyboard", f"{DEVICE_ROOT}/mouse"))
        self.assertEqual(
            bus.introspection_calls,
            [(OPENRAZER_SERVICE, DEVICE_MANAGER_PATH)],
        )
        self.assertEqual(
            bus.proxy_requests,
            [(OPENRAZER_SERVICE, DEVICE_MANAGER_PATH)],
        )

    async def test_rejects_write_methods_before_bus_access(self) -> None:
        transport = DBusNextTransport(object())

        with self.assertRaises(ValueError):
            await transport.call_misc(f"{DEVICE_ROOT}/keyboard", "setDeviceMode")
