from __future__ import annotations

import asyncio
import copy
import json
import unittest

from open_synapse.audio import AudioAmbiguousError, AudioError, AudioState, LeviathanAudio

LEV = "alsa_output.usb-Razer_Razer_Leviathan_V2_X_000000000000000-01.analog-stereo"
DEFAULT = "alsa_output.usb-SteelSeries_Arctis_Nova_Pro_Wireless-00.analog-stereo"


def _sink(index, name, vid, pid, percent=40, mute=False):
    value = round(65536 * percent / 100)
    chan = {"value": value, "value_percent": f"{percent}%", "db": "0.00 dB"}
    return {
        "index": index,
        "state": "SUSPENDED",
        "name": name,
        "description": name + " desc",
        "driver": "PipeWire",
        "mute": mute,
        "volume": {"front-left": dict(chan), "front-right": dict(chan)},
        "balance": 0.0,
        "base_volume": {"value": 65536, "value_percent": "100%", "db": "0.00 dB"},
        "properties": {"device.vendor.id": vid, "device.product.id": pid},
    }


def _world():
    return [
        _sink(62, "alsa_output.pci-0000_2b_00.1.hdmi-stereo", "0x10de", "0x22bc"),
        _sink(65, DEFAULT, "0x1038", "0x12e5", 35),
        _sink(1992, LEV, "0x1532", "0x054a", 45),
    ]


class FakePactl:
    """Fake runner holding sinks; records every argument list."""

    def __init__(self, sinks=None):
        self.sinks = sinks if sinks is not None else _world()
        self.calls: list[list[str]] = []

    @property
    def writes(self):
        return [c for c in self.calls if c[0].startswith("set-")]

    async def __call__(self, args):
        args = list(args)
        self.calls.append(args)
        if args == ["-f", "json", "list", "sinks"]:
            return json.dumps(self.sinks)
        if args[0] == "set-sink-volume":
            sink = next(s for s in self.sinks if s["name"] == args[1])
            values = args[2:]
            channels = list(sink["volume"].values())
            if len(values) == 1:
                values = values * len(channels)
            assert len(values) == len(channels), "pactl needs one value or one per channel"
            for ch, text in zip(channels, values):
                raw = round(65536 * int(text[:-1]) / 100) if text.endswith("%") else int(text)
                ch["value"] = raw
                ch["value_percent"] = f"{round(raw * 100 / 65536)}%"
            return ""
        if args[0] == "set-sink-mute":
            sink = next(s for s in self.sinks if s["name"] == args[1])
            sink["mute"] = args[2] == "1"
            return ""
        raise AssertionError(f"unexpected pactl call {args}")


def run(coro):
    return asyncio.run(coro)


async def _setup(fake):
    audio = LeviathanAudio(fake)
    found = await audio.discover()
    return audio, found[0]["path"]


class AudioTests(unittest.TestCase):
    def test_discover_matches_by_usb_identity_only(self):
        fake = FakePactl()
        found = run(LeviathanAudio(fake).discover())
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["percent"], found[0]["muted"]), (45, False))
        self.assertEqual(fake.writes, [])

    def test_renamed_sink_still_matched_by_identity(self):
        fake = FakePactl()
        fake.sinks[2]["name"] = "something.else"
        found = run(LeviathanAudio(fake).discover())
        self.assertEqual(len(found), 1)

    def test_volume_write_targets_exact_sink_by_name_and_reads_back(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            return await audio.set_volume(path, 30)

        state = run(go())
        self.assertEqual(state, AudioState(30, False))
        self.assertEqual(fake.writes, [["set-sink-volume", LEV, "30%"]])
        self.assertEqual(fake.sinks[1]["volume"]["front-left"]["value_percent"], "35%")
        self.assertNotIn("set-default-sink", [c[0] for c in fake.calls])

    def test_mute_keeps_volume_and_touches_only_speaker(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            return await audio.set_muted(path, True), await audio.set_muted(path, False)

        muted, unmuted = run(go())
        self.assertEqual(muted, AudioState(45, True))
        self.assertEqual(unmuted, AudioState(45, False))
        self.assertEqual(
            fake.writes,
            [["set-sink-mute", LEV, "1"], ["set-sink-mute", LEV, "0"]],
        )
        self.assertFalse(fake.sinks[1]["mute"])

    def test_boundaries_accepted(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            return [await audio.set_volume(path, 0), await audio.set_volume(path, 100)]

        a, b = run(go())
        self.assertEqual((a.percent, b.percent), (0, 100))

    def test_invalid_volume_writes_nothing(self):
        for bad in (-1, 101, 150, 45.5, "50", None, True):
            fake = FakePactl()

            async def go():
                audio, path = await _setup(fake)
                n = len(fake.calls)
                with self.assertRaises(AudioError):
                    await audio.set_volume(path, bad)
                self.assertEqual(len(fake.calls), n, bad)

            run(go())
            self.assertEqual(fake.writes, [])

    def test_non_bool_mute_rejected(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            with self.assertRaises(AudioError):
                await audio.set_muted(path, 1)

        run(go())
        self.assertEqual(fake.writes, [])

    def test_unknown_path_cannot_target_other_sink(self):
        fake = FakePactl()

        async def go():
            audio, _ = await _setup(fake)
            for p in (DEFAULT, "pulse:sink:" + DEFAULT, "", "pulse:sink:-x"):
                with self.assertRaises(AudioError):
                    await audio.set_volume(p, 10)

        run(go())
        self.assertEqual(fake.writes, [])

    def test_missing_sink_writes_nothing(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            del fake.sinks[2]
            with self.assertRaises(AudioError):
                await audio.set_volume(path, 10)
            with self.assertRaises(AudioError):
                await audio.get_audio(path)

        run(go())
        self.assertEqual(fake.writes, [])
        self.assertEqual(run(LeviathanAudio(fake).discover()), [])

    def test_ambiguous_sink_writes_nothing(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            dup = copy.deepcopy(fake.sinks[2])
            dup["index"], dup["name"] = 2000, "other.leviathan"
            fake.sinks.append(dup)
            with self.assertRaises(AudioError):
                await audio.set_muted(path, True)

        run(go())
        self.assertEqual(fake.writes, [])

    def test_reenumeration_does_not_retarget(self):
        for new_index, new_name in ((2100, LEV), (1992, LEV + ".2"), (2100, LEV + ".2")):
            fake = FakePactl()

            async def go():
                audio, path = await _setup(fake)
                fake.sinks[2]["index"] = new_index
                fake.sinks[2]["name"] = new_name
                with self.assertRaises(AudioError):
                    await audio.set_volume(path, 10)
                # After a fresh discover the new identity works.
                found = await audio.discover()
                return await audio.set_volume(found[0]["path"], 10)

            self.assertEqual(run(go()).percent, 10)
            self.assertEqual(fake.writes, [["set-sink-volume", new_name, "10%"]])

    def test_pactl_missing_is_speaker_scoped_error(self):
        async def broken(args):
            raise AudioError("pactl is not installed")

        with self.assertRaises(AudioError):
            run(LeviathanAudio(broken).discover())

    def test_invalid_json_is_error(self):
        async def junk(args):
            return "not json"

        with self.assertRaises(AudioError):
            run(LeviathanAudio(junk).discover())


class AmbiguityAndBalanceTests(unittest.TestCase):
    def test_two_matching_sinks_raise_a_distinct_ambiguity_error(self):
        fake = FakePactl()
        dup = copy.deepcopy(fake.sinks[2])
        dup["index"], dup["name"] = 2000, "other.leviathan"
        fake.sinks.append(dup)
        with self.assertRaises(AudioAmbiguousError):
            run(LeviathanAudio(fake).discover())
        self.assertEqual(fake.writes, [])

    def _unequal(self, fake, left, right):
        for name, pct in (("front-left", left), ("front-right", right)):
            fake.sinks[2]["volume"][name].update(value=round(65536 * pct / 100), value_percent=f"{pct}%")

    def test_volume_keeps_the_left_right_balance(self):
        fake = FakePactl()
        self._unequal(fake, 40, 20)

        async def go():
            audio, path = await _setup(fake)
            return await audio.set_volume(path, 80)

        self.assertEqual(run(go()).percent, 80)
        left, right = (fake.sinks[2]["volume"][c]["value"] for c in ("front-left", "front-right"))
        self.assertAlmostEqual(right / left, 0.5, places=3)

    def test_balance_survives_a_very_low_volume_and_a_raise(self):
        fake = FakePactl()
        self._unequal(fake, 40, 20)

        async def go():
            audio, path = await _setup(fake)
            await audio.set_volume(path, 1)
            low = [c["value"] for c in fake.sinks[2]["volume"].values()]
            await audio.set_volume(path, 80)
            return low

        low = run(go())
        self.assertTrue(all(value > 0 for value in low))
        left, right = (fake.sinks[2]["volume"][c]["value"] for c in ("front-left", "front-right"))
        self.assertAlmostEqual(right / left, 0.5, delta=0.01)
        self.assertEqual(fake.sinks[2]["volume"]["front-left"]["value_percent"], "80%")

    def test_balance_survives_a_round_trip_through_zero(self):
        fake = FakePactl()
        self._unequal(fake, 40, 20)

        async def go():
            audio, path = await _setup(fake)
            await audio.set_volume(path, 0)
            await audio.set_volume(path, 60)

        run(go())
        left, right = (fake.sinks[2]["volume"][c]["value"] for c in ("front-left", "front-right"))
        self.assertAlmostEqual(right / left, 0.5, delta=0.01)
        self.assertEqual(fake.sinks[2]["volume"]["front-left"]["value_percent"], "60%")

    def test_volume_args_hold_the_contract_for_every_request(self):
        from open_synapse.audio import _volume_args

        sink = {"volume": {"l": {"value": 26214}, "r": {"value": 13107}}}
        for percent in range(0, 101):
            args = _volume_args(sink, percent)
            if percent == 0:
                self.assertEqual(args, ["0%"])
                continue
            raws = [int(a) for a in args]
            self.assertEqual(round(max(raws) * 100 / 65536), percent)
            self.assertLessEqual(max(raws), 65536)
            self.assertTrue(all(raw > 0 for raw in raws))

    def test_balance_remembered_for_zero_is_dropped_after_external_changes(self):
        fake = FakePactl()
        self._unequal(fake, 40, 20)

        async def go():
            audio, path = await _setup(fake)
            await audio.set_volume(path, 70)          # app write on a 40/20 sink
            self._unequal(fake, 50, 50)               # user recentres in another mixer
            await audio.get_audio(path)               # the app sees the audible sink
            self._unequal(fake, 0, 0)                 # user lowers to 0 outside the app
            await audio.set_volume(path, 50)

        run(go())
        self.assertEqual(fake.writes[-1][2:], ["50%"])

    def test_balance_saved_by_the_app_at_zero_is_dropped_once_the_sink_is_audible_again(self):
        fake = FakePactl()
        self._unequal(fake, 40, 20)

        async def go():
            audio, path = await _setup(fake)
            await audio.set_volume(path, 0)           # app saves the 40/20 balance
            self._unequal(fake, 50, 50)               # the user raises and recentres elsewhere
            await audio.get_audio(path)
            self._unequal(fake, 0, 0)                 # ... then lowers to 0 outside the app
            await audio.set_volume(path, 50)

        run(go())
        self.assertEqual(fake.writes[-1][2:], ["50%"])

    def test_an_audible_quiet_channel_never_rounds_to_silence(self):
        from open_synapse.audio import _volume_args

        sink = {"volume": {"l": {"value": 65536}, "r": {"value": 10}}}
        raws = [int(a) for a in _volume_args(sink, 1)]
        self.assertEqual(raws[0], round(65536 / 100))
        self.assertGreater(raws[1], 0)

    def test_equal_channels_use_a_single_value(self):
        fake = FakePactl()

        async def go():
            audio, path = await _setup(fake)
            await audio.set_volume(path, 30)

        run(go())
        self.assertEqual(fake.writes[0][2:], ["30%"])


if __name__ == "__main__":
    unittest.main()
