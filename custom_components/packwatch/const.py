"""Constants for the packwatch integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "packwatch"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "JBD"

# ----- config entry data -----

CONF_CONNECTION: Final = "connection"
CONF_MODULE_ID: Final = "module_id"
CONF_TOPIC_ROOT: Final = "topic_root"
CONF_SERIAL_PORT: Final = "serial_port"
CONF_BAUDRATE: Final = "baudrate"

# Connection types. "ble" and not "bluetooth": async_step_bluetooth is the discovery step.
CONN_BLE: Final = "ble"
CONN_WIFI_SERVER: Final = "wifi_server"
CONN_WIFI_MQTT: Final = "wifi_mqtt"
CONN_TCP: Final = "tcp"
CONN_SERIAL: Final = "serial"
CONNECTIONS: Final = (CONN_BLE, CONN_WIFI_SERVER, CONN_WIFI_MQTT, CONN_TCP, CONN_SERIAL)
PASSIVE_CONNECTIONS: Final = (CONN_WIFI_SERVER, CONN_WIFI_MQTT)  # the module connects to us

# ----- options -----

CONF_PROTOCOL: Final = "protocol"
CONF_KEEP_CONNECTED: Final = "keep_connected"
CONF_CLOUD_MODE: Final = "cloud_mode"
CONF_CLOUD_RESOLVER: Final = "cloud_resolver"

PROTOCOLS: Final = ("auto", "up", "classic")
CLOUD_MODES: Final = ("off", "readonly", "mirror")  # packwatch.transports.wifi.CloudMode values

DEFAULT_PROTOCOL: Final = "auto"
DEFAULT_CLOUD_MODE: Final = "off"
DEFAULT_KEEP_CONNECTED: Final = True
DEFAULT_MODULE_ID: Final = "*"  # the first Wi-Fi module that connects
DEFAULT_LISTEN_HOST: Final = "0.0.0.0"
DEFAULT_LISTEN_PORT: Final = 1883
DEFAULT_TOPIC_ROOT: Final = "/bms_wifi/"
DEFAULT_TCP_PORT: Final = 8899
DEFAULT_BAUDRATE: Final = 9600
BAUDRATES: Final = (9600, 19200, 38400, 57600, 115200)

DEFAULT_SCAN_INTERVAL: Final = {
    CONN_BLE: 30,
    CONN_WIFI_SERVER: 30,
    CONN_WIFI_MQTT: 30,
    CONN_TCP: 10,
    CONN_SERIAL: 10,
}
MIN_SCAN_INTERVAL: Final = 5
MAX_SCAN_INTERVAL: Final = 3600

# ----- read cadence (seconds); status follows the scan interval -----

COUNTERS_INTERVAL: Final = 60.0
TOTALS_INTERVAL: Final = 600.0
SETTINGS_INTERVAL: Final = 6 * 3600.0
CLOCK_INTERVAL: Final = 24 * 3600.0
INFO_INTERVAL: Final = 24 * 3600.0

OFFLINE_AFTER_MISSES: Final = 3  # unanswered status reads in a row before the link is dropped
SUMMARY_FALLBACK: Final = 90.0  # use the BMS's own summary only when no full reading came for this long
ENERGY_MAX_GAP: Final = 600.0  # do not integrate power across gaps longer than this
WIFI_SETTLE_SECONDS: Final = 10.0
PROBE_TIMEOUT: Final = 60.0

# ----- storage and events -----

STORAGE_VERSION: Final = 1
STORAGE_SAVE_DELAY: Final = 300
EVENT_PACKWATCH: Final = "packwatch_event"
