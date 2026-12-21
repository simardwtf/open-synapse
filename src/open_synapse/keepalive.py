"""Keep the Razer Leviathan V2 X awake with an inaudible tone.

The speaker powers itself off when idle: on the author's PC it dropped off USB
46 minutes after each reappearance, whatever its lighting did. A continuous 20 Hz
sine at about -54 dBFS gives it a live stream instead of digital silence and
keeps it on much longer, but not indefinitely: in one run it stayed on for 2 h
34 min and then still dropped off USB while the tone was playing. This runs as
its own user service
(``open-synapse speaker-keepalive``); the daemon never plays audio.

The tone goes only to the Leviathan's sink, by USB identity, through ``pw-cat``.
It never changes the default output or any volume.
"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Protocol

from .audio import _is_leviathan

LOG = logging.getLogger(__name__)

RATE = 48000
FREQUENCY_HZ = 20
LEVEL = 0.002  # fraction of full scale: about -54 dBFS
AMPLITUDE = round(LEVEL * 32767)
CHUNK_SECONDS = 0.1
LEAD_SECONDS = 0.5  # audio kept queued ahead of real time
POLL_SECONDS = 10.0  # how often the speaker is looked up while streaming or absent
RESTART_SECONDS = 5.0  # pause after a pw-cat run ends, so a failing one cannot spin
TICK_SECONDS = 0.05
COMMAND_TIMEOUT = 5.0


def _tone_chunk() -> bytes:
    """100 ms of 20 Hz stereo s16le holding whole periods, so repeats are gapless."""

    frames = round(RATE * CHUNK_SECONDS)
    samples = bytearray()
    for n in range(frames):
        value = round(AMPLITUDE * math.sin(2 * math.pi * FREQUENCY_HZ * n / RATE))
        samples += struct.pack("<hh", value, value)
    return bytes(samples)


TONE_CHUNK = _tone_chunk()
_CHUNK_FRAMES = len(TONE_CHUNK) // 4


def find_sink_name(pactl_json: str) -> str | None:
    """Name of the one Leviathan sink in ``pactl -f json list sinks``, else ``None``.

    Zero or several matches, garbage output, or a name that could be read as a
    command-line option all give ``None``: the tone is never sent on a guess.
    """

    try:
        sinks = json.loads(pactl_json)
    except ValueError:
        return None
    if not isinstance(sinks, list):
        return None
    matches = [sink for sink in sinks if _is_leviathan(sink)]
    if len(matches) != 1:
        return None
    name = matches[0].get("name")
    if not isinstance(name, str) or not name or name.startswith("-"):
        return None
    return name


def _list_sinks() -> str | None:
    try:
        done = subprocess.run(
            ["pactl", "-f", "json", "list", "sinks"],
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def current_sink() -> str | None:
    text = _list_sinks()
    return None if text is None else find_sink_name(text)


class Child(Protocol):
    def poll(self) -> int | None: ...

    def write(self, data: bytes) -> int:
        """Hand over as much of ``data`` as fits without blocking; return the count."""

    def stop(self) -> None: ...


class PwCat:
    """A ``pw-cat`` playback process fed through a non-blocking pipe."""

    def __init__(self, target: str) -> None:
        self._process = subprocess.Popen(
            [
                "pw-cat",
                "-p",
                "--raw",
                "--rate",
                str(RATE),
                "--channels",
                "2",
                "--format",
                "s16",
                "--target",
                target,
                "-",
            ],
            stdin=subprocess.PIPE,
        )
        assert self._process.stdin is not None
        self._fd = self._process.stdin.fileno()
        flags = fcntl.fcntl(self._fd, fcntl.F_GETFL)
        fcntl.fcntl(self._fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    def poll(self) -> int | None:
        return self._process.poll()

    def write(self, data: bytes) -> int:
        try:
            return os.write(self._fd, data)
        except BlockingIOError:
            return 0
        except BrokenPipeError:
            return len(data)  # the process is gone; poll() reports it

    def stop(self) -> None:
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        self._process.terminate()
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()


def stream(
    child: Child,
    name: str,
    *,
    find: Callable[[], str | None] = current_sink,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Feed the tone in real time until ``child`` exits or the sink changes or goes."""

    start = clock()
    next_check = start + POLL_SECONDS
    queued_frames = 0
    pending = memoryview(b"")
    while child.poll() is None:
        now = clock()
        if now >= next_check:
            if find() != name:
                return
            next_check = now + POLL_SECONDS
        if not pending and queued_frames / RATE - (now - start) < LEAD_SECONDS:
            pending = memoryview(TONE_CHUNK)
            queued_frames += _CHUNK_FRAMES
        if pending:
            pending = pending[child.write(pending) :]
        sleep(TICK_SECONDS)


def serve(
    *,
    find: Callable[[], str | None] = current_sink,
    spawn: Callable[[str], Child] = PwCat,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Run forever: stream while the speaker exists, wait while it does not."""

    while True:
        name = find()
        if name is None:
            sleep(POLL_SECONDS)
            continue
        LOG.info("keeping %s awake", name)
        child = spawn(name)
        try:
            stream(child, name, find=find, clock=clock, sleep=sleep)
        finally:
            child.stop()
        sleep(RESTART_SECONDS)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if shutil.which("pw-cat") is None or shutil.which("pactl") is None:
        print("open-synapse speaker-keepalive needs pw-cat and pactl (pipewire)", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        serve()
    except KeyboardInterrupt:
        pass
    return 0


__all__ = ["TONE_CHUNK", "find_sink_name", "main", "serve", "stream"]
