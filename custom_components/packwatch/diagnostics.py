"""Diagnostics for packwatch. Identifiers (serial numbers, addresses, module ids, hosts) are redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ADDRESS, CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_CLOUD_RESOLVER, CONF_MODULE_ID, CONF_SERIAL_PORT
from .coordinator import PackwatchConfigEntry

TO_REDACT = {
    CONF_ADDRESS,
    CONF_HOST,
    CONF_MODULE_ID,
    CONF_SERIAL_PORT,
    CONF_CLOUD_RESOLVER,
    "unique_id",
    "title",
    "name",
    "device_id",
    "serial",
    "serial_number",
    "pack_serial",
    "bms_code",
    "bms_name",
    "manufacturer",
    "project_code",
    "mac",
    "token",
    "username",
    "password",
}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: PackwatchConfigEntry) -> dict[str, Any]:
    c = entry.runtime_data
    d = c.data
    return async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "connection": c.connection,
            "state": {
                "connected": c.is_connected,
                "last_update_success": c.last_update_success,
                "last_error": str(c.last_exception) if c.last_exception else None,
                "update_interval_s": c.update_interval.total_seconds() if c.update_interval else None,
                "protocol": c.driver.protocol,
                "capabilities": sorted(c.driver.capabilities),
                "paused_reads": sorted(c.driver.paused),
                "status_misses": c.misses,
                "link": c.link.describe(),
            },
            "info": d.info.to_dict(),
            "snapshot": d.snapshot.to_dict() if d.snapshot else None,
            "counters": d.counters.to_dict() if d.counters else None,
            "totals": d.totals,
            "settings": d.settings,
            "clock": d.clock.isoformat() if d.clock else None,
            "clock_drift_s": d.clock_drift,
            "energy_kwh": {"in": d.energy_in_kwh, "out": d.energy_out_kwh},
            "cloud": d.cloud,
        },
        TO_REDACT,
    )
