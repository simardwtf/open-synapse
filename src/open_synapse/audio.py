"""Volume and mute for the Razer Leviathan V2 X through the desktop sound server.

The speaker's sink is found by USB identity in ``pactl -f json list sinks``.
Writes use targeted ``pactl set-sink-volume``/``set-sink-mute`` on that sink's
name, are read back, and never touch the default sink or any other device.
Callers only ever pass the opaque path handed out by :meth:`LeviathanAudio.discover`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

LOG = logging.getLogger(__name__)

VENDOR_ID = "0x1532"
PRODUCT_ID = "0x054a"
PATH_PREFIX = "pulse:sink:"
COMMAND_TIMEOUT = 5.0
MAX_OUTPUT_BYTES = 8 * 1024 * 1024

Runner = Callable[[Sequence[str]], Awaitable[str]]
"""Runs one argument list (no shell) and returns stdout; raises on failure."""


class AudioError(RuntimeError):
    """Speaker-scoped audio failure (missing pactl, not connected, stale, ambiguous)."""


class AudioAmbiguousError(AudioError):
    """More than one sink matches the Leviathan identity; nothing is guessed."""


@dataclass(frozen=True, slots=True)
class AudioState:
    percent: int
    muted: bool


async def run_pactl(args: Sequence[str]) -> str:
    """Run ``pactl`` with a timeout; argument list only."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "pactl",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise AudioError("pactl is not installed") from exc
    except OSError as exc:
        raise AudioError(f"cannot run pactl: {exc}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), COMMAND_TIMEOUT)
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise AudioError("pactl timed out") from exc
    if proc.returncode != 0:
        detail = err.decode(errors="replace").strip()[:200]
        raise AudioError(f"pactl failed ({proc.returncode}): {detail}")
    if len(out) > MAX_OUTPUT_BYTES:
        raise AudioError("pactl output too large")
    return out.decode(errors="replace")


def _percent(sink: Mapping[str, object]) -> int:
    volume = sink.get("volume")
    if not isinstance(volume, Mapping) or not volume:
        raise AudioError("sink reports no volume")
    values: list[int] = []
    for channel in volume.values():
        text = channel.get("value_percent") if isinstance(channel, Mapping) else None
        match = re.fullmatch(r"\s*(\d+)%\s*", text) if isinstance(text, str) else None
        if match is None:
            raise AudioError("sink reports an unreadable volume")
        values.append(int(match.group(1)))
    return max(values)


def _state(sink: Mapping[str, object]) -> AudioState:
    muted = sink.get("mute")
    if not isinstance(muted, bool):
        raise AudioError("sink reports an unreadable mute state")
    return AudioState(_percent(sink), muted)


def _serial(sink: Mapping[str, object]) -> str | None:
    props = sink.get("properties")
    serial = props.get("device.serial") if isinstance(props, Mapping) else None
    return serial if isinstance(serial, str) and serial.strip() else None


def _is_leviathan(sink: object) -> bool:
    if not isinstance(sink, Mapping):
        return False
    props = sink.get("properties")
    return (
        isinstance(props, Mapping)
        and props.get("device.vendor.id") == VENDOR_ID
        and props.get("device.product.id") == PRODUCT_ID
    )


def _volume_args(sink: Mapping[str, object], percent: int) -> list[str]:
    """Target percent for the loudest channel, keeping the left/right balance.

    Equal channels (the usual case) get one value; unequal ones get one scaled
    value per channel in the order pactl reported them.
    """

    volume = sink.get("volume")
    channels: list[int] = []
    if isinstance(volume, Mapping):
        for channel in volume.values():
            text = channel.get("value_percent") if isinstance(channel, Mapping) else None
            match = re.fullmatch(r"\s*(\d+)%\s*", text) if isinstance(text, str) else None
            if match is None:
                return [f"{percent}%"]
            channels.append(int(match.group(1)))
    loudest = max(channels, default=0)
    if len(set(channels)) <= 1 or loudest == 0:
        return [f"{percent}%"]
    return [f"{round(value * percent / loudest)}%" for value in channels]


class LeviathanAudio:
    """Controller for the one Leviathan V2 X sink."""

    def __init__(self, runner: Runner = run_pactl) -> None:
        self._runner = runner
        self._lock = asyncio.Lock()
        self._known: dict[str, tuple[str, int]] = {}
        """Handed-out path -> (sink name, sink index) at match time."""

    async def _list(self) -> list[Mapping[str, object]]:
        raw = await self._runner(["-f", "json", "list", "sinks"])
        try:
            sinks = json.loads(raw)
        except ValueError as exc:
            raise AudioError("pactl returned invalid JSON") from exc
        if not isinstance(sinks, list):
            raise AudioError("pactl returned an unexpected sink list")
        return [s for s in sinks if _is_leviathan(s)]

    @staticmethod
    def _identity(sink: Mapping[str, object]) -> tuple[str, int]:
        name, index = sink.get("name"), sink.get("index")
        if not isinstance(name, str) or not name or name.startswith("-"):
            raise AudioError("speaker sink has no usable name")
        if not isinstance(index, int) or isinstance(index, bool):
            raise AudioError("speaker sink has no usable index")
        return name, index

    async def _match_one(self) -> Mapping[str, object]:
        matches = await self._list()
        if not matches:
            raise AudioError("Razer Leviathan V2 X audio is not connected")
        if len(matches) > 1:
            raise AudioError("more than one Leviathan V2 X sink matches; refusing to guess")
        return matches[0]

    async def discover(self) -> Sequence[Mapping[str, object]]:
        async with self._lock:
            try:
                matches = await self._list()
            except AudioError:
                self._known.clear()
                raise
            self._known.clear()
            if len(matches) > 1:
                raise AudioAmbiguousError("more than one Leviathan V2 X sink matches; refusing to guess")
            if not matches:
                return []
            sink = matches[0]
            name, index = self._identity(sink)
            path = PATH_PREFIX + name
            self._known[path] = (name, index)
            state = _state(sink)
            return [
                {
                    "path": path,
                    "name": str(sink.get("description") or "Razer Leviathan V2 X"),
                    "percent": state.percent,
                    "muted": state.muted,
                    "serial": _serial(sink),
                }
            ]

    async def _resolve(self, path: str) -> tuple[str, Mapping[str, object]]:
        known = self._known.get(path) if isinstance(path, str) else None
        if known is None:
            raise AudioError("unknown audio device path")
        sink = await self._match_one()
        if self._identity(sink) != known:
            raise AudioError("speaker was re-enumerated; refresh devices and retry")
        return known[0], sink

    async def get_audio(self, path: str) -> AudioState:
        async with self._lock:
            _, sink = await self._resolve(path)
            return _state(sink)

    async def set_volume(self, path: str, percent: int) -> AudioState:
        if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
            raise AudioError("volume must be an integer from 0 to 100")
        async with self._lock:
            name, sink = await self._resolve(path)
            await self._runner(["set-sink-volume", name, *_volume_args(sink, percent)])
            return await self._readback(path)

    async def set_muted(self, path: str, muted: bool) -> AudioState:
        if not isinstance(muted, bool):
            raise AudioError("muted must be a boolean")
        async with self._lock:
            name, _ = await self._resolve(path)
            await self._runner(["set-sink-mute", name, "1" if muted else "0"])
            return await self._readback(path)

    async def _readback(self, path: str) -> AudioState:
        _, sink = await self._resolve(path)
        return _state(sink)
