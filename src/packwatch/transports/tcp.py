"""Raw TCP link: a serial-to-network bridge (RS485/UART to Ethernet or Wi-Fi adapters, ESPHome
stream servers, ser2net) that passes the BMS's bytes through unchanged."""

from __future__ import annotations

import asyncio
import contextlib

from .base import LinkError, StreamLink


class TcpLink(StreamLink):
    kind = "tcp"

    def __init__(self, host: str, port: int, name: str = "", connect_timeout: float = 10.0) -> None:
        super().__init__(name or f"{host}:{port}")
        self.host, self.port = host, port
        self.connect_timeout = connect_timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.connect_timeout)
        except (OSError, TimeoutError) as e:
            raise LinkError(f"cannot connect to {self.host}:{self.port}: {e}") from e
        self._task = asyncio.create_task(self._read_loop(), name=f"tcp-read-{self.name}")

    async def _read_loop(self) -> None:
        assert self._reader
        try:
            while data := await self._reader.read(4096):
                self._on_bytes(data)
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            if self._writer:
                self._writer.close()

    async def _write(self, data: bytes) -> None:
        if not self._writer:
            raise LinkError("not connected")
        self._writer.write(data)
        await self._writer.drain()

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self._writer:
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
        self._writer = None
