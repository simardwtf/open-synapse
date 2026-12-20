"""In-process fake OpenRGB SDK server (indexed protocol) on an ephemeral port."""

from __future__ import annotations

import asyncio
import contextlib
import struct
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "openrgb_leviathan_controller.hex"


def leviathan_body() -> bytes:
    return bytes.fromhex(FIXTURE.read_text())


def packet(device: int, packet_id: int, body: bytes = b"") -> bytes:
    return b"ORGB" + struct.pack("<III", device, packet_id, len(body)) + body


class FakeOpenRgbServer:
    def __init__(self, *, version: int = 5, controllers: list[bytes] | None = None) -> None:
        self.version = version
        self.controllers = list(controllers or [])
        self.received: list[tuple[int, int, bytes]] = []
        self.silent_ids: set[int] = set()
        # packet id -> raw bytes sent just before the reply to that request
        self.before_reply: dict[int, bytes] = {}
        self.port = 0
        self.connections = 0
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None
        self._arrived = asyncio.Condition()

    async def start(self, port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        self._writers.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def restart(self) -> None:
        port = self.port
        await self.stop()
        await self.start(port)

    def ids(self) -> list[int]:
        return [packet_id for _, packet_id, _ in self.received]

    async def wait_for(self, packet_id: int, timeout: float = 2.0) -> tuple[int, int, bytes]:
        async def seen() -> tuple[int, int, bytes]:
            async with self._arrived:
                await self._arrived.wait_for(lambda: packet_id in self.ids())
            return next(item for item in self.received if item[1] == packet_id)

        return await asyncio.wait_for(seen(), timeout)

    def send(self, data: bytes) -> None:
        for writer in self._writers:
            writer.write(data)

    def broadcast_list_updated(self) -> None:
        self.send(packet(0, 100))

    def drop_clients(self) -> None:
        for writer in self._writers:
            writer.close()
        self._writers.clear()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        try:
            while True:
                header = await reader.readexactly(16)
                _, device, packet_id, size = struct.unpack("<4sIII", header)
                body = await reader.readexactly(size) if size else b""
                self.received.append((device, packet_id, body))
                async with self._arrived:
                    self._arrived.notify_all()
                self._reply(writer, device, packet_id)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(ValueError):
                self._writers.remove(writer)

    def _reply(self, writer: asyncio.StreamWriter, device: int, packet_id: int) -> None:
        if packet_id in self.silent_ids:
            return
        if packet_id == 40:
            reply = packet(0, 40, struct.pack("<I", self.version))
        elif packet_id == 0:
            reply = packet(0, 0, struct.pack("<I", len(self.controllers)))
        elif packet_id == 1 and device < len(self.controllers):
            reply = packet(device, 1, self.controllers[device])
        else:
            return
        extra = self.before_reply.pop(packet_id, b"")
        writer.write(extra + reply)
