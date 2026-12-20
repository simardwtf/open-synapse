"""Minimal asyncio client for the OpenRGB SDK server (indexed protocol, <= 5).

Only what the speaker backend needs: read controllers, send ``UPDATEMODE``,
request a rescan and observe ``DEVICE_LIST_UPDATED``. Everything read from the
socket is untrusted: frame bodies are capped, every parsed length is checked
against the bytes that are actually there, and every wait has a deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import NoReturn

LOGGER = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 16742
CLIENT_NAME = "open-synapse"
MAX_PROTOCOL_VERSION = 5
MAX_FRAME_BODY = 1024 * 1024
MAX_CONTROLLERS = 256
_LIST_ATTEMPTS = 5

_MAGIC = b"ORGB"
_HEADER = struct.Struct("<4sIII")

PACKET_REQUEST_CONTROLLER_COUNT = 0
PACKET_REQUEST_CONTROLLER_DATA = 1
PACKET_REQUEST_PROTOCOL_VERSION = 40
PACKET_SET_CLIENT_NAME = 50
PACKET_DEVICE_LIST_UPDATED = 100
PACKET_REQUEST_RESCAN_DEVICES = 140
PACKET_UPDATE_MODE = 1101

MODE_FLAG_SPEED = 1 << 0
MODE_FLAG_DIRECTION_LR = 1 << 1
MODE_FLAG_DIRECTION_UD = 1 << 2
MODE_FLAG_DIRECTION_HV = 1 << 3
MODE_FLAG_BRIGHTNESS = 1 << 4
MODE_FLAG_PER_LED_COLOR = 1 << 5
MODE_FLAG_MODE_SPECIFIC_COLOR = 1 << 6
MODE_FLAG_RANDOM_COLOR = 1 << 7

Color = tuple[int, int, int]

# Whether ``data_size`` in an UPDATEMODE body counts its own four bytes. The SDK
# document says "size of all data in packet"; verified against the real server
# in the hardware task. Change here only.
_UPDATE_DATA_SIZE_INCLUDES_PREFIX = True


class OpenRgbError(RuntimeError):
    """The OpenRGB server is unreachable, misbehaving or sent malformed data."""


class OpenRgbListUnstableError(OpenRgbError):
    """The device list kept changing while it was being read; retry later."""


@dataclass(frozen=True, slots=True)
class OrgbMode:
    index: int
    name: str
    value: int
    flags: int
    speed_min: int
    speed_max: int
    brightness_min: int
    brightness_max: int
    colors_min: int
    colors_max: int
    speed: int
    brightness: int
    direction: int
    color_mode: int
    colors: tuple[Color, ...]


@dataclass(frozen=True, slots=True)
class OrgbController:
    index: int
    name: str
    vendor: str
    description: str
    version: str
    serial: str
    location: str
    active_mode: int
    modes: tuple[OrgbMode, ...]


@dataclass(frozen=True, slots=True)
class OrgbZone:
    name: str
    leds_count: int


@dataclass(frozen=True, slots=True)
class OrgbLayout:
    """A controller plus the zone and LED structure the SDK reports for it."""

    controller: OrgbController
    zones: tuple[OrgbZone, ...]
    led_names: tuple[str, ...]


class _Stale(Exception):
    """The device list changed while a multi-packet read was in progress."""


class _Reader:
    """Bounds-checked cursor over an untrusted byte string."""

    __slots__ = ("_data", "_pos")

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def take(self, count: int) -> bytes:
        end = self._pos + count
        if count < 0 or end > len(self._data):
            raise OpenRgbError("OpenRGB data block is truncated")
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk

    def skip(self, count: int) -> None:
        self.take(count)

    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def string(self) -> str:
        raw = self.take(self.u16())
        return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")

    def remaining(self) -> int:
        return len(self._data) - self._pos


def _parse_mode(reader: _Reader, index: int, protocol: int) -> OrgbMode:
    name = reader.string()
    value = reader.i32()
    flags = reader.u32()
    speed_min = reader.u32()
    speed_max = reader.u32()
    brightness_min = brightness_max = 0
    if protocol >= 3:
        brightness_min = reader.u32()
        brightness_max = reader.u32()
    colors_min = reader.u32()
    colors_max = reader.u32()
    speed = reader.u32()
    brightness = reader.u32() if protocol >= 3 else 0
    direction = reader.u32()
    color_mode = reader.u32()
    color_count = reader.u16()
    if color_count * 4 > reader.remaining():
        raise OpenRgbError("OpenRGB data block is truncated")
    colors = tuple(_color(reader.take(4)) for _ in range(color_count))
    return OrgbMode(
        index, name, value, flags, speed_min, speed_max, brightness_min, brightness_max,
        colors_min, colors_max, speed, brightness, direction, color_mode, colors,
    )


def _color(raw: bytes) -> Color:
    return (raw[0], raw[1], raw[2])


def _skip_matrix(reader: _Reader) -> None:
    reader.skip(reader.u16())


def _parse_zone(reader: _Reader, protocol: int) -> OrgbZone:
    name = reader.string()
    reader.skip(4 + 4 + 4)  # type, leds_min, leds_max
    leds_count = reader.u32()
    _skip_matrix(reader)
    if protocol >= 4:
        for _ in range(reader.u16()):  # segments
            reader.string()
            reader.skip(4 + 4 + 4)  # type, start_idx, leds_count
    if protocol >= 5:
        reader.skip(4)  # zone flags
    return OrgbZone(name, leds_count)


def parse_controller(index: int, body: bytes, protocol: int) -> OrgbController:
    return parse_layout(index, body, protocol).controller


def parse_layout(index: int, body: bytes, protocol: int) -> OrgbLayout:
    """Parse a controller-data reply body (including its leading ``data_size``)."""
    reader = _Reader(body)
    if reader.u32() != len(body):
        raise OpenRgbError("OpenRGB controller data size does not match its packet")
    reader.skip(4)  # device type
    name = reader.string()
    vendor = reader.string() if protocol >= 1 else ""
    description = reader.string()
    version = reader.string()
    serial = reader.string().rstrip()
    location = reader.string()
    mode_count = reader.u16()
    active_mode = reader.i32()
    modes = tuple(_parse_mode(reader, i, protocol) for i in range(mode_count))
    zones = tuple(_parse_zone(reader, protocol) for _ in range(reader.u16()))
    led_names = []
    for _ in range(reader.u16()):
        led_names.append(reader.string())
        reader.skip(4)  # LED value
    reader.skip(reader.u16() * 4)  # colors
    if protocol >= 5:
        for _ in range(reader.u16()):  # LED display names
            reader.string()
        reader.skip(4)  # controller flags
    if reader.remaining():
        raise OpenRgbError(f"OpenRGB controller data has {reader.remaining()} trailing bytes")
    controller = OrgbController(index, name, vendor, description, version, serial, location, active_mode, modes)
    return OrgbLayout(controller, zones, tuple(led_names))


def _pack_string(text: str) -> bytes:
    raw = text.encode("utf-8") + b"\0"
    if len(raw) > 0xFFFF:
        raise OpenRgbError("OpenRGB string is too long")
    return struct.pack("<H", len(raw)) + raw


def _checked(field: str, value: int, low: int, high: int) -> int:
    if not isinstance(value, int) or not low <= value <= high:
        raise OpenRgbError(f"OpenRGB mode {field} {value!r} is out of range")
    return value


def _u32(field: str, value: int) -> int:
    return _checked(field, value, 0, 0xFFFFFFFF)


def _pack_mode(mode: OrgbMode, protocol: int) -> bytes:
    parts = [_pack_string(mode.name), struct.pack("<i", _checked("value", mode.value, -(2**31), 2**31 - 1))]
    parts.append(struct.pack("<III", _u32("flags", mode.flags), _u32("speed_min", mode.speed_min), _u32("speed_max", mode.speed_max)))
    if protocol >= 3:
        parts.append(struct.pack("<II", _u32("brightness_min", mode.brightness_min), _u32("brightness_max", mode.brightness_max)))
    parts.append(struct.pack("<III", _u32("colors_min", mode.colors_min), _u32("colors_max", mode.colors_max), _u32("speed", mode.speed)))
    if protocol >= 3:
        parts.append(struct.pack("<I", _u32("brightness", mode.brightness)))
    _checked("colors count", len(mode.colors), 0, 0xFFFF)
    parts.append(struct.pack("<IIH", _u32("direction", mode.direction), _u32("color_mode", mode.color_mode), len(mode.colors)))
    for red, green, blue in mode.colors:
        parts.append(bytes((_checked("colour", red, 0, 255), _checked("colour", green, 0, 255), _checked("colour", blue, 0, 255), 0)))
    return b"".join(parts)


def update_mode_body(mode: OrgbMode, protocol: int) -> bytes:
    """Body of an UPDATEMODE packet: ``data_size``, mode index, mode block."""
    payload = struct.pack("<i", _checked("index", mode.index, -(2**31), 2**31 - 1)) + _pack_mode(mode, protocol)
    size = len(payload) + (4 if _UPDATE_DATA_SIZE_INCLUDES_PREFIX else 0)
    return struct.pack("<I", size) + payload


def _packet(device: int, packet_id: int, body: bytes = b"") -> bytes:
    return _HEADER.pack(_MAGIC, device, packet_id, len(body)) + body


class OpenRgbClient:
    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        *,
        connect_timeout: float = 2.0,
        request_timeout: float = 5.0,
    ) -> None:
        self._host = host
        self._port = port
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._protocol = 0
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: tuple[int, int | None, asyncio.Future[bytes]] | None = None
        self._lock = asyncio.Lock()
        self._shut = False
        self._generation = 0
        self._epoch = 0  # bumped whenever a connection ends
        self._changed = asyncio.Condition()
        self._listeners: list[Callable[[], None]] = []

    @property
    def protocol_version(self) -> int:
        return self._protocol

    def add_list_changed_listener(self, callback: Callable[[], None]) -> None:
        self._listeners.append(callback)

    async def connect(self) -> None:
        async with self._lock:
            self._shut = False
            await self._ensure_connected()

    async def close(self) -> None:
        async with self._lock:
            self._shut = True
            await self._teardown(OpenRgbError("OpenRGB client closed"))

    async def list_controllers(self) -> tuple[OrgbController, ...]:
        for _ in range(_LIST_ATTEMPTS):
            # The request lock covers one exchange only; waiting for a list
            # update must not block close(), update_mode() or rescan().
            async with self._lock:
                await self._ensure_connected()
                generation, epoch = self._generation, self._epoch
                try:
                    controllers = await self._read_controllers(generation)
                except _Stale:
                    continue
                if controllers is not None and generation != self._generation:
                    continue
            if controllers is not None:
                return controllers
            # Nothing detected (yet): wait for a list update, then retry.
            if not await self._wait_changed(generation, epoch):
                return ()
        raise OpenRgbListUnstableError("OpenRGB device list keeps changing")

    async def update_mode(self, controller_index: int, mode: OrgbMode) -> None:
        _checked("controller index", controller_index, 0, 0xFFFFFFFF)
        async with self._lock:
            await self._ensure_connected()
            await self._send(_packet(controller_index, PACKET_UPDATE_MODE, update_mode_body(mode, self._protocol)))

    async def rescan(self) -> None:
        async with self._lock:
            await self._ensure_connected()
            await self._send(_packet(0, PACKET_REQUEST_RESCAN_DEVICES))

    async def _read_controllers(self, generation: int) -> tuple[OrgbController, ...] | None:
        body = await self._request(PACKET_REQUEST_CONTROLLER_COUNT, 0, b"", None, generation)
        if len(body) < 4:
            await self._fail(OpenRgbError("OpenRGB controller count reply is truncated"))
        count = struct.unpack("<I", body[:4])[0]
        if count > MAX_CONTROLLERS:
            await self._fail(OpenRgbError(f"OpenRGB reports {count} controllers"))
        if count == 0:
            return None
        controllers = []
        for index in range(count):
            data = await self._request(
                PACKET_REQUEST_CONTROLLER_DATA, index, struct.pack("<I", self._protocol), index, generation
            )
            try:
                controllers.append(parse_controller(index, data, self._protocol))
            except OpenRgbError as exc:
                await self._fail(exc)
        return tuple(controllers)

    async def _wait_changed(self, generation: int, epoch: int) -> bool:
        async def changed() -> None:
            async with self._changed:
                await self._changed.wait_for(lambda: self._generation != generation or self._epoch != epoch)

        try:
            await asyncio.wait_for(changed(), self._request_timeout)
        except TimeoutError:
            return False
        if self._epoch != epoch:
            raise OpenRgbError("OpenRGB connection lost while waiting for devices")
        return True

    async def _connection_ended(self) -> None:
        self._epoch += 1
        async with self._changed:
            self._changed.notify_all()

    async def _ensure_connected(self) -> None:
        if self._shut:
            raise OpenRgbError("OpenRGB client is closed")
        if self._writer is not None and self._reader_task is not None and not self._reader_task.done():
            return
        await self._teardown(OpenRgbError("OpenRGB connection lost"))
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), self._connect_timeout
            )
        except (OSError, TimeoutError) as exc:
            raise OpenRgbError(f"cannot connect to OpenRGB at {self._host}:{self._port}: {exc}") from exc
        self._writer = writer
        self._reader_task = asyncio.create_task(self._read_loop(reader, writer))
        try:
            await self._send(_packet(0, PACKET_SET_CLIENT_NAME, CLIENT_NAME.encode() + b"\0"))
            body = await self._request(
                PACKET_REQUEST_PROTOCOL_VERSION, 0, struct.pack("<I", MAX_PROTOCOL_VERSION), None, None
            )
            if len(body) < 4:
                raise OpenRgbError("OpenRGB protocol version reply is truncated")
            self._protocol = min(MAX_PROTOCOL_VERSION, struct.unpack("<I", body[:4])[0])
        except BaseException as exc:
            # Any exit but success (including cancellation) must not leave a
            # connection that looks usable with protocol 0.
            await self._teardown(exc if isinstance(exc, OpenRgbError) else OpenRgbError("OpenRGB handshake aborted"))
            raise

    async def _send(self, data: bytes) -> None:
        writer = self._writer
        if writer is None:
            raise OpenRgbError("OpenRGB client is not connected")
        try:
            writer.write(data)
            await asyncio.wait_for(writer.drain(), self._request_timeout)
        except (OSError, TimeoutError) as exc:
            await self._fail(OpenRgbError(f"OpenRGB write failed: {exc}"))

    async def _request(
        self, packet_id: int, device: int, body: bytes, reply_device: int | None, generation: int | None
    ) -> bytes:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bytes] = loop.create_future()
        self._pending = (packet_id, reply_device, future)
        try:
            await self._send(_packet(device, packet_id, body))
            return await asyncio.wait_for(future, self._request_timeout)
        except TimeoutError:
            if generation is not None and generation != self._generation:
                raise _Stale from None
            await self._fail(OpenRgbError(f"OpenRGB request {packet_id} timed out"))
        finally:
            self._pending = None
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def _fail(self, error: OpenRgbError) -> NoReturn:
        await self._teardown(error)
        raise error

    async def _teardown(self, error: OpenRgbError) -> None:
        writer, task = self._writer, self._reader_task
        self._writer = None
        self._reader_task = None
        pending = self._pending
        if pending is not None and not pending[2].done():
            pending[2].set_exception(error)
        # Synchronous steps first, so a cancel of the caller cannot leave a live socket.
        if writer is not None:
            writer.close()
        own_task = task is not None and task is not asyncio.current_task()
        if own_task:
            task.cancel()
        if writer is not None or task is not None:
            await self._connection_ended()
        if own_task:
            try:
                await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise  # the caller itself was cancelled; the reader's own cancel is expected
            except Exception:
                pass
        if writer is not None:
            with contextlib.suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 1.0)

    async def _read_loop(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        error: OpenRgbError
        try:
            while True:
                header = await reader.readexactly(_HEADER.size)
                magic, device, packet_id, size = _HEADER.unpack(header)
                if magic != _MAGIC:
                    raise OpenRgbError("OpenRGB sent a packet with a bad magic")
                if size > MAX_FRAME_BODY:
                    raise OpenRgbError(f"OpenRGB sent a {size} byte packet, over the {MAX_FRAME_BODY} byte cap")
                body = await asyncio.wait_for(reader.readexactly(size), self._request_timeout) if size else b""
                await self._dispatch(device, packet_id, body)
        except OpenRgbError as exc:
            error = exc
        except asyncio.IncompleteReadError:
            error = OpenRgbError("OpenRGB closed the connection or sent a truncated packet")
        except (OSError, TimeoutError) as exc:
            error = OpenRgbError(f"OpenRGB connection failed: {exc}")
        except asyncio.CancelledError:
            raise
        if self._writer is writer:
            self._writer = None
            self._reader_task = None
            pending = self._pending
            if pending is not None and not pending[2].done():
                pending[2].set_exception(error)
            await self._connection_ended()
        writer.close()

    async def _dispatch(self, device: int, packet_id: int, body: bytes) -> None:
        if packet_id == PACKET_DEVICE_LIST_UPDATED:
            async with self._changed:
                self._generation += 1
                self._changed.notify_all()
            for callback in tuple(self._listeners):
                try:
                    callback()
                except Exception:
                    LOGGER.exception("OpenRGB list-changed listener failed")
            return
        pending = self._pending
        if pending is not None and not pending[2].done() and pending[0] == packet_id:
            if pending[1] is None or pending[1] == device:
                pending[2].set_result(body)
                return
        LOGGER.debug("ignoring unexpected OpenRGB packet %d", packet_id)
