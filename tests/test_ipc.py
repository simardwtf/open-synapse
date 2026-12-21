"""Focused standard-library coverage for the application D-Bus state boundary."""

from __future__ import annotations

import unittest

from open_synapse.ipc import (
    DeviceManagerState,
    SnapshotValidationError,
    encode_device_snapshots,
)


def _device(path: str, **overrides: object) -> dict[str, object]:
    device: dict[str, object] = {
        "path": path,
        "name": "Razer Naga V2 Pro",
        "vid": 0x1532,
        "pid": 0x00A5,
        "serial": "NAGA-42",
        "firmware": "v1.0.8",
        "capabilities": ("dpi", "battery"),
    }
    device.update(overrides)
    return device


class _SnapshotProvider:
    def __init__(self, snapshots: list[list[dict[str, object]]]) -> None:
        self.snapshots = snapshots
        self.index = 0

    async def list_devices(self) -> list[dict[str, object]]:
        return self.snapshots[self.index]


class DeviceSnapshotEncodingTests(unittest.TestCase):
    def test_encoder_sorts_devices_and_normalizes_capabilities(self) -> None:
        payload = encode_device_snapshots(
            (
                _device("/org/razer/device/b", capabilities={"dpi", "battery"}),
                _device("/org/razer/device/a", capabilities=("battery", "dpi", "battery")),
            )
        )

        self.assertEqual(
            payload,
            (
                '[{"capabilities":["battery","dpi"],"firmware":"v1.0.8",'
                '"name":"Razer Naga V2 Pro","path":"/org/razer/device/a",'
                '"pid":165,"serial":"NAGA-42","vid":5426},'
                '{"capabilities":["battery","dpi"],"firmware":"v1.0.8",'
                '"name":"Razer Naga V2 Pro","path":"/org/razer/device/b",'
                '"pid":165,"serial":"NAGA-42","vid":5426}]'
            ),
        )

    def test_encoder_rejects_missing_or_invalid_identity(self) -> None:
        with self.subTest("missing serial"):
            missing_serial = _device("/org/razer/device/a")
            del missing_serial["serial"]
            with self.assertRaises(SnapshotValidationError):
                encode_device_snapshots((missing_serial,))

        with self.subTest("invalid USB vendor ID"):
            with self.assertRaises(SnapshotValidationError):
                encode_device_snapshots((_device("/org/razer/device/a", vid=True),))


class DeviceTypeSnapshotTests(unittest.TestCase):
    def test_device_type_is_optional_and_preserved(self) -> None:
        import json

        with_type = json.loads(
            encode_device_snapshots((_device("/org/razer/device/a", device_type="keyboard"),))
        )
        self.assertEqual(with_type[0]["device_type"], "keyboard")
        without = json.loads(encode_device_snapshots((_device("/org/razer/device/a"),)))
        self.assertNotIn("device_type", without[0])

    def test_empty_or_non_text_device_type_is_rejected(self) -> None:
        for bad in ("", "   ", 3, None, True):
            with self.subTest(value=bad):
                with self.assertRaises(SnapshotValidationError):
                    encode_device_snapshots((_device("/org/razer/device/a", device_type=bad),))


class DeviceManagerStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_initial_refresh_emits_canonical_payload(self) -> None:
        provider = _SnapshotProvider([[_device("/org/razer/device/a")]])
        state = DeviceManagerState(provider)
        changes: list[str] = []
        state.add_change_listener(changes.append)

        payload = await state.refresh()

        self.assertEqual(changes, [payload])
        self.assertEqual(state.payload, payload)

    async def test_unchanged_refresh_does_not_emit_again(self) -> None:
        provider = _SnapshotProvider([[_device("/org/razer/device/a")]])
        state = DeviceManagerState(provider)
        changes: list[str] = []
        state.add_change_listener(changes.append)

        await state.refresh()
        payload = await state.refresh()

        self.assertEqual(changes, [payload])

    async def test_changed_refresh_emits_new_payload(self) -> None:
        provider = _SnapshotProvider(
            [
                [_device("/org/razer/device/a")],
                [_device("/org/razer/device/a", firmware="v1.0.9")],
            ]
        )
        state = DeviceManagerState(provider)
        changes: list[str] = []
        state.add_change_listener(changes.append)

        await state.refresh()
        provider.index = 1
        payload = await state.refresh()

        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[-1], payload)
        self.assertNotEqual(changes[0], payload)


if __name__ == "__main__":
    unittest.main()