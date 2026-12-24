from __future__ import annotations

import json
import struct
import unittest
from collections.abc import Callable

from open_synapse import keepalive

LEV = "alsa_output.usb-Razer_Razer_Leviathan_V2_X_000000000000000-01.analog-stereo"


def _sink(name: str, vid: str = "0x1532", pid: str = "0x054a") -> dict[str, object]:
    return {"name": name, "properties": {"device.vendor.id": vid, "device.product.id": pid}}


def _listing(*sinks: dict[str, object]) -> str:
    return json.dumps(list(sinks))


class FindSinkTests(unittest.TestCase):
    def test_picks_the_leviathan_by_usb_identity(self) -> None:
        text = _listing(
            _sink("alsa_output.pci-hdmi", "0x1111", "0x0001"),
            _sink(LEV),
            _sink("alsa_output.usb-Example_Headset", "0x2222", "0x0002"),
        )
        self.assertEqual(keepalive.find_sink_name(text), LEV)

    def test_no_speaker_gives_none(self) -> None:
        self.assertIsNone(keepalive.find_sink_name(_listing(_sink("hdmi", "0x1111", "0x0001"))))

    def test_two_speakers_is_ambiguous_so_none(self) -> None:
        self.assertIsNone(keepalive.find_sink_name(_listing(_sink(LEV), _sink(LEV + "2"))))

    def test_unusable_names_and_garbage_give_none(self) -> None:
        self.assertIsNone(keepalive.find_sink_name(_listing(_sink("-evil-option"))))
        self.assertIsNone(keepalive.find_sink_name(_listing(_sink(""))))
        self.assertIsNone(keepalive.find_sink_name("not json"))
        self.assertIsNone(keepalive.find_sink_name(json.dumps({"name": LEV})))


class ToneTests(unittest.TestCase):
    def setUp(self) -> None:
        frames = len(keepalive.TONE_CHUNK) // 4
        self.samples = struct.unpack(f"<{frames * 2}h", keepalive.TONE_CHUNK)

    def test_chunk_is_100_ms_of_48k_stereo_s16(self) -> None:
        self.assertEqual(len(keepalive.TONE_CHUNK), 4800 * 4)

    def test_both_channels_carry_the_same_samples(self) -> None:
        self.assertEqual(self.samples[0::2], self.samples[1::2])

    def test_level_is_about_minus_54_dbfs_and_never_silent(self) -> None:
        peak = max(abs(s) for s in self.samples)
        # 0.2 % of full scale is 65.5 of 32767, which rounds to 66 (about -53.9 dBFS).
        self.assertEqual(peak, 66)

    def test_is_a_20_hz_sine_with_no_dc_and_no_gap_when_repeated(self) -> None:
        left = self.samples[0::2]
        self.assertEqual(left[0], 0)
        # 48000 / 20 = 2400 frames per period; a quarter period in is the peak.
        self.assertEqual(left[600], 66)
        self.assertEqual(left[1800], -66)
        self.assertEqual(sum(left), 0)
        # The chunk holds whole periods, so repeating it is phase-continuous.
        self.assertEqual(len(left) % 2400, 0)
        self.assertEqual(left[2400:2410], left[0:10])


class FakeChild:
    """Stands in for the pw-cat process; accepts at most ``room`` bytes per write."""

    def __init__(self, room: int = 1 << 30) -> None:
        self.exit_code: int | None = None
        self.room = room
        self.written = bytearray()
        self.stopped = False

    def poll(self) -> int | None:
        return self.exit_code

    def write(self, data: bytes) -> int:
        taken = data[: self.room]
        self.written += taken
        return len(taken)

    def stop(self) -> None:
        self.stopped = True


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        self.on_sleep: Callable[[], None] | None = None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()


class StreamTests(unittest.TestCase):
    def test_feeds_real_time_and_stays_half_a_second_ahead(self) -> None:
        clock = FakeClock()
        child = FakeChild()

        def end_after_four_seconds() -> None:
            if clock.now - 1000.0 >= 4.0:
                child.exit_code = 0

        clock.on_sleep = end_after_four_seconds
        keepalive.stream(child, LEV, find=lambda: LEV, clock=clock, sleep=clock.sleep)
        seconds_sent = len(child.written) / (48000 * 4)
        self.assertGreaterEqual(seconds_sent, 4.0)
        self.assertLessEqual(seconds_sent, 4.7)  # never more than the lead ahead

    def test_returns_and_stops_when_the_sink_goes_away(self) -> None:
        clock = FakeClock()
        child = FakeChild()
        answers = iter([LEV, None])
        keepalive.stream(child, LEV, find=lambda: next(answers), clock=clock, sleep=clock.sleep)
        self.assertFalse(child.stopped)  # stopping is the caller's job; stream just returns
        self.assertGreaterEqual(clock.now - 1000.0, keepalive.POLL_SECONDS)
        self.assertLess(clock.now - 1000.0, 2 * keepalive.POLL_SECONDS + 1)

    def test_partial_writes_keep_the_stream_gapless(self) -> None:
        clock = FakeClock()
        child = FakeChild(room=1000)

        def end_after_two_seconds() -> None:
            if clock.now - 1000.0 >= 2.0:
                child.exit_code = 1

        clock.on_sleep = end_after_two_seconds
        keepalive.stream(child, LEV, find=lambda: LEV, clock=clock, sleep=clock.sleep)
        data = bytes(child.written)
        self.assertTrue(data)
        # Whatever was accepted is a prefix of the repeated tone: nothing dropped.
        repeats = len(data) // len(keepalive.TONE_CHUNK) + 1
        self.assertEqual(data, (keepalive.TONE_CHUNK * repeats)[: len(data)])

    def test_a_different_sink_name_ends_the_stream(self) -> None:
        clock = FakeClock()
        child = FakeChild()
        keepalive.stream(child, LEV, find=lambda: LEV + "-new", clock=clock, sleep=clock.sleep)
        self.assertLess(clock.now - 1000.0, 2 * keepalive.POLL_SECONDS + 1)


class ServeTests(unittest.TestCase):
    def test_waits_without_spawning_while_there_is_no_speaker(self) -> None:
        clock = FakeClock()
        spawned: list[str] = []
        polls = 0

        def find() -> str | None:
            nonlocal polls
            polls += 1
            if polls > 3:
                raise StopIteration
            return None

        with self.assertRaises(StopIteration):
            keepalive.serve(find=find, spawn=lambda name: spawned.append(name), clock=clock, sleep=clock.sleep)
        self.assertEqual(spawned, [])
        self.assertEqual(clock.sleeps, [keepalive.POLL_SECONDS] * 3)

    def test_spawns_against_the_found_sink_and_always_stops_the_child(self) -> None:
        clock = FakeClock()
        children: list[FakeChild] = []
        names: list[str] = []
        finds = 0

        def find() -> str | None:
            nonlocal finds
            finds += 1
            if finds == 1:
                return LEV  # serve() looks the sink up before spawning
            if finds == 2:
                return None  # stream() sees it vanish
            raise StopIteration  # second round: end the test

        def spawn(name: str) -> FakeChild:
            names.append(name)
            child = FakeChild()
            children.append(child)
            return child

        with self.assertRaises(StopIteration):
            keepalive.serve(find=find, spawn=spawn, clock=clock, sleep=clock.sleep)
        self.assertEqual(names, [LEV])
        self.assertTrue(children[0].stopped)

    def test_a_child_that_dies_at_once_is_not_respawned_in_a_tight_loop(self) -> None:
        clock = FakeClock()
        spawns = 0

        def spawn(name: str) -> FakeChild:
            nonlocal spawns
            spawns += 1
            child = FakeChild()
            child.exit_code = 1
            if spawns >= 4:
                raise StopIteration
            return child

        with self.assertRaises(StopIteration):
            keepalive.serve(find=lambda: LEV, spawn=spawn, clock=clock, sleep=clock.sleep)
        # Three pauses between four attempts, each at least a second.
        self.assertGreaterEqual(clock.now - 1000.0, 3.0)


if __name__ == "__main__":
    unittest.main()
