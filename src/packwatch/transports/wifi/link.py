"""The Wi-Fi module's protocol, independent of how its MQTT messages travel.

A WifiModuleLink talks to one JBD Wi-Fi module. A channel (the embedded server, a client of an
existing broker, or Home Assistant's MQTT) calls `on_uplink()` with every message the module
publishes and gives the link a `publish` coroutine for messages to the module.

Cloud relay: with `cloud_mode` "mirror" or "readonly", a relay (see cloud.py) passes the module's
messages on to the vendor cloud and the cloud's requests back to the module, so the vendor app
keeps working. In "readonly" mode only read requests from the cloud reach the BMS; portal
commands (`plat/cmd`, which can include writes and reading the module's Wi-Fi password) and every
other frame are dropped and reported as events.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum

from ...model import DeviceInfo
from ...protocol import is_read_request, product_info
from ...protocol import wifi_frames as wf
from ..base import Link, reply_matches

log = logging.getLogger(__name__)

Publish = Callable[[str, bytes], Awaitable[None]]


class CloudMode(StrEnum):
    OFF = "off"  # the module never reaches the vendor cloud
    MIRROR = "mirror"  # vendor cloud gets everything and may send anything (full trust)
    READONLY = "readonly"  # vendor cloud gets the data; only its read requests reach the BMS


SUFFIX_LOGIN = "device/login"
SUFFIX_INFO = "device/info"
SUFFIX_FORWARD = "device/passthrough"
SUFFIX_REQUEST = "plat/passthrough"
SUFFIX_REPLY = "plat/passthrough/reply"
SUFFIX_CMD = "plat/cmd"
LOGIN_FALLBACK = 3.0  # seconds to wait for the cloud's login answer before answering it ourselves


class WifiModuleLink(Link):
    kind = "wifi"

    def __init__(self, module_id: str, name: str = "", settle_seconds: float = 10.0,
                 cloud_mode: CloudMode = CloudMode.OFF) -> None:
        super().__init__(name or module_id)
        self.module_id = module_id
        self.settle_seconds = settle_seconds
        self.cloud_mode = CloudMode(cloud_mode)
        self.publish: Publish | None = None
        self.upstream: Publish | None = None
        self.upstream_ready: Callable[[], bool] = lambda: False
        self.on_login: Callable[[wf.Login], None] | None = None
        self.on_info: Callable[[DeviceInfo], None] | None = None
        self.on_cloud_event: Callable[[str, str, dict], None] | None = None
        self.on_cloud_mode: Callable[[CloudMode], None] | None = None
        self.on_attach: Callable[[bool], None] | None = None  # True when a channel attaches, False on detach
        self.login: wf.Login | None = None
        self.logged_in_at: float | None = None
        self._serial = 0
        self._pending: dict[bytes, tuple[bytes, asyncio.Future[bytes]]] = {}
        self._cloud_pending: dict[bytes, asyncio.Future[bytes]] = {}
        self.cloud_stats = {"to_cloud": 0, "from_cloud": 0, "dropped": 0}
        self._cloud_login_at = 0.0

    # ----- channel side -----

    def attach(self, publish: Publish) -> None:
        self.publish = publish
        self.logged_in_at = None
        if self.on_attach:
            self.on_attach(True)

    def detach(self) -> None:
        was = self.publish is not None
        self.publish = None
        self.logged_in_at = None
        if was and self.on_attach:
            self.on_attach(False)
        for _, fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("module disconnected"))
        self._pending.clear()

    @property
    def attached(self) -> bool:
        return self.publish is not None

    @property
    def connected(self) -> bool:
        return (self.publish is not None and self.logged_in_at is not None
                and time.monotonic() - self.logged_in_at >= self.settle_seconds)

    async def connect(self) -> None:
        """Nothing to do: the module connects to us."""

    async def close(self) -> None:
        self.detach()

    def mark_alive(self) -> None:
        """The module is evidently logged in (it sends data) although we did not see its login, e.g. after
        packwatch restarted while the module stayed connected to a broker."""
        if self.logged_in_at is None and self.publish is not None:
            self.logged_in_at = time.monotonic() - self.settle_seconds

    def set_cloud_mode(self, mode: CloudMode | str) -> None:
        mode = CloudMode(mode)
        if mode != self.cloud_mode:
            self.cloud_mode = mode
            if self.on_cloud_mode:
                self.on_cloud_mode(mode)

    def _next_serial(self) -> int:
        self._serial = (self._serial + 1) & 0xFFFF
        return self._serial

    async def _forward_up(self, suffix: str, payload: bytes) -> None:
        if self.cloud_mode != CloudMode.OFF and self.upstream and self.upstream_ready():
            try:
                await self.upstream(suffix, payload)
                self.cloud_stats["to_cloud"] += 1
            except Exception as e:  # cloud trouble never stops local logging
                log.debug("forward to cloud failed: %s", e)

    async def on_uplink(self, suffix: str, payload: bytes) -> None:
        """Every message the module publishes."""
        raw = wf.to_bytes(payload)
        m = wf.unwrap(raw)
        if m is None:
            log.debug("%s: unreadable message on %s", self.name, suffix)
            await self._forward_up(suffix, payload)
            return
        self._raw("rx", raw)
        if suffix == SUFFIX_LOGIN and m.kind == wf.TYPE_LOGIN:
            await self._on_login(m, payload)
            return
        self.mark_alive()
        if suffix == SUFFIX_REPLY:
            await self._on_reply(m, payload)
            return
        await self._forward_up(suffix, payload)
        if m.kind == wf.TYPE_INFO or m.content[:2] == product_info.MAGIC:
            info = product_info.decode(m.content)
            if info and self.on_info:
                self.on_info(info)
            return
        if m.content:
            self._emit_unsolicited(m.content)

    async def _on_login(self, m: wf.ModuleFrame, payload: bytes) -> None:
        login = wf.parse_login(m.content) if len(m.content) > 12 else wf.Login(self.module_id, None, None)
        cloud_answers = self.cloud_mode != CloudMode.OFF and self.upstream_ready()
        if cloud_answers:
            await self._forward_up(SUFFIX_LOGIN, payload)
            sent = time.monotonic()
            asyncio.get_running_loop().call_later(
                LOGIN_FALLBACK, lambda: asyncio.ensure_future(self._login_fallback(sent)))
        elif self.publish:
            await self.publish(SUFFIX_LOGIN + "/reply", wf.to_text(wf.login_reply(self._next_serial())))
        if self.logged_in_at is None:
            self.logged_in_at = time.monotonic()
        if login != self.login:
            self.login = login
            if self.on_login:
                self.on_login(login)

    async def _login_fallback(self, sent: float) -> None:
        """The cloud did not answer the login in time: answer it ourselves so the module keeps working."""
        if self._cloud_login_at < sent and self.publish:
            await self.publish(SUFFIX_LOGIN + "/reply", wf.to_text(wf.login_reply(self._next_serial())))

    async def _on_reply(self, m: wf.ModuleFrame, payload: bytes) -> None:
        if m.kind != wf.TYPE_REQUEST or len(m.content) < 5:
            await self._forward_up(SUFFIX_REPLY, payload)
            if m.content:
                self._emit_unsolicited(m.content)
            return
        frame, rid = m.content[:-4], m.content[-4:]
        mine = self._pending.get(rid)
        if mine:
            request, fut = mine
            if reply_matches(request, frame) and not fut.done():
                fut.set_result(frame)
                return
            self._emit_unsolicited(frame)  # the module tagged another frame (often the summary)
            return
        cloud = self._cloud_pending.get(rid)
        if cloud is not None:
            await self._forward_up(SUFFIX_REPLY, payload)
            if not cloud.done():
                cloud.set_result(frame)
        self._emit_unsolicited(frame)  # cloud's answers and late replies are data too

    # ----- requests from packwatch -----

    async def _exchange(self, frame: bytes, timeout: float) -> bytes | None:
        if not self.publish:
            return None
        rid = os.urandom(4)
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._pending[rid] = (frame, fut)
        try:
            self._raw("tx", frame)
            await self.publish(SUFFIX_REQUEST, wf.to_text(wf.wrap(frame + rid, self._next_serial())))
            return await asyncio.wait_for(fut, timeout)
        except (TimeoutError, ConnectionError):  # never swallow CancelledError: it stops the runner
            return None
        finally:
            self._pending.pop(rid, None)

    # ----- messages from the vendor cloud (relay) -----

    def _cloud_event(self, kind: str, message: str, **data) -> None:
        if self.on_cloud_event:
            self.on_cloud_event(kind, message, data)

    async def on_cloud_downlink(self, suffix: str, payload: bytes) -> None:
        if self.cloud_mode == CloudMode.OFF or not self.publish:
            return
        self.cloud_stats["from_cloud"] += 1
        readonly = self.cloud_mode == CloudMode.READONLY
        if suffix == SUFFIX_LOGIN + "/reply":
            self._cloud_login_at = time.monotonic()
            await self.publish(suffix, payload)
            return
        m = wf.unwrap(wf.to_bytes(payload))
        if suffix == SUFFIX_REQUEST and m and m.kind == wf.TYPE_REQUEST and len(m.content) > 4:
            frame, rid = m.content[:-4], m.content[-4:]
            if readonly and not is_read_request(frame):
                self.cloud_stats["dropped"] += 1
                self._cloud_event("cloud", "dropped a cloud request that is not a read",
                                  frame=frame[:16].hex(), length=len(frame))
                return
            async with self._lock:  # one request at a time, shared with packwatch's own polling
                fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
                self._cloud_pending[rid] = fut
                try:
                    await self.publish(suffix, payload)
                    await asyncio.wait_for(fut, 10)
                except (TimeoutError, ConnectionError):
                    pass
                finally:
                    self._cloud_pending.pop(rid, None)
            return
        if readonly:
            self.cloud_stats["dropped"] += 1
            what = "portal command" if suffix == SUFFIX_CMD else f"message on {suffix}"
            self._cloud_event("cloud", f"dropped a cloud {what}", suffix=suffix,
                              frame_kind=m.kind.hex() if m else None, length=len(payload))
            return
        await self.publish(suffix, payload)
