"""packwatch: local, read-only JBD BMS monitoring for Home Assistant.

Connects to a JBD battery management system over Bluetooth, a JBD Wi-Fi module (embedded server or
Home Assistant's MQTT broker), a serial-to-network bridge or a serial adapter. It only ever sends
read requests: the packwatch library refuses to send anything else.
"""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.storage import Store

from .connection import create_link
from .const import DOMAIN, STORAGE_VERSION
from .coordinator import PackwatchConfigEntry, PackwatchCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: PackwatchConfigEntry) -> bool:
    """Connect to the BMS (or start listening for its Wi-Fi module) and set up the entities."""
    link, channel = create_link(hass, entry)
    coordinator = PackwatchCoordinator(hass, entry, link, channel)
    await coordinator.async_load()
    try:
        if channel is not None:
            # The Wi-Fi module connects to us whenever it likes: listen now, poll once it has
            # logged in. Entities stay unavailable until the first reading.
            await channel.async_start()
        else:
            await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        await coordinator.async_close()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PackwatchConfigEntry) -> bool:
    """Unload the entities, disconnect and stop listening."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: PackwatchConfigEntry) -> None:
    """Delete the stored energy totals."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()


async def _async_options_updated(hass: HomeAssistant, entry: PackwatchConfigEntry) -> None:
    """Scan interval, Bluetooth keep-connected and cloud relay mode apply live; others reload."""
    if entry.runtime_data.apply_options(dict(entry.options)):
        await hass.config_entries.async_reload(entry.entry_id)
