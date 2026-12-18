"""Build packwatch links from config entry data, and probe a BMS."""

from __future__ import annotations

import re
from typing import Any, Protocol

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

from packwatch.drivers import JbdDriver
from packwatch.model import DeviceInfo
from packwatch.transports.base import Link, LinkError
from packwatch.transports.ble import BleLink
from packwatch.transports.serial import SerialLink
from packwatch.transports.tcp import TcpLink

from .const import (
    CONF_BAUDRATE,
    CONF_CLOUD_MODE,
    CONF_CLOUD_RESOLVER,
    CONF_CONNECTION,
    CONF_MODULE_ID,
    CONF_SERIAL_PORT,
    CONF_TOPIC_ROOT,
    CONN_BLE,
    CONN_SERIAL,
    CONN_TCP,
    CONN_WIFI_MQTT,
    CONN_WIFI_SERVER,
    DEFAULT_BAUDRATE,
    DEFAULT_CLOUD_MODE,
    DEFAULT_LISTEN_PORT,
    DEFAULT_MODULE_ID,
    DEFAULT_TOPIC_ROOT,
    DOMAIN,
)
from .wifi import HaWifiLink, MqttChannel, ServerChannel

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


class Channel(Protocol):
    """How a passive link (a Wi-Fi module) receives its messages."""

    async def async_start(self) -> None: ...
    async def async_stop(self) -> None: ...
    def cloud_state(self) -> dict[str, Any] | None: ...


class NoAnswerError(Exception):
    """The link works but nothing answered like a JBD BMS."""


def normalize_ble_address(address: str) -> str:
    """MAC addresses in upper case (as Home Assistant's Bluetooth stack reports them); macOS
    CoreBluetooth UUIDs unchanged."""
    address = address.strip()
    return address.upper() if MAC_RE.match(address) else address


def ble_link(hass: HomeAssistant, address: str, name: str) -> BleLink:
    """A Bluetooth link that connects through Home Assistant's Bluetooth stack (local adapters
    and ESPHome Bluetooth proxies), with bleak-retry-connector."""

    async def client_factory(_target: Any, disconnected: Any) -> Any:
        from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

        device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
        if device is None:
            raise LinkError(f"{name}: not in range of a connectable Bluetooth adapter or proxy")
        return await establish_connection(
            BleakClientWithServiceCache, device, name, disconnected_callback=disconnected, max_attempts=3
        )

    return BleLink(address, name=name, client_factory=client_factory)


def stream_link(hass: HomeAssistant, data: dict[str, Any], name: str) -> Link:
    """Link for an active connection type (Bluetooth, TCP, serial)."""
    conn = data[CONF_CONNECTION]
    if conn == CONN_BLE:
        return ble_link(hass, data[CONF_ADDRESS], name)
    if conn == CONN_TCP:
        return TcpLink(data[CONF_HOST], int(data[CONF_PORT]), name=name)
    if conn == CONN_SERIAL:
        return SerialLink(data[CONF_SERIAL_PORT], int(data.get(CONF_BAUDRATE, DEFAULT_BAUDRATE)), name=name)
    raise ValueError(f"not an active connection type: {conn}")


def create_link(hass: HomeAssistant, entry: ConfigEntry) -> tuple[Link, Channel | None]:
    """The link (and, for Wi-Fi modules, the channel that feeds it) for a config entry."""
    data, options = entry.data, entry.options
    conn = data[CONF_CONNECTION]
    if conn not in (CONN_WIFI_SERVER, CONN_WIFI_MQTT):
        return stream_link(hass, dict(data), entry.title), None
    module_id = data.get(CONF_MODULE_ID) or DEFAULT_MODULE_ID
    if conn == CONN_WIFI_SERVER:
        link = HaWifiLink(module_id, name=entry.title, cloud_mode=options.get(CONF_CLOUD_MODE, DEFAULT_CLOUD_MODE))
        port = int(data.get(CONF_PORT, DEFAULT_LISTEN_PORT))
        return link, ServerChannel(hass, link, module_id, port, options.get(CONF_CLOUD_RESOLVER))

    def other_modules() -> set[str]:
        return {
            str(e.data.get(CONF_MODULE_ID, "")).lower()
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id != entry.entry_id and e.data.get(CONF_CONNECTION) == CONN_WIFI_MQTT
        } - {"*", ""}

    link = HaWifiLink(module_id, name=entry.title)  # no cloud relay on a shared broker
    topic_root = data.get(CONF_TOPIC_ROOT) or DEFAULT_TOPIC_ROOT
    return link, MqttChannel(hass, link, module_id, topic_root, other_modules)


async def async_probe(link: Link, protocol: str = "auto") -> DeviceInfo:
    """Connect, ask what the board is, disconnect. Raises LinkError or NoAnswerError."""
    try:
        await link.connect()
        driver = JbdDriver(link, "probe", protocol=protocol)
        info = await driver.probe()
        if not driver.capabilities:
            raise NoAnswerError
        return info
    finally:
        await link.close()
