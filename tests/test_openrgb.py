"""OpenRGB SDK client against an in-process fake server and the real speaker fixture."""

from __future__ import annotations

import asyncio
import dataclasses
import struct
import unittest

from open_synapse.openrgb import (
    MAX_FRAME_BODY,
    OpenRgbClient,
    OpenRgbError,
    OpenRgbListUnstableError,
    OrgbController,
    OrgbMode,
    parse_layout,
)

from openrgb_support import FakeOpenRgbServer, leviathan_body, packet

FIXTURE_MODES = (
    OrgbMode(0, "Direct", 0, 0x30, 0, 0, 0, 255, 0, 0, 0, 255, 0, 1, ()),
    OrgbMode(1, "Off", 1, 0x00, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, ()),
    OrgbMode(2, "Static", 2, 0x50, 0, 0, 0, 255, 1, 1, 0, 255, 0, 2, ((0, 0, 0),)),
    OrgbMode(3, "Breathing", 3, 0xD0, 0, 0, 0, 255, 1, 2, 0, 255, 0, 2, ((0, 0, 0),)),
    OrgbMode(4, "Spectrum Cycle", 4, 0x10, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, ()),
    OrgbMode(5, "Wave", 5, 0x12, 0, 0, 0, 255, 0, 0, 0, 255, 1, 0, ()),
)

# Hand-built UPDATEMODE body for Static, green, brightness 255 (SDK document, protocol 5):
# data_size (71, counts itself) | mode index 2 | mode block with mode_value echoed.
STATIC_GREEN_BODY = (
    struct.pack("<I", 71)
    + struct.pack("<i", 2)
    + b"\x07\x00Static\x00"
    + struct.pack("<i", 2)  # mode_value
    + struct.pack("<III", 0x50, 0, 0)  # flags, speed_min, speed_max
    + struct.pack("<II", 0, 255)  # brightness_min, brightness_max
    + struct.pack("<III", 1, 1, 0)  # colors_min, colors_max, speed
    + struct.pack("<I", 255)  # brightness
    + struct.pack("<II", 0, 2)  # direction, color_mode
    + struct.pack("<H", 1)
    + bytes((0, 255, 0, 0))
)


class OpenRgbClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = FakeOpenRgbServer(controllers=[leviathan_body()])
        await self.server.start()
        self.addAsyncCleanup(self.server.stop)

    def make_client(self, timeout: float = 2.0) -> OpenRgbClient:
        return OpenRgbClient("127.0.0.1", self.server.port, connect_timeout=timeout, request_timeout=timeout)

    async def connected(self, timeout: float = 2.0) -> OpenRgbClient:
        client = self.make_client(timeout)
        await client.connect()
        self.addAsyncCleanup(client.close)
        return client

    async def wait_server_dropped(self) -> None:
        for _ in range(100):
            if not self.server._writers:
                return
            await asyncio.sleep(0.01)
        self.fail("client did not close its connection")

    def test_fixture_layout_is_one_zone_with_fourteen_leds(self) -> None:
        layout = parse_layout(0, leviathan_body(), 5)
        self.assertEqual([(zone.name, zone.leds_count) for zone in layout.zones], [("Speaker Underglow", 14)])
        self.assertEqual(layout.led_names, tuple(f"Speaker Underglow LED {n}" for n in range(1, 15)))
        self.assertEqual(layout.controller.modes, FIXTURE_MODES)

    async def test_handshake_sends_name_then_protocol_and_uses_min_version(self) -> None:
        for server_version, expected in ((5, 5), (7, 5), (3, 3)):
            with self.subTest(server=server_version):
                self.server.version = server_version
                self.server.received.clear()
                client = await self.connected()
                self.assertEqual(client.protocol_version, expected)
                self.assertEqual(
                    self.server.received[:2],
                    [(0, 50, b"open-synapse\x00"), (0, 40, struct.pack("<I", 5))],
                )
                await client.close()

    async def test_list_controllers_returns_the_speaker(self) -> None:
        client = await self.connected()
        controllers = await client.list_controllers()
        self.assertEqual(
            controllers,
            (
                OrgbController(
                    0,
                    "Razer Leviathan V2 X",
                    "Razer",
                    "Razer Device, Black",
                    "v1.7",
                    "SPEAKERFAKE0001",
                    "HID: /dev/hidraw13",
                    0,
                    FIXTURE_MODES,
                ),
            ),
        )
        self.assertIn((0, 1, struct.pack("<I", 5)), self.server.received)

    async def test_update_mode_sends_the_hand_built_packet(self) -> None:
        client = await self.connected()
        static = dataclasses.replace(FIXTURE_MODES[2], colors=((0, 255, 0),), brightness=255)
        await client.update_mode(0, static)
        _, _, body = await self.server.wait_for(1101)
        self.assertEqual(body, STATIC_GREEN_BODY)
        self.assertEqual(self.server.received[-1][:2], (0, 1101))

    async def test_update_mode_addresses_the_controller_index(self) -> None:
        client = await self.connected()
        await client.update_mode(3, FIXTURE_MODES[1])
        device, packet_id, _ = await self.server.wait_for(1101)
        self.assertEqual((device, packet_id), (3, 1101))

    async def test_empty_list_is_returned_once_filled_after_list_updated(self) -> None:
        self.server.controllers = []
        client = await self.connected()
        task = asyncio.create_task(client.list_controllers())
        await self.server.wait_for(0)
        self.server.controllers = [leviathan_body()]
        self.server.broadcast_list_updated()
        controllers = await asyncio.wait_for(task, 2)
        self.assertEqual([c.name for c in controllers], ["Razer Leviathan V2 X"])

    async def test_list_stays_empty_when_nothing_is_detected(self) -> None:
        self.server.controllers = []
        client = await self.connected(timeout=0.2)
        self.assertEqual(await client.list_controllers(), ())

    async def test_empty_list_that_keeps_changing_raises_the_typed_unstable_error(self) -> None:
        self.server.controllers = []
        client = await self.connected()
        task = asyncio.create_task(client.list_controllers())
        while not task.done():
            self.server.broadcast_list_updated()
            await asyncio.sleep(0.02)
        with self.assertRaises(OpenRgbListUnstableError) as raised:
            task.result()
        self.assertEqual(str(raised.exception), "OpenRGB device list keeps changing")
        self.assertIsInstance(raised.exception, OpenRgbError)

    async def test_list_updated_between_request_and_reply_is_skipped_and_refetched(self) -> None:
        client = await self.connected()
        fired: list[int] = []
        client.add_list_changed_listener(lambda: fired.append(1))
        self.server.before_reply[1] = packet(0, 100)
        controllers = await client.list_controllers()
        self.assertEqual([c.name for c in controllers], ["Razer Leviathan V2 X"])
        self.assertEqual(fired, [1])
        self.assertEqual(self.server.ids().count(1), 2)

    async def test_frame_over_the_cap_raises_and_closes_without_reading_the_body(self) -> None:
        client = await self.connected()
        self.server.before_reply[0] = b"ORGB" + struct.pack("<III", 0, 7, MAX_FRAME_BODY + 1)
        with self.assertRaisesRegex(OpenRgbError, "cap"):
            await client.list_controllers()
        await self.wait_server_dropped()

    async def test_truncated_frame_raises_and_closes(self) -> None:
        client = await self.connected()
        self.server.silent_ids.add(0)
        task = asyncio.create_task(client.list_controllers())
        await self.server.wait_for(0)
        self.server.send(b"ORGB" + struct.pack("<III", 0, 0, 100) + b"x" * 10)
        self.server.drop_clients()
        with self.assertRaisesRegex(OpenRgbError, "truncated"):
            await asyncio.wait_for(task, 2)

    async def test_bad_magic_raises(self) -> None:
        client = await self.connected()
        self.server.before_reply[0] = b"XXXX" + struct.pack("<III", 0, 0, 0)
        with self.assertRaisesRegex(OpenRgbError, "magic"):
            await client.list_controllers()

    async def test_unanswered_request_raises_and_closes(self) -> None:
        client = await self.connected(timeout=0.2)
        self.server.silent_ids.add(0)
        with self.assertRaisesRegex(OpenRgbError, "timed out"):
            await client.list_controllers()
        await self.wait_server_dropped()

    async def test_unanswered_handshake_raises(self) -> None:
        self.server.silent_ids.add(40)
        with self.assertRaisesRegex(OpenRgbError, "timed out"):
            await self.make_client(0.2).connect()

    async def test_malformed_controller_data_raises(self) -> None:
        for name, data in (
            ("size mismatch", leviathan_body()[:-4]),
            ("ends inside the name", struct.pack("<I", 8) + b"\x00" * 4),
            ("string longer than data", struct.pack("<I", 14) + b"\x00" * 4 + b"\xff\xff" + b"\x00" * 4),
        ):
            with self.subTest(name):
                self.server.controllers = [data]
                client = await self.connected()
                with self.assertRaisesRegex(OpenRgbError, "OpenRGB"):
                    await client.list_controllers()
                await client.close()

    async def test_absurd_controller_count_raises(self) -> None:
        self.server.controllers = [b""] * 257
        client = await self.connected()
        with self.assertRaisesRegex(OpenRgbError, "257"):
            await client.list_controllers()

    async def test_unreachable_server_raises(self) -> None:
        await self.server.stop()
        with self.assertRaisesRegex(OpenRgbError, "cannot connect"):
            await self.make_client().connect()

    async def test_rescan_sends_packet_140_and_listener_fires_on_broadcast(self) -> None:
        client = await self.connected()
        updated = asyncio.Event()
        client.add_list_changed_listener(updated.set)
        await client.rescan()
        self.assertEqual(await self.server.wait_for(140), (0, 140, b""))
        self.server.broadcast_list_updated()
        await asyncio.wait_for(updated.wait(), 2)

    async def test_failing_listener_does_not_stop_the_reader(self) -> None:
        client = await self.connected()

        def boom() -> None:
            raise RuntimeError("listener bug")

        client.add_list_changed_listener(boom)
        with self.assertLogs("open_synapse.openrgb", "ERROR"):
            self.server.broadcast_list_updated()
            await asyncio.sleep(0.1)
        self.assertEqual(len(await client.list_controllers()), 1)

    async def test_reconnects_after_the_server_restarts(self) -> None:
        client = await self.connected()
        self.assertEqual(len(await client.list_controllers()), 1)
        await self.server.restart()
        controllers = ()
        for _ in range(2):  # the first call may be the one that notices the dead socket
            try:
                controllers = await client.list_controllers()
                break
            except OpenRgbError:
                continue
        self.assertEqual(len(controllers), 1)
        self.assertEqual(self.server.connections, 2)

    async def test_closed_client_refuses_requests_until_connected_again(self) -> None:
        client = await self.connected()
        await client.close()
        with self.assertRaisesRegex(OpenRgbError, "closed"):
            await client.list_controllers()
        await client.connect()
        self.assertEqual(len(await client.list_controllers()), 1)

    async def test_cancelled_handshake_leaves_no_half_open_connection(self) -> None:
        self.server.silent_ids.add(40)
        client = self.make_client()
        task = asyncio.create_task(client.connect())
        await self.server.wait_for(40)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.server.silent_ids.clear()
        self.addAsyncCleanup(client.close)
        self.assertEqual(len(await client.list_controllers()), 1)
        self.assertEqual(self.server.connections, 2)
        self.assertEqual(client.protocol_version, 5)

    async def test_cancelling_a_closing_task_is_not_swallowed(self) -> None:
        client = await self.connected()
        closing = asyncio.create_task(client.close())
        await asyncio.sleep(0)  # close() is now waiting for the reader task to finish
        closing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await closing

    async def start_empty_list_wait(self) -> tuple[OpenRgbClient, asyncio.Task[tuple[OrgbController, ...]]]:
        self.server.controllers = []
        client = await self.connected(timeout=30.0)
        task = asyncio.create_task(client.list_controllers())
        await self.server.wait_for(0)
        await asyncio.sleep(0.05)  # past the count reply, into the list-change wait
        return client, task

    async def test_close_interrupts_a_pending_list_wait_promptly(self) -> None:
        client, task = await self.start_empty_list_wait()
        await asyncio.wait_for(client.close(), 1)
        with self.assertRaises(OpenRgbError):
            await asyncio.wait_for(task, 1)

    async def test_connection_loss_during_list_wait_raises_instead_of_returning_empty(self) -> None:
        _, task = await self.start_empty_list_wait()
        self.server.drop_clients()
        with self.assertRaises(OpenRgbError):
            await asyncio.wait_for(task, 1)

    async def test_update_mode_is_not_blocked_by_a_pending_list_wait(self) -> None:
        client, task = await self.start_empty_list_wait()
        await asyncio.wait_for(client.update_mode(0, FIXTURE_MODES[1]), 1)
        await self.server.wait_for(1101)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    def test_controller_data_with_trailing_bytes_or_cut_at_a_field_boundary_is_rejected(self) -> None:
        def resized(body: bytes) -> bytes:
            return struct.pack("<I", len(body)) + body[4:]

        good = leviathan_body()
        self.assertEqual(parse_layout(0, resized(good), 5).controller.name, "Razer Leviathan V2 X")
        with self.assertRaisesRegex(OpenRgbError, "trailing"):
            parse_layout(0, resized(good + b"\x00"), 5)
        with self.assertRaisesRegex(OpenRgbError, "truncated"):
            parse_layout(0, resized(good[:-4]), 5)  # controller flags missing

    async def test_update_mode_rejects_out_of_range_values_without_sending(self) -> None:
        client = await self.connected()
        bad = {
            "colour": dataclasses.replace(FIXTURE_MODES[2], colors=((0, 256, 0),)),
            "brightness": dataclasses.replace(FIXTURE_MODES[2], brightness=-1),
            "flags": dataclasses.replace(FIXTURE_MODES[2], flags=2**32),
            "index": dataclasses.replace(FIXTURE_MODES[2], index=2**31),
        }
        for field, mode in bad.items():
            with self.subTest(field), self.assertRaisesRegex(OpenRgbError, field):
                await client.update_mode(0, mode)
        with self.assertRaisesRegex(OpenRgbError, "controller"):
            await client.update_mode(-1, FIXTURE_MODES[1])
        self.assertNotIn(1101, self.server.ids())


if __name__ == "__main__":
    unittest.main()
