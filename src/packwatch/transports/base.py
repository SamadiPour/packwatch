"""Links: a request/response channel to one BMS.

A Link sends one read request at a time and returns the reply frame that answers it. Frames that
arrive without a request (the UP summary, or a reply that came too late) go to `on_unsolicited`.
Every frame passes the read-only guard before it is sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable

from ..protocol import FrameAssembler, check_read_only, classic, product_info, up

log = logging.getLogger(__name__)

FrameCallback = Callable[[bytes], None]


class LinkError(Exception):
    pass


def reply_matches(request: bytes, reply: bytes) -> bool:
    """Whether reply is the answer to request (same register / block / kind)."""
    if request[0] == classic.START:
        return reply[:1] == bytes([classic.START]) and len(reply) > 1 and reply[1] == request[2]
    if request[:2] == product_info.MAGIC:
        return reply[:2] == product_info.MAGIC and len(reply) > 2 and reply[2] == 1
    rq, rp = up.parse(request), up.parse(reply)
    return bool(rq and rp and rp.function == rq.function and rp.start == rq.start)


class Link(ABC):
    """Base for every transport."""

    kind = "link"

    def __init__(self, name: str = "") -> None:
        self.name = name
        self.on_unsolicited: FrameCallback | None = None
        self.on_raw: Callable[[str, bytes], None] | None = None  # ("tx"|"rx", frame) for raw logging
        self._lock = asyncio.Lock()
        self.stats = {"requests": 0, "replies": 0, "timeouts": 0, "unsolicited": 0}
        self.last_rx = 0.0

    @property
    @abstractmethod
    def connected(self) -> bool: ...

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    async def request(self, frame: bytes, timeout: float = 5.0) -> bytes | None:
        """Send one read request; return the matching reply or None on timeout."""
        check_read_only(frame)
        async with self._lock:
            if not self.connected:
                raise LinkError(f"{self.name or self.kind}: not connected")
            self.stats["requests"] += 1
            reply = await self._exchange(frame, timeout)
            if reply is None:
                self.stats["timeouts"] += 1
            else:
                self.stats["replies"] += 1
            return reply

    @abstractmethod
    async def _exchange(self, frame: bytes, timeout: float) -> bytes | None: ...

    def _emit_unsolicited(self, frame: bytes) -> None:
        self.stats["unsolicited"] += 1
        if self.on_unsolicited:
            try:
                self.on_unsolicited(frame)
            except Exception:
                log.exception("unsolicited frame handler failed")

    def _raw(self, direction: str, frame: bytes) -> None:
        if direction == "rx":
            self.last_rx = time.time()
        if self.on_raw:
            with contextlib.suppress(Exception):
                self.on_raw(direction, frame)

    def describe(self) -> dict:
        return {"kind": self.kind, "name": self.name, "connected": self.connected, **self.stats}


class StreamLink(Link):
    """A link over a byte stream (Bluetooth, serial, TCP): subclasses implement _write and call
    _on_bytes for every chunk received."""

    def __init__(self, name: str = "") -> None:
        super().__init__(name)
        self._asm = FrameAssembler()
        self._waiting: tuple[bytes, asyncio.Future[bytes]] | None = None

    @abstractmethod
    async def _write(self, data: bytes) -> None: ...

    def _on_bytes(self, data: bytes) -> None:
        for frame in self._asm.feed(data):
            self._raw("rx", frame)
            w = self._waiting
            if w and not w[1].done() and reply_matches(w[0], frame):
                w[1].set_result(frame)
            else:
                self._emit_unsolicited(frame)

    async def _exchange(self, frame: bytes, timeout: float) -> bytes | None:
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._waiting = (frame, fut)
        try:
            self._raw("tx", frame)
            await self._write(frame)
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return None
        finally:
            self._waiting = None
