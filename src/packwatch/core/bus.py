"""In-process publish/subscribe between the device runners and storage, sinks, alerts and the web UI.

Topics: snapshot (Snapshot), event (Event), counters ((device_id, ProtectionCounters)),
info ((device_id, DeviceInfo)), config ((device_id, kind, dict)), state ((device_id, dict)).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

Handler = Callable[[Any], Awaitable[None] | None]


class Bus:
    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._queues: list[tuple[set[str], asyncio.Queue]] = []
        self._tasks: set[asyncio.Task] = set()

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._handlers[topic].append(handler)

    def queue(self, topics: set[str], maxsize: int = 200) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize)
        self._queues.append((topics, q))
        return q

    def unqueue(self, q: asyncio.Queue) -> None:
        self._queues = [(t, x) for t, x in self._queues if x is not q]

    def publish(self, topic: str, payload: Any) -> None:
        for h in self._handlers.get(topic, []):
            try:
                r = h(payload)
                if asyncio.iscoroutine(r):
                    t = asyncio.get_running_loop().create_task(self._guard(r, topic))
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
            except Exception:
                log.exception("handler for %s failed", topic)
        for topics, q in self._queues:
            if topic in topics:
                if q.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        q.get_nowait()
                q.put_nowait((topic, payload))

    @staticmethod
    async def _guard(coro: Awaitable[None], topic: str) -> None:
        try:
            await coro
        except Exception:
            log.exception("async handler for %s failed", topic)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
