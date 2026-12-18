"""A simulated BMS behind a TCP port, like a serial-to-network bridge (for `packwatch simulate tcp`)."""

from __future__ import annotations

import asyncio
import contextlib

from ..protocol import classic, product_info, up
from .bms import SimBms


def _request_length(buf: bytes) -> int | None:
    if not buf:
        return None
    if buf[0] == classic.START:
        return 7
    if buf[0] == 0x3B:
        return len(product_info.REQUEST)
    return up.frame_length(buf)


class SimTcpServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, bms: SimBms | None = None) -> None:
        self.host, self.port = host, port
        self.bms = bms or SimBms()
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = b""
        try:
            while data := await reader.read(1024):
                buf += data
                while (n := _request_length(buf)) is not None and len(buf) >= n:
                    frame, buf = buf[:n], buf[n:]
                    reply = self.bms.handle(frame)
                    if reply:
                        writer.write(reply)
                        await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def close(self) -> None:
        if self._server:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
