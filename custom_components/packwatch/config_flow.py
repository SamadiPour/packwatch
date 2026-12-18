"""Config and options flow for packwatch."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol
from bleak.exc import BleakError
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak, async_discovered_service_info
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS, CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from packwatch.model import DeviceInfo
from packwatch.transports.base import LinkError
from packwatch.transports.ble import looks_like_jbd

from .connection import NoAnswerError, async_probe, normalize_ble_address, stream_link
from .const import (
    BAUDRATES,
    CLOUD_MODES,
    CONF_BAUDRATE,
    CONF_CLOUD_MODE,
    CONF_CLOUD_RESOLVER,
    CONF_CONNECTION,
    CONF_KEEP_CONNECTED,
    CONF_MODULE_ID,
    CONF_PROTOCOL,
    CONF_SERIAL_PORT,
    CONF_TOPIC_ROOT,
    CONN_BLE,
    CONN_SERIAL,
    CONN_TCP,
    CONN_WIFI_MQTT,
    CONN_WIFI_SERVER,
    CONNECTIONS,
    DEFAULT_BAUDRATE,
    DEFAULT_CLOUD_MODE,
    DEFAULT_KEEP_CONNECTED,
    DEFAULT_LISTEN_PORT,
    DEFAULT_MODULE_ID,
    DEFAULT_PROTOCOL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TCP_PORT,
    DEFAULT_TOPIC_ROOT,
    DOMAIN,
    LOGGER,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    PROBE_TIMEOUT,
    PROTOCOLS,
)
from .wifi import async_port_usable

PORT_SELECTOR = NumberSelector(NumberSelectorConfig(min=1, max=65535, step=1, mode=NumberSelectorMode.BOX))


def _select(options: list[str] | tuple[str, ...], key: str) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=list(options), translation_key=key, mode=SelectSelectorMode.DROPDOWN)
    )


def _title(info: DeviceInfo, fallback: str | None) -> str:
    if fallback:
        return fallback
    return f"JBD {info.model}" if info.model else "JBD BMS"


async def _serial_ports(hass: HomeAssistant) -> list[SelectOptionDict]:
    def list_ports() -> list[SelectOptionDict]:
        try:
            from serial.tools import list_ports as lp
        except ImportError:
            return []
        return [
            SelectOptionDict(
                value=p.device,
                label=f"{p.device} ({p.description})" if p.description and p.description != "n/a" else p.device,
            )
            for p in lp.comports()
        ]

    return await hass.async_add_executor_job(list_ports)


class PackwatchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a JBD BMS."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._ble_names: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PackwatchOptionsFlow:
        return PackwatchOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose how Home Assistant reaches the BMS."""
        return self.async_show_menu(step_id="user", menu_options=list(CONNECTIONS))

    # ----- probing -----

    async def _async_probe(self, data: dict[str, Any], name: str | None) -> tuple[str, dict[str, str]]:
        """Connect once and ask the board what it is. Returns (title, errors)."""
        link = stream_link(self.hass, data, name or "packwatch")
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                info = await async_probe(link)
        except NoAnswerError:
            return "", {"base": "no_answer"}
        except (LinkError, BleakError, OSError, TimeoutError) as err:
            LOGGER.debug("probe failed: %s", err)
            return "", {"base": "cannot_connect"}
        except Exception:
            LOGGER.exception("Unexpected error while probing the BMS")
            return "", {"base": "unknown"}
        return _title(info, name), {}

    # ----- Bluetooth -----

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """A board was discovered by Home Assistant's Bluetooth stack."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info.name or discovery_info.address}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovery is not None
        name = self._discovery.name or self._discovery.address
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {CONF_CONNECTION: CONN_BLE, CONF_ADDRESS: self._discovery.address}
            title, errors = await self._async_probe(data, name)
            if not errors:
                return self.async_create_entry(title=title, data=data)
        self._set_confirm_only()
        return self.async_show_form(step_id="bluetooth_confirm", description_placeholders={"name": name}, errors=errors)

    async def async_step_ble(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick a discovered board or type its address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = normalize_ble_address(user_input[CONF_ADDRESS])
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            data = {CONF_CONNECTION: CONN_BLE, CONF_ADDRESS: address}
            title, errors = await self._async_probe(data, self._ble_names.get(address))
            if not errors:
                return self.async_create_entry(title=title, data=data)
        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address not in configured and looks_like_jbd(info.name, info.service_uuids):
                self._ble_names[info.address] = info.name or info.address
        if self._ble_names:
            selector: Any = SelectSelector(
                SelectSelectorConfig(
                    options=[SelectOptionDict(value=a, label=f"{n} ({a})") for a, n in self._ble_names.items()],
                    custom_value=True,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        else:
            selector = TextSelector()
        return self.async_show_form(
            step_id="ble", data_schema=vol.Schema({vol.Required(CONF_ADDRESS): selector}), errors=errors
        )

    # ----- Wi-Fi module -----

    async def async_step_wifi_server(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The Wi-Fi module connects to packwatch's embedded MQTT server."""
        errors: dict[str, str] = {}
        if user_input is not None:
            module_id = user_input[CONF_MODULE_ID].strip() or DEFAULT_MODULE_ID
            port = int(user_input[CONF_PORT])
            suffix = f"@{port}" if module_id == DEFAULT_MODULE_ID else ""
            await self.async_set_unique_id(f"{CONN_WIFI_SERVER}:{module_id.lower()}{suffix}")
            self._abort_if_unique_id_configured()
            if not await async_port_usable(self.hass, port):
                errors[CONF_PORT] = "port_in_use"
            else:
                options = {CONF_CLOUD_MODE: user_input[CONF_CLOUD_MODE]}
                if resolver := (user_input.get(CONF_CLOUD_RESOLVER) or "").strip():
                    options[CONF_CLOUD_RESOLVER] = resolver
                return self.async_create_entry(
                    title="JBD BMS",
                    data={CONF_CONNECTION: CONN_WIFI_SERVER, CONF_MODULE_ID: module_id, CONF_PORT: port},
                    options=options,
                )
        schema = vol.Schema(
            {
                vol.Required(CONF_MODULE_ID, default=DEFAULT_MODULE_ID): TextSelector(),
                vol.Required(CONF_PORT, default=DEFAULT_LISTEN_PORT): PORT_SELECTOR,
                vol.Required(CONF_CLOUD_MODE, default=DEFAULT_CLOUD_MODE): _select(CLOUD_MODES, "cloud_mode"),
                vol.Optional(CONF_CLOUD_RESOLVER): TextSelector(),
            }
        )
        return self.async_show_form(
            step_id="wifi_server",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_wifi_mqtt(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The Wi-Fi module connects to the broker of Home Assistant's MQTT integration."""
        if "mqtt" not in self.hass.config.components:
            return self.async_abort(reason="mqtt_not_configured")
        if user_input is not None:
            module_id = user_input[CONF_MODULE_ID].strip() or DEFAULT_MODULE_ID
            topic_root = user_input[CONF_TOPIC_ROOT].strip() or DEFAULT_TOPIC_ROOT
            await self.async_set_unique_id(f"{CONN_WIFI_MQTT}:{module_id.lower()}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title="JBD BMS",
                data={
                    CONF_CONNECTION: CONN_WIFI_MQTT,
                    CONF_MODULE_ID: module_id,
                    CONF_TOPIC_ROOT: topic_root,
                },
            )
        schema = vol.Schema(
            {
                vol.Required(CONF_MODULE_ID, default=DEFAULT_MODULE_ID): TextSelector(),
                vol.Required(CONF_TOPIC_ROOT, default=DEFAULT_TOPIC_ROOT): TextSelector(),
            }
        )
        return self.async_show_form(step_id="wifi_mqtt", data_schema=schema)

    # ----- TCP bridge and serial -----

    async def async_step_tcp(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A serial-to-network bridge that passes the BMS's bytes through unchanged."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip(), int(user_input[CONF_PORT])
            await self.async_set_unique_id(f"{CONN_TCP}:{host.lower()}:{port}")
            self._abort_if_unique_id_configured()
            data = {CONF_CONNECTION: CONN_TCP, CONF_HOST: host, CONF_PORT: port}
            title, errors = await self._async_probe(data, None)
            if not errors:
                return self.async_create_entry(title=title, data=data)
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST): TextSelector(),
                vol.Required(CONF_PORT, default=DEFAULT_TCP_PORT): PORT_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="tcp",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_serial(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A USB-UART or USB-RS485 adapter on the BMS's port."""
        errors: dict[str, str] = {}
        if user_input is not None:
            port, baudrate = user_input[CONF_SERIAL_PORT].strip(), int(user_input[CONF_BAUDRATE])
            await self.async_set_unique_id(f"{CONN_SERIAL}:{port}")
            self._abort_if_unique_id_configured()
            data = {CONF_CONNECTION: CONN_SERIAL, CONF_SERIAL_PORT: port, CONF_BAUDRATE: baudrate}
            title, errors = await self._async_probe(data, None)
            if not errors:
                return self.async_create_entry(title=title, data=data)
        ports = await _serial_ports(self.hass)
        schema = vol.Schema(
            {
                vol.Required(CONF_SERIAL_PORT): SelectSelector(
                    SelectSelectorConfig(options=ports, custom_value=True, mode=SelectSelectorMode.DROPDOWN)
                )
                if ports
                else TextSelector(),
                vol.Required(CONF_BAUDRATE, default=str(DEFAULT_BAUDRATE)): SelectSelector(
                    SelectSelectorConfig(options=[str(b) for b in BAUDRATES], mode=SelectSelectorMode.DROPDOWN)
                ),
            }
        )
        return self.async_show_form(
            step_id="serial",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )


class PackwatchOptionsFlow(OptionsFlow):
    """Scan interval, protocol, Bluetooth connection and cloud relay mode."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            if CONF_CLOUD_RESOLVER in user_input:
                user_input[CONF_CLOUD_RESOLVER] = user_input[CONF_CLOUD_RESOLVER].strip()
            return self.async_create_entry(data=user_input)
        conn = self.config_entry.data[CONF_CONNECTION]
        options = self.config_entry.options
        fields: dict[Any, Any] = {
            vol.Required(
                CONF_SCAN_INTERVAL, default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL[conn])
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL,
                    max=MAX_SCAN_INTERVAL,
                    step=1,
                    unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(CONF_PROTOCOL, default=options.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)): _select(
                PROTOCOLS, "protocol"
            ),
        }
        if conn == CONN_BLE:
            fields[
                vol.Required(CONF_KEEP_CONNECTED, default=options.get(CONF_KEEP_CONNECTED, DEFAULT_KEEP_CONNECTED))
            ] = BooleanSelector()
        if conn == CONN_WIFI_SERVER:
            fields[vol.Required(CONF_CLOUD_MODE, default=options.get(CONF_CLOUD_MODE, DEFAULT_CLOUD_MODE))] = _select(
                CLOUD_MODES, "cloud_mode"
            )
            fields[
                vol.Optional(CONF_CLOUD_RESOLVER, description={"suggested_value": options.get(CONF_CLOUD_RESOLVER, "")})
            ] = TextSelector()
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))
