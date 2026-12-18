"""Use an existing MQTT broker (e.g. Mosquitto) instead of the embedded server.

The module connects to your broker (via the same DNS override or redirect); packwatch connects to
the broker as a client, listens to the module topics and publishes its read requests and the login
answer. The broker must accept the module's login (with Mosquitto: a listener with
`allow_anonymous true` and no password file accepts any credentials).

Security: every client of that broker can send commands to the BMS through the module. Prefer the
embedded server unless the broker is locked down (ACL on `/bms_wifi/#`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from .link import WifiModuleLink
from .mqtt import MqttClient, MqttError
from .server import split_topic

log = logging.getLogger(__name__)


class BrokerChannel:
    def __init__(self, host: str, port: int, resolve_link: Callable[[str, str], WifiModuleLink | None], *,
                 username: str | None = None, password: str | None = None, tls: bool = False,
                 topic_root: str = "/bms_wifi/", client_id: str = "packwatch") -> None:
        self.host, self.port = host, port
        self.resolve_link = resolve_link
        self.username, self.password, self.tls = username, password, tls
        self.topic_root = topic_root if topic_root.endswith("/") else topic_root + "/"
        self.client_id = client_id
        self.links: dict[str, WifiModuleLink] = {}
        self.client: MqttClient | None = None
        self.state = "stopped"
        self._task: asyncio.Task | None = None

    def _module_id(self, prefix: str) -> str:
        return prefix[len(self.topic_root):].strip("/")

    async def _on_message(self, topic: str, payload: bytes) -> None:
        st = split_topic(topic)
        if not st or not topic.startswith(self.topic_root):
            return
        prefix, suffix = st
        if suffix.endswith("/reply") and not suffix.startswith("plat/passthrough"):
            return  # our own login answers
        if suffix in ("plat/passthrough", "plat/cmd"):
            return  # requests, ours or another client's
        module_id = self._module_id(prefix)
        link = self.links.get(module_id)
        if link is None:
            link = self.resolve_link(module_id, "broker")
            if link is None:
                return
            self.links[module_id] = link

            async def publish(sfx: str, data: bytes, _p: str = prefix) -> None:
                if not self.client:
                    raise ConnectionError("broker not connected")
                await self.client.publish(_p + sfx, data)

            link.attach(publish)
        await link.on_uplink(suffix, payload)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="wifi-broker")

    async def _run(self) -> None:
        while True:
            try:
                self.state = "connecting"
                self.client = MqttClient(self.host, self.port, client_id=self.client_id, username=self.username,
                                         password=self.password, tls=self.tls)
                self.client.on_message = self._on_message
                await self.client.connect()
                await self.client.subscribe([self.topic_root + "+/device/#",
                                             self.topic_root + "+/plat/passthrough/reply"])
                self.state = "connected"
                assert self.client.closed is not None
                await self.client.closed
            except asyncio.CancelledError:
                raise
            except (MqttError, OSError) as e:
                log.warning("broker %s:%s: %s", self.host, self.port, e)
            self.state = "disconnected"
            for link in self.links.values():
                link.detach()
            self.links.clear()
            await asyncio.sleep(15)

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self.client:
            await self.client.close()
