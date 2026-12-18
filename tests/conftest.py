"""Shared fixtures. All test data is synthetic (simulator or hand-built frames)."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field

import pytest

from packwatch.config import from_dict
from packwatch.storage import Database
from packwatch.transports.wifi import mqtt as m


@dataclass
class BrokerClient:
    writer: asyncio.StreamWriter
    info: m.ConnectInfo
    subs: list[str] = field(default_factory=list)


class FakeBroker:
    """A tiny MQTT broker for tests: records connections, subscriptions and publishes, routes publishes
    to subscribers, and can push messages to clients."""

    def __init__(self) -> None:
        self.clients: list[BrokerClient] = []
        self.published: list[tuple[str, bytes, bool]] = []
        self.port = 0
        self._server: asyncio.base_events.Server | None = None
        self.connected = asyncio.Event()
        self.on_publish = None  # async (broker, topic, payload) hook

    async def start(self) -> FakeBroker:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client: BrokerClient | None = None
        try:
            while True:
                ptype, flags, body = await m.read_packet(reader)
                if ptype == m.CONNECT:
                    client = BrokerClient(writer, m.parse_connect(body))
                    self.clients.append(client)
                    writer.write(b"\x20\x02\x00\x00")
                    self.connected.set()
                elif ptype == m.SUBSCRIBE and client:
                    pid, topics = m.parse_subscribe(body)
                    client.subs += [t for t, _ in topics]
                    writer.write(m.packet(m.SUBACK, 0, pid + bytes(len(topics))))
                elif ptype == m.PUBLISH:
                    topic, payload, qos, pid, retain = m.parse_publish(flags, body)
                    if qos and pid:
                        writer.write(m.packet(m.PUBACK, 0, pid))
                    self.published.append((topic, payload, retain))
                    if self.on_publish:
                        await self.on_publish(self, topic, payload)
                    for c in self.clients:
                        if c is not client and any(m.topic_matches(s, topic) for s in c.subs):
                            c.writer.write(m.build_publish(topic, payload))
                elif ptype == m.PINGREQ:
                    writer.write(b"\xd0\x00")
                elif ptype == m.DISCONNECT:
                    break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if client in self.clients:
                self.clients.remove(client)
            writer.close()

    async def send(self, topic: str, payload: bytes) -> None:
        for c in self.clients:
            if any(m.topic_matches(s, topic) for s in c.subs):
                c.writer.write(m.build_publish(topic, payload))
                await c.writer.drain()

    def topics(self, prefix: str = "") -> list[str]:
        return [t for t, _, _ in self.published if t.startswith(prefix)]

    async def close(self) -> None:
        for c in self.clients:
            c.writer.close()
        if self._server:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()


@pytest.fixture
async def broker():
    b = await FakeBroker().start()
    yield b
    await b.close()


@pytest.fixture
async def db(tmp_path):
    d = Database(tmp_path / "test.db")
    await d.open()
    yield d
    await d.close()


@pytest.fixture
def make_config(tmp_path):
    def make(**sections):
        data = {"general": {"data_dir": str(tmp_path)}, "web": {"listen": "127.0.0.1:0"}, **sections}
        return from_dict(data)
    return make
