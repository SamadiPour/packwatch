"""Wi-Fi module through Home Assistant's MQTT integration: the test plays the module."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

from custom_components.packwatch.const import CONF_CONNECTION, DOMAIN
from homeassistant.components import mqtt
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from packwatch.protocol import wifi_frames as wf
from packwatch.simulator import SimBms
from packwatch.simulator.module import SIM_CLIENT_ID, SIM_MAC

PREFIX = f"/bms_wifi/{SIM_CLIENT_ID}/"


def _state(hass: HomeAssistant, platform: str, unique_id: str) -> str | None:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    state = hass.states.get(entity_id) if entity_id else None
    return state.state if state else None


async def test_wifi_module_over_ha_mqtt(hass: HomeAssistant, mqtt_mock: Any) -> None:
    bms = SimBms()
    requests: list[bytes] = []

    @callback
    def module_receives(msg: Any) -> None:
        """Like the real module: pass the request to the BMS, tag the answer with the request id."""
        m = wf.unwrap(wf.to_bytes(msg.payload))
        assert m is not None and m.kind == wf.TYPE_REQUEST
        frame, rid = m.content[:-4], m.content[-4:]
        requests.append(frame)
        reply = bms.handle(frame)
        if reply is not None:
            payload = wf.to_text(wf.wrap(reply + rid, len(requests), wf.TYPE_REQUEST))
            async_fire_mqtt_message(hass, PREFIX + "plat/passthrough/reply", payload)

    await mqtt.async_subscribe(hass, PREFIX + "plat/passthrough", module_receives, encoding=None)

    uid = f"wifi_mqtt:{SIM_CLIENT_ID.lower()}"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="JBD BMS (Wi-Fi module)",
        unique_id=uid,
        data={CONF_CONNECTION: "wifi_mqtt", "module_id": SIM_CLIENT_ID, "topic_root": "/bms_wifi/"},
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.packwatch.wifi.WIFI_SETTLE_SECONDS", 0.1),
        patch("custom_components.packwatch.coordinator.WIFI_SETTLE_SECONDS", 0.1),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        login = wf.build_login(SIM_MAC, "JBD.SIM.01.000", "JBD-SIM", "simulated-wifi")
        async_fire_mqtt_message(hass, PREFIX + "device/login", wf.to_text(wf.wrap_short(login, 1, wf.TYPE_LOGIN)))
        for _ in range(100):
            await asyncio.sleep(0.05)
            await hass.async_block_till_done()
            if _state(hass, "sensor", f"{uid}_cell_1_voltage") not in (None, "unavailable", "unknown"):
                break
        else:
            raise AssertionError("no full reading through the MQTT broker")

    assert 40 < float(_state(hass, "sensor", f"{uid}_voltage")) < 60
    assert _state(hass, "binary_sensor", f"{uid}_connected") == STATE_ON
    assert not bms.refused  # only read requests reached the BMS
    published = [call.args[0] for call in mqtt_mock.async_publish.call_args_list]
    assert PREFIX + "device/login/reply" in published
    assert all(t.startswith(PREFIX) for t in published)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_module_already_logged_in(hass: HomeAssistant, mqtt_mock: Any) -> None:
    """After a restart the module is still on the broker and sends no login: its summary is used at
    once and full reads start after it settles."""
    bms = SimBms()

    @callback
    def module_receives(msg: Any) -> None:
        m = wf.unwrap(wf.to_bytes(msg.payload))
        assert m is not None
        reply = bms.handle(m.content[:-4])
        if reply is not None:
            payload = wf.to_text(wf.wrap(reply + m.content[-4:], 1, wf.TYPE_REQUEST))
            async_fire_mqtt_message(hass, PREFIX + "plat/passthrough/reply", payload)

    await mqtt.async_subscribe(hass, PREFIX + "plat/passthrough", module_receives, encoding=None)
    uid = "wifi_mqtt:*"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=uid,
        data={CONF_CONNECTION: "wifi_mqtt", "module_id": "*", "topic_root": "/bms_wifi/"},
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.packwatch.wifi.WIFI_SETTLE_SECONDS", 0.1),
        patch("custom_components.packwatch.coordinator.WIFI_SETTLE_SECONDS", 0.1),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        summary = wf.to_text(wf.wrap(bms.summary_frame(), 1, wf.TYPE_FORWARD))
        async_fire_mqtt_message(hass, PREFIX + "device/passthrough", summary)
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        assert 40 < float(_state(hass, "sensor", f"{uid}_voltage")) < 60  # from the summary
        for _ in range(100):
            await asyncio.sleep(0.05)
            await hass.async_block_till_done()
            if _state(hass, "sensor", f"{uid}_cell_1_voltage") not in (None, "unavailable", "unknown"):
                break
        else:
            raise AssertionError("no full reading after the summary")
    assert entry.runtime_data.data.snapshot.source == "up-status"
    assert await hass.config_entries.async_unload(entry.entry_id)
