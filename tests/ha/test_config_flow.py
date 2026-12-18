"""Config flow tests against the simulated BMS."""

from __future__ import annotations

import socket

from custom_components.packwatch.const import CONF_CONNECTION, CONN_TCP, DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from packwatch.simulator import SimTcpServer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _tcp_form(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    assert set(result["menu_options"]) == {"ble", "wifi_server", "wifi_mqtt", "tcp", "serial"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "tcp"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tcp"
    return result["flow_id"]


async def test_tcp_flow_creates_entry(hass: HomeAssistant, sim_bms: SimTcpServer) -> None:
    flow_id = await _tcp_form(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: "127.0.0.1", CONF_PORT: sim_bms.port})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "JBD UP16S000-SIM"
    assert result["data"] == {CONF_CONNECTION: CONN_TCP, CONF_HOST: "127.0.0.1", CONF_PORT: sim_bms.port}
    assert result["result"].unique_id == f"tcp:127.0.0.1:{sim_bms.port}"
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(result["result"].entry_id)


async def test_tcp_flow_cannot_connect(hass: HomeAssistant) -> None:
    flow_id = await _tcp_form(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: "127.0.0.1", CONF_PORT: _free_port()})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_tcp_flow_already_configured(hass: HomeAssistant) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="tcp:127.0.0.1:8899",
        data={CONF_CONNECTION: CONN_TCP, CONF_HOST: "127.0.0.1", CONF_PORT: 8899},
    ).add_to_hass(hass)
    flow_id = await _tcp_form(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: "127.0.0.1", CONF_PORT: 8899})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_wifi_server_flow(hass: HomeAssistant) -> None:
    port = _free_port()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "wifi_server"})
    assert result["step_id"] == "wifi_server"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"module_id": "*", CONF_PORT: port, "cloud_mode": "off"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_CONNECTION: "wifi_server", "module_id": "*", CONF_PORT: port}
    assert result["options"] == {"cloud_mode": "off"}
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(result["result"].entry_id)


async def test_options_flow(hass: HomeAssistant, sim_bms: SimTcpServer) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"tcp:127.0.0.1:{sim_bms.port}",
        data={CONF_CONNECTION: CONN_TCP, CONF_HOST: "127.0.0.1", CONF_PORT: sim_bms.port},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 20, "protocol": "auto"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"scan_interval": 20, "protocol": "auto"}
    assert entry.runtime_data.update_interval.total_seconds() == 20
    assert await hass.config_entries.async_unload(entry.entry_id)
