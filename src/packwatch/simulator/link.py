"""In-process link to a simulated BMS, chunked like Bluetooth notifications."""

from __future__ import annotations

import asyncio

from ..transports.base import StreamLink
from .bms import SimBms


class SimLink(StreamLink):
    kind = "simulator"

    def __init__(self, bms: SimBms | None = None, name: str = "simulator", chunk: int = 20,
                 latency: float = 0.02) -> None:
        super().__init__(name)
        self.bms = bms or SimBms()
        self.chunk = chunk
        self.latency = latency
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        self._connected = True

    async def close(self) -> None:
        self._connected = False

    async def _write(self, data: bytes) -> None:
        reply = self.bms.handle(data)
        if reply is None:
            return

        async def deliver() -> None:
            await asyncio.sleep(self.latency)
            for i in range(0, len(reply), self.chunk):
                self._on_bytes(reply[i:i + self.chunk])

        asyncio.get_running_loop().create_task(deliver())
