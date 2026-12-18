"""Channels for JBD Wi-Fi modules inside Home Assistant.

A Wi-Fi module speaks MQTT to the vendor cloud; the user redirects it to Home Assistant. Two ways
to receive it:

* ServerChannel: packwatch's embedded MQTT server (not a general broker). One server per listen
  port, shared by every config entry that uses that port; each entry registers its module id
  (or "*" for the first module that connects).
* MqttChannel: Home Assistant's own MQTT integration. The module connects to the user's broker
  (e.g. the Mosquitto add-on); this channel subscribes to the module topics and publishes the read
  requests and the login answer.

Both feed a WifiModuleLink, which only ever sends read requests to the BMS.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util.hass_dict import HassKey

from packwatch.transports.wifi import CloudMode, CloudSettings, ModuleServer, WifiModuleLink
from packwatch.transports.wifi.link import SUFFIX_LOGIN, Publish
from packwatch.transports.wifi.server import split_topic

from .const import DEFAULT_LISTEN_HOST, DOMAIN, LOGGER, WIFI_SETTLE_SECONDS

DATA_SERVERS: HassKey[dict[int, ServerHub]] = HassKey(f"{DOMAIN}_wifi_servers")


class HaWifiLink(WifiModuleLink):
    """A WifiModuleLink that reports attach and detach, so connectivity updates at once."""

    def __init__(self, module_id: str, *, name: str, cloud_mode: CloudMode | str = CloudMode.OFF) -> None:
        super().__init__(module_id, name=name, settle_seconds=WIFI_SETTLE_SECONDS, cloud_mode=CloudMode(cloud_mode))
        self.on_change: Callable[[], None] | None = None

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def attach(self, publish: Publish) -> None:
        super().attach(publish)
        self._changed()

    def detach(self) -> None:
        super().detach()
        self._changed()

    def mark_alive(self) -> None:
        """The module is talking, but its login happened before we listened (HA restarted while
        the module stayed connected to the broker). Treat it as logged in."""
        if self.publish is not None and self.logged_in_at is None:
            self.logged_in_at = time.monotonic()
            self._changed()


# ----- embedded server -----


class ServerHub:
    """One embedded module server on one port, routing each module to its config entry's link."""

    def __init__(self, port: int, cloud: CloudSettings) -> None:
        self.links: dict[str, HaWifiLink] = {}  # configured module id (lower case) or "*"
        self.claimed: str | None = None  # module id the "*" link took (kept until it is released)
        self.server = ModuleServer(DEFAULT_LISTEN_HOST, port, self._resolve, cloud=cloud)

    def _resolve(self, client_id: str, peer: str) -> WifiModuleLink | None:
        key = client_id.lower()
        if key in self.links:
            return self.links[key]
        wildcard = self.links.get("*")
        if wildcard is not None and self.claimed in (None, key):
            self.claimed = key
            wildcard.module_id = client_id
            return wildcard
        LOGGER.info("Wi-Fi module from %s refused: no packwatch entry for its id", peer)
        return None

    def close_sessions(self, link: WifiModuleLink) -> None:
        for session in list(self.server.sessions.values()):
            if session.link is link:
                session.writer.close()


async def async_port_usable(hass: HomeAssistant, port: int) -> bool:
    """Whether the embedded server can listen on this port (or already does)."""
    if port in hass.data.get(DATA_SERVERS, {}):
        return True
    try:
        server = await asyncio.start_server(lambda _r, w: w.close(), DEFAULT_LISTEN_HOST, port)
    except OSError:
        return False
    server.close()
    with contextlib.suppress(Exception):
        await server.wait_closed()
    return True


class ServerChannel:
    """Registers one entry's link with the shared embedded server on its port."""

    def __init__(self, hass: HomeAssistant, link: HaWifiLink, module_id: str, port: int, resolver: str | None) -> None:
        self.hass, self.link, self.port = hass, link, port
        self.key = module_id.strip().lower() or "*"
        self.cloud = CloudSettings(resolver=resolver or None)
        self._hub: ServerHub | None = None

    async def async_start(self) -> None:
        hubs = self.hass.data.setdefault(DATA_SERVERS, {})
        hub = hubs.get(self.port)
        if hub is None:
            hub = ServerHub(self.port, self.cloud)
            try:
                await hub.server.start()
            except OSError as err:
                raise ConfigEntryNotReady(
                    f"Cannot listen on TCP port {self.port} for the Wi-Fi module: {err}. "
                    "Free the port or use the MQTT broker connection instead"
                ) from err
            hubs[self.port] = hub
        if self.key in hub.links and hub.links[self.key] is not self.link:
            raise ConfigEntryNotReady(f"Another packwatch entry already serves module {self.key!r} on port {self.port}")
        hub.links[self.key] = self.link
        self._hub = hub

    async def async_stop(self) -> None:
        hub, self._hub = self._hub, None
        if hub is None:
            return
        if hub.links.get(self.key) is self.link:
            del hub.links[self.key]
            if self.key == "*":
                hub.claimed = None
        hub.close_sessions(self.link)
        self.link.detach()
        if not hub.links:
            self.hass.data.get(DATA_SERVERS, {}).pop(self.port, None)
            await hub.server.close()

    def cloud_state(self) -> dict[str, Any]:
        relay = self._hub.server.relay_state(self.link.module_id) if self._hub else None
        if relay:
            return relay
        mode = self.link.cloud_mode
        return {
            "mode": str(mode),
            "state": "stopped" if mode == CloudMode.OFF else "waiting",
            "error": None,
            **self.link.cloud_stats,
        }


# ----- Home Assistant MQTT -----


class MqttChannel:
    """Feeds one link from Home Assistant's MQTT integration."""

    def __init__(
        self,
        hass: HomeAssistant,
        link: HaWifiLink,
        module_id: str,
        topic_root: str,
        other_modules: Callable[[], set[str]],
    ) -> None:
        self.hass, self.link = hass, link
        self.module_id = module_id.strip() or "*"
        self.topic_root = topic_root if topic_root.endswith("/") else topic_root + "/"
        self.other_modules = other_modules  # module ids that other entries configured explicitly
        self.claimed: str | None = None
        self._prefix: str | None = None
        self._queue: asyncio.Queue[tuple[str, str, bytes]] = asyncio.Queue(maxsize=200)
        self._unsubscribe: list[Callable[[], None]] = []
        self._task: asyncio.Task[None] | None = None

    async def async_start(self) -> None:
        from homeassistant.components import mqtt

        if not await mqtt.async_wait_for_mqtt_client(self.hass):
            raise ConfigEntryNotReady("The MQTT integration is not set up or not connected")
        level = "+" if self.module_id == "*" else self.module_id
        for topic in (
            f"{self.topic_root}{level}/device/#",
            f"{self.topic_root}{level}/plat/passthrough/reply",
        ):
            self._unsubscribe.append(
                await mqtt.async_subscribe(self.hass, topic, self._on_message, qos=0, encoding=None)
            )
        self._task = self.hass.async_create_background_task(self._consume(), f"{DOMAIN} MQTT {self.link.name}")

    async def async_stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.link.detach()

    @callback
    def _on_message(self, msg: Any) -> None:
        if msg.retain:
            return  # an old retained message says nothing about the module now
        split = split_topic(msg.topic)
        if split is None or not msg.topic.startswith(self.topic_root):
            return
        prefix, suffix = split
        if suffix.endswith("/reply") and not suffix.startswith("plat/passthrough"):
            return  # our own login answers
        payload = msg.payload if isinstance(msg.payload, bytes) else str(msg.payload).encode()
        try:
            self._queue.put_nowait((prefix, suffix, payload))
        except asyncio.QueueFull:
            LOGGER.debug("%s: MQTT queue full, message dropped", self.link.name)

    def _accept(self, module_id: str) -> bool:
        key = module_id.lower()
        if self.module_id != "*":
            return key == self.module_id.lower()
        if self.claimed is None and key not in self.other_modules():
            self.claimed = key
        return self.claimed == key

    async def _consume(self) -> None:
        from homeassistant.components import mqtt

        while True:
            prefix, suffix, payload = await self._queue.get()
            if prefix != self._prefix or self.link.publish is None:
                module_id = prefix[len(self.topic_root) :].strip("/")
                if not self._accept(module_id):
                    continue

                async def publish(sfx: str, data: bytes, _prefix: str = prefix) -> None:
                    await mqtt.async_publish(self.hass, _prefix + sfx, data, qos=0, retain=False, encoding=None)

                self._prefix = prefix
                self.link.module_id = module_id
                self.link.attach(publish)
            try:
                await self.link.on_uplink(suffix, payload)
            except Exception:  # one bad message must not stop the channel
                LOGGER.exception("%s: cannot handle a module message on %s", self.link.name, suffix)
            if suffix != SUFFIX_LOGIN:
                self.link.mark_alive()

    def cloud_state(self) -> dict[str, Any] | None:
        return None  # the module's cloud login is unknown on a shared broker: no relay
