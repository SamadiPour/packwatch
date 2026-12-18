"""DeviceRunner: keeps one BMS connected and read on schedule.

Status every `interval`, trip counters every `counters_interval`, lifetime totals every
`totals_interval`, settings every `settings_interval`, identity every `info_interval`; reconnects
with exponential backoff; reports link state; answers manual reads from the API or CLI.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

from ..config import Device
from ..drivers.base import BmsDriver
from ..model import DeviceInfo, ProtectionCounters, Snapshot
from ..transports.base import Link, LinkError

log = logging.getLogger(__name__)

OFFLINE_AFTER_MISSES = 3


class _Pause(Exception):
    """Disconnect until the next read is due (Bluetooth with keep_connected = false)."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds


class Sink:
    """What a runner reports to (the App implements it)."""

    def on_snapshot(self, s: Snapshot) -> None: ...
    def on_counters(self, device_id: str, c: ProtectionCounters) -> None: ...
    def on_info(self, device_id: str, info: DeviceInfo) -> None: ...
    def on_config(self, device_id: str, kind: str, data: dict[str, Any]) -> None: ...
    def on_state(self, device_id: str, state: dict[str, Any]) -> None: ...


class DeviceRunner:
    def __init__(self, cfg: Device, link: Link, driver: BmsDriver, sink: Sink) -> None:
        self.cfg = cfg
        self.link = link
        self.driver = driver
        self.sink = sink
        self.state = "starting"
        self.error: str | None = None
        self.info = DeviceInfo()
        self.last_snapshot: Snapshot | None = None
        self.last_ok = 0.0
        self.misses = 0
        self._next: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._manual: asyncio.Queue[tuple[str, asyncio.Future]] = asyncio.Queue()
        self._backoff = 2.0
        link.on_unsolicited = self._on_unsolicited

    @property
    def id(self) -> str:
        return self.cfg.id

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.cfg.id, "name": self.cfg.name, "transport": self.cfg.transport, "state": self.state,
            "error": self.error, "protocol": getattr(self.driver, "protocol", None),
            "capabilities": sorted(self.driver.capabilities), "last_ok": self.last_ok or None,
            "interval": self.cfg.status_interval(), "unanswered": self.misses, "link": self.link.describe(),
            "info": self.info.to_dict(),
        }

    def _set_state(self, state: str, error: str | None = None) -> None:
        if state != self.state or error != self.error:
            self.state, self.error = state, error
            self.sink.on_state(self.id, {"state": state, "error": error})

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"device-{self.id}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        with contextlib.suppress(Exception):
            await self.link.close()

    async def read_now(self, what: str = "status", timeout: float = 60.0) -> Any:
        """Queue a manual read: status | counters | totals | settings | info | clock."""
        if what not in ("status", "counters", "totals", "settings", "info", "clock"):
            raise ValueError("what: status, counters, totals, settings, info or clock")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        await self._manual.put((what, fut))
        return await asyncio.wait_for(fut, timeout)

    # ----- loop -----

    async def _run(self) -> None:
        passive = self.cfg.transport == "wifi"
        while True:
            try:
                if passive:
                    await self._wait_for_module()
                else:
                    self._set_state("connecting")
                    await self.link.connect()
                await self._session()
            except asyncio.CancelledError:
                raise
            except _Pause as p:
                with contextlib.suppress(Exception):
                    await self.link.close()
                self._set_state("sleeping")
                await asyncio.sleep(p.seconds)
                continue
            except LinkError as e:
                self._set_state("offline", str(e))
            except Exception as e:
                log.exception("%s: unexpected error", self.id)
                self._set_state("error", str(e))
            with contextlib.suppress(Exception):
                if not passive:
                    await self.link.close()
            await asyncio.sleep(self._backoff)
            self._backoff = min(self._backoff * 2, self.cfg.reconnect_max)

    async def _wait_for_module(self) -> None:
        self._set_state("waiting", "waiting for the Wi-Fi module to connect")
        while not self.link.connected:  # noqa: ASYNC110  (the link has no event to wait on)
            await asyncio.sleep(1)

    async def _session(self) -> None:
        intermittent = self.cfg.transport == "ble" and not self.cfg.keep_connected
        if not (intermittent and self.driver.capabilities):
            self._set_state("probing")
            info = await self.driver.probe()
            if not self.driver.capabilities:
                raise LinkError("the BMS did not answer")
            info.module_firmware = info.module_firmware or self.info.module_firmware
            self.info = info
            self.sink.on_info(self.id, info)
            now = time.monotonic()
            self._next = {"status": now, "counters": now, "totals": now, "settings": now + 5,
                          "info": now + self.cfg.info_interval, "clock": now + 30}
        self._set_state("online")
        self._backoff = 2.0
        while True:
            if not self.link.connected:
                raise LinkError("link lost")
            await self._tick()
            if intermittent:
                raise _Pause(max(1.0, min(self._next.values()) - time.monotonic()))
            if self.misses >= OFFLINE_AFTER_MISSES:
                self.misses = 0
                raise LinkError("no answer to the last reads")
            delay = max(0.05, min(self._next.values()) - time.monotonic())
            with contextlib.suppress(TimeoutError):
                what, fut = await asyncio.wait_for(self._manual.get(), delay)
                try:
                    result = await self._do(what)
                    if not fut.done():
                        fut.set_result(result)
                except Exception as e:
                    if not fut.done():
                        fut.set_exception(e)

    async def _tick(self) -> None:
        now = time.monotonic()
        intervals = {"status": self.cfg.status_interval(), "counters": self.cfg.counters_interval,
                     "totals": self.cfg.totals_interval, "settings": self.cfg.settings_interval,
                     "info": self.cfg.info_interval, "clock": 86400.0}
        for what, due in sorted(self._next.items(), key=lambda kv: kv[1]):
            if due <= now and intervals[what] > 0:
                self._next[what] = now + intervals[what]
                await self._do(what)

    async def _do(self, what: str) -> Any:
        d = self.driver
        if what == "status":
            s = await d.read_status()
            if s is None:
                self.misses += 1
                return None
            self.misses = 0
            self.last_ok = s.ts
            self.last_snapshot = s
            self.sink.on_snapshot(s)
            return s
        if what == "counters":
            c = await d.read_counters()
            if c:
                self.sink.on_counters(self.id, c)
            return c
        if what == "totals":
            t = await d.read_totals()
            if t:
                self.sink.on_config(self.id, "totals", {k: v for k, v in t.items()
                                                        if k in ("total_charge_ah", "total_discharge_ah", "cycles")})
            return t
        if what == "settings":
            st = await d.read_settings()
            if st:
                self.sink.on_config(self.id, "settings", st)
            return st
        if what == "info":
            i = await d.read_info()
            if i:
                self.info.merge(i)
                self.sink.on_info(self.id, self.info)
            return i
        if what == "clock":
            clock = await d.read_clock()
            if clock:
                self.sink.on_config(self.id, "clock", clock)
            return clock
        return None

    def _on_unsolicited(self, frame: bytes) -> None:
        decoded = self.driver.decode_unsolicited(frame)
        if isinstance(decoded, Snapshot):
            decoded.device_id = self.id
            self.sink.on_snapshot(decoded)
        elif isinstance(decoded, ProtectionCounters):
            self.sink.on_counters(self.id, decoded)
        elif isinstance(decoded, DeviceInfo):
            self.info.merge(decoded)
            self.sink.on_info(self.id, self.info)


LinkFactory = Callable[[Device], Link]
