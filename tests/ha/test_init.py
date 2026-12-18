"""Setting up an entry against the simulated BMS produces entities with values."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

from custom_components.packwatch.const import CONF_CONNECTION, CONN_TCP, DOMAIN
from custom_components.packwatch.diagnostics import async_get_config_entry_diagnostics
from custom_components.packwatch.wifi import DATA_SERVERS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from packwatch.simulator import SimModule, SimTcpServer


def _state(hass: HomeAssistant, platform: str, unique_id: str, required: bool = True) -> str | None:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    if entity_id is None and not required:
        return None
    assert entity_id, f"no {platform} with unique id {unique_id}"
    state = hass.states.get(entity_id)
    return state.state if state else None


async def test_setup_tcp_entry(hass: HomeAssistant, sim_bms: SimTcpServer) -> None:
    uid = f"tcp:127.0.0.1:{sim_bms.port}"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="JBD UP16S000-SIM",
        unique_id=uid,
        data={CONF_CONNECTION: CONN_TCP, CONF_HOST: "127.0.0.1", CONF_PORT: sim_bms.port},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    voltage = float(_state(hass, "sensor", f"{uid}_voltage"))
    assert 40 < voltage < 60
    assert 0 <= float(_state(hass, "sensor", f"{uid}_state_of_charge")) <= 100
    for n in (1, 16):
        assert 2500 < float(_state(hass, "sensor", f"{uid}_cell_{n}_voltage")) < 3700
    assert float(_state(hass, "sensor", f"{uid}_cell_voltage_delta")) >= 0
    assert _state(hass, "sensor", f"{uid}_status") in ("idle", "charging", "discharging")
    assert float(_state(hass, "sensor", f"{uid}_energy_charged")) >= 0
    assert _state(hass, "binary_sensor", f"{uid}_connected") == STATE_ON
    assert _state(hass, "binary_sensor", f"{uid}_charge_switch") in ("on", "off")

    device = entry.runtime_data
    assert device.data.info.model == "UP16S000-SIM"
    assert device.data.counters is not None  # slow reads ran in the first update

    diagnostics = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert "SIMULATED-PACK" not in diagnostics  # serial numbers are redacted
    assert "127.0.0.1" not in diagnostics

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_wifi_server_entry(hass: HomeAssistant) -> None:
    """A simulated Wi-Fi module logs in to the embedded server; the BMS behind it is read."""
    uid = "wifi_server:*@0"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="JBD BMS (Wi-Fi module)",
        unique_id=uid,
        data={CONF_CONNECTION: "wifi_server", "module_id": "*", CONF_PORT: 0},
        options={"cloud_mode": "off"},
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.packwatch.wifi.WIFI_SETTLE_SECONDS", 0.1),
        patch("custom_components.packwatch.coordinator.WIFI_SETTLE_SECONDS", 0.1),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert _state(hass, "sensor", f"{uid}_voltage") == "unavailable"  # no module yet

        port = hass.data[DATA_SERVERS][0].server.port
        module = SimModule("127.0.0.1", port, summary_seconds=3600)
        await module.start()
        try:
            for _ in range(100):
                await asyncio.sleep(0.05)
                await hass.async_block_till_done()
                if _state(hass, "sensor", f"{uid}_cell_1_voltage", required=False) not in (
                    None,
                    "unavailable",
                    "unknown",
                ):
                    break
            else:
                raise AssertionError("no full reading through the Wi-Fi module")
            assert 40 < float(_state(hass, "sensor", f"{uid}_voltage")) < 60
            assert _state(hass, "binary_sensor", f"{uid}_connected") == STATE_ON
            assert _state(hass, "sensor", f"{uid}_cloud_relay") == "stopped"
            assert entry.runtime_data.data.info.module_firmware
        finally:
            await module.stop()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert DATA_SERVERS not in hass.data or not hass.data[DATA_SERVERS]
