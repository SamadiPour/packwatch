"""Cloud relay: keeps the vendor cloud (and so the vendor app) working while packwatch logs.

For one connected module the relay opens its own MQTT connection to the vendor's server, logging in
exactly as the module did (same client ID and credentials, held in memory only, never logged or
stored). It subscribes to the module's command topics there; the WifiModuleLink decides what
passes in each direction (see link.py for the read-only filter).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from .dns import resolve
from .link import CloudMode, WifiModuleLink
from .mqtt import ConnectInfo, MqttClient, MqttError

log = logging.getLogger(__name__)

DEFAULT_HOST = "mqtt.jiabaida.com"
DEFAULT_PORT = 1883


class CloudRelay:
    def __init__(self, link: WifiModuleLink, connect: ConnectInfo, prefix: str, *, host: str = DEFAULT_HOST,
                 port: int = DEFAULT_PORT, resolver: str | None = None,
                 local_endpoints: set[tuple[str, int]] | None = None, retry_seconds: float = 30.0) -> None:
        self.link, self.connect_info, self.prefix = link, connect, prefix
        self.host, self.port, self.resolver = host, port, resolver
        self.local_endpoints = local_endpoints or set()  # our own server: never relay to it
        self.retry_seconds = retry_seconds
        self.client: MqttClient | None = None
        self._state = "stopped"
        self.error: str | None = None
        self.on_change: Callable[[dict], None] | None = None  # called with describe() when the state changes
        self._task: asyncio.Task | None = None
        self._jobs: set[asyncio.Task] = set()

    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, value: str) -> None:
        if value != self._state:
            self._state = value
            if self.on_change:
                try:
                    self.on_change(self.describe())
                except Exception:
                    log.exception("cloud relay state callback failed")

    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.connected)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"cloud-relay-{self.link.name}")
            self.link.upstream = self.forward
            self.link.upstream_ready = lambda: self.connected

    async def stop(self) -> None:
        self.link.upstream = None
        self.link.upstream_ready = lambda: False
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self.client:
            await self.client.close()
        self.client, self.state = None, "stopped"

    async def forward(self, suffix: str, payload: bytes) -> None:
        if self.client and self.client.connected:
            await self.client.publish(self.prefix + suffix, payload)

    def _on_message(self, topic: str, payload: bytes) -> None:
        if not topic.startswith(self.prefix):
            return
        suffix = topic[len(self.prefix):]
        job = asyncio.create_task(self.link.on_cloud_downlink(suffix, payload))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _run(self) -> None:
        while self.link.cloud_mode != CloudMode.OFF:
            try:
                self.state = "resolving"
                addresses = await resolve(self.host, self.resolver)
                addresses = [a for a in addresses if (a, self.port) not in self.local_endpoints]
                if not addresses:
                    raise MqttError(
                        f"{self.host} resolves only to this machine (local DNS override?). "
                        "Set wifi.cloud_resolver to a public DNS server, e.g. 1.1.1.1")
                self.state = "connecting"
                self.client = MqttClient.from_connect(addresses[0], self.port, self.connect_info)
                self.client.on_message = self._on_message
                await self.client.connect()
                topics = [self.prefix + s for s in ("device/login/reply", "plat/cmd", "plat/passthrough")]
                await self.client.subscribe(topics)
                self.error = None
                self.state = "connected"
                log.info("%s: cloud relay connected (%s)", self.link.name, self.link.cloud_mode)
                assert self.client.closed is not None
                await self.client.closed
                self.state = "disconnected"
            except asyncio.CancelledError:
                raise
            except (MqttError, OSError) as e:
                self.error = str(e)
                self.state = "error"
                log.warning("%s: cloud relay: %s", self.link.name, e)
            if self.client:
                await self.client.close()
            await asyncio.sleep(self.retry_seconds)

    def describe(self) -> dict:
        return {"mode": str(self.link.cloud_mode), "state": self.state, "error": self.error,
                "host": self.host, **self.link.cloud_stats}
