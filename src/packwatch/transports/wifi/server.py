"""Embedded MQTT server for JBD Wi-Fi modules.

Point the module's MQTT connection (normally to the vendor's host, TCP 1883) at this server with
a local DNS override or a router redirect. The server is not a general broker: it only talks to
modules, so nothing else on the network can send commands to a BMS through it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass

from . import mqtt as m
from .cloud import DEFAULT_HOST, DEFAULT_PORT, CloudRelay
from .link import CloudMode, WifiModuleLink

log = logging.getLogger(__name__)

SUFFIX_MARKERS = ("/device/", "/plat/")


def split_topic(topic: str) -> tuple[str, str] | None:
    """'/bms_wifi/<id>/plat/passthrough' -> ('/bms_wifi/<id>/', 'plat/passthrough')."""
    for marker in SUFFIX_MARKERS:
        i = topic.find(marker)
        if i >= 0:
            return topic[:i + 1], topic[i + 1:]
    return None


@dataclass(slots=True)
class CloudSettings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    resolver: str | None = None


LinkResolver = Callable[[str, str], WifiModuleLink | None]  # (client_id, peer address) -> link
TrafficHook = Callable[[str, str, str, bytes], None]  # (direction, client_id, topic, payload)


class ModuleSession:
    def __init__(self, server: ModuleServer, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.server, self.reader, self.writer = server, reader, writer
        peer = writer.get_extra_info("peername") or ("?", 0)
        sock = writer.get_extra_info("sockname") or ("", 0)
        self.peer, self.local = str(peer[0]), str(sock[0])
        self.connect: m.ConnectInfo | None = None
        self.link: WifiModuleLink | None = None
        self.prefix: str | None = None
        self.subs: list[str] = []
        self.relay: CloudRelay | None = None
        self._send_lock = asyncio.Lock()

    @property
    def client_id(self) -> str:
        return self.connect.client_id if self.connect else ""

    async def send(self, data: bytes) -> None:
        async with self._send_lock:
            self.writer.write(data)
            await self.writer.drain()

    async def publish(self, suffix: str, payload: bytes) -> None:
        if not self.prefix:
            raise ConnectionError("module topics not known yet")
        topic = self.prefix + suffix
        self.server.traffic("down", self.client_id, topic, payload)
        await self.send(m.build_publish(topic, payload))

    def _learn_prefix(self, topic: str) -> None:
        if self.prefix is None and (st := split_topic(topic)):
            self.prefix = st[0]
            self._update_relay()

    def _update_relay(self) -> None:
        if not self.link or not self.connect or not self.prefix:
            return
        want = self.link.cloud_mode != CloudMode.OFF
        if want and self.relay is None:
            c = self.server.cloud
            self.relay = CloudRelay(self.link, self.connect, self.prefix, host=c.host, port=c.port,
                                    resolver=c.resolver,
                                    local_endpoints={(self.local, self.server.port),
                                                     (self.server.host, self.server.port)})
            self.relay.start()
        elif not want and self.relay is not None:
            relay, self.relay = self.relay, None
            self.server.background(relay.stop())

    async def run(self) -> None:
        try:
            while True:
                ptype, flags, body = await asyncio.wait_for(m.read_packet(self.reader), self._timeout())
                await self._handle(ptype, flags, body)
                if ptype == m.DISCONNECT:
                    break
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, m.MqttError, OSError):
            pass
        finally:
            await self._cleanup()

    def _timeout(self) -> float:
        keep = self.connect.keepalive if self.connect and self.connect.keepalive else 300
        return keep * 1.5 + 10

    async def _handle(self, ptype: int, flags: int, body: bytes) -> None:
        if ptype == m.CONNECT:
            self.connect = m.parse_connect(body)
            link = self.server.resolve_link(self.connect.client_id, self.peer)
            if link is None:
                log.info("module %s from %s refused (not configured; enable wifi.auto_add)",
                         self.connect.client_id, self.peer)
                await self.send(b"\x20\x02\x00\x02")  # identifier rejected
                raise ConnectionError("refused")
            old = self.server.sessions.get(self.connect.client_id)
            if old is not None and old is not self:
                old.writer.close()
            self.server.sessions[self.connect.client_id] = self
            self.link = link
            link.attach(self.publish)
            link.on_cloud_mode = lambda _mode: self._update_relay()
            await self.send(b"\x20\x02\x00\x00")
            log.info("module %s connected from %s", self.connect.client_id, self.peer)
        elif self.connect is None:
            raise ConnectionError("packet before CONNECT")
        elif ptype == m.SUBSCRIBE:
            pid, topics = m.parse_subscribe(body)
            for t, _ in topics:
                self.subs.append(t)
                self._learn_prefix(t)
            await self.send(m.packet(m.SUBACK, 0, pid + bytes(min(q, 1) for _, q in topics)))
        elif ptype == m.PUBLISH:
            topic, payload, qos, packet_id, _ = m.parse_publish(flags, body)
            if qos == 1 and packet_id:
                await self.send(m.packet(m.PUBACK, 0, packet_id))
            elif qos == 2 and packet_id:
                await self.send(m.packet(m.PUBREC, 0, packet_id))
            self.server.traffic("up", self.client_id, topic, payload)
            self._learn_prefix(topic)
            st = split_topic(topic)
            if self.link and st:
                await self.link.on_uplink(st[1], payload)
        elif ptype == m.PUBREL:
            await self.send(m.packet(m.PUBCOMP, 0, body[0:2]))
        elif ptype == m.UNSUBSCRIBE:
            await self.send(m.packet(m.UNSUBACK, 0, body[0:2]))
        elif ptype == m.PINGREQ:
            await self.send(b"\xd0\x00")

    async def _cleanup(self) -> None:
        if self.relay:
            await self.relay.stop()
            self.relay = None
        if self.connect and self.server.sessions.get(self.connect.client_id) is self:
            del self.server.sessions[self.connect.client_id]
            if self.link:
                self.link.detach()
                log.info("module %s disconnected", self.connect.client_id)
        self.connect = None  # drop credentials
        self.writer.close()


class ModuleServer:
    def __init__(self, host: str, port: int, resolve_link: LinkResolver, *,
                 cloud: CloudSettings | None = None, on_traffic: TrafficHook | None = None) -> None:
        self.host, self.port = host, port
        self.resolve_link = resolve_link
        self.cloud = cloud or CloudSettings()
        self.on_traffic = on_traffic
        self.sessions: dict[str, ModuleSession] = {}
        self._jobs: set[asyncio.Task] = set()
        self._server: asyncio.base_events.Server | None = None

    def background(self, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._jobs.add(t)
        t.add_done_callback(self._jobs.discard)

    def traffic(self, direction: str, client_id: str, topic: str, payload: bytes) -> None:
        if self.on_traffic:
            with contextlib.suppress(Exception):
                self.on_traffic(direction, client_id, topic, payload)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, self.host, self.port)
        if self.port == 0:
            self.port = self._server.sockets[0].getsockname()[1]
        log.info("Wi-Fi module server on %s:%s", self.host, self.port)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await ModuleSession(self, reader, writer).run()

    def relay_state(self, client_id: str) -> dict | None:
        s = self.sessions.get(client_id)
        return s.relay.describe() if s and s.relay else None

    async def close(self) -> None:
        if self._server:
            self._server.close()
        for s in list(self.sessions.values()):
            s.writer.close()
        if self._server:
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
