"""Data update coordinator: one per config entry, owns the link and the driver.

Status is read every scan interval; trip counters, lifetime totals, settings, the BMS clock and
identity on their own slower cadence inside the same update. Wi-Fi modules also push the BMS's
own summary; it is used when no full reading is fresh. Energy in and out is integrated from
voltage x current between readings and kept across restarts.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, TypeAlias

from bleak.exc import BleakError
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_SCAN_INTERVAL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from packwatch.core.events import EventDetector
from packwatch.drivers import JbdDriver
from packwatch.model import DeviceInfo as BmsInfo
from packwatch.model import Event, ProtectionCounters, Snapshot
from packwatch.transports.base import Link, LinkError

from .connection import Channel
from .const import (
    CLOCK_INTERVAL,
    CONF_CLOUD_MODE,
    CONF_CLOUD_RESOLVER,
    CONF_CONNECTION,
    CONF_KEEP_CONNECTED,
    CONF_PROTOCOL,
    CONN_BLE,
    CONN_WIFI_SERVER,
    COUNTERS_INTERVAL,
    DEFAULT_CLOUD_MODE,
    DEFAULT_KEEP_CONNECTED,
    DEFAULT_PROTOCOL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    ENERGY_MAX_GAP,
    EVENT_PACKWATCH,
    INFO_INTERVAL,
    LOGGER,
    MANUFACTURER,
    OFFLINE_AFTER_MISSES,
    PASSIVE_CONNECTIONS,
    SETTINGS_INTERVAL,
    STORAGE_SAVE_DELAY,
    STORAGE_VERSION,
    SUMMARY_FALLBACK,
    TOTALS_INTERVAL,
    WIFI_SETTLE_SECONDS,
)
from .wifi import HaWifiLink

LINK_ERRORS = (LinkError, BleakError, OSError, TimeoutError)


@dataclass(slots=True)
class PackwatchData:
    """Everything the entities show. The coordinator updates one instance in place."""

    snapshot: Snapshot | None = None
    info: BmsInfo = field(default_factory=BmsInfo)
    counters: ProtectionCounters | None = None
    totals: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    clock: datetime | None = None
    clock_drift: float | None = None  # seconds, BMS clock minus Home Assistant's clock
    energy_in_kwh: float | None = None
    energy_out_kwh: float | None = None
    last_reading: datetime | None = None
    rssi: int | None = None
    cloud: dict[str, Any] | None = None


class PackwatchCoordinator(DataUpdateCoordinator[PackwatchData]):
    """Reads one BMS."""

    config_entry: PackwatchConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: PackwatchConfigEntry, link: Link, channel: Channel | None = None
    ) -> None:
        self.connection: str = entry.data[CONF_CONNECTION]
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL[self.connection])
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=timedelta(seconds=int(interval)),
        )
        self.link = link
        self.channel = channel
        self.passive = self.connection in PASSIVE_CONNECTIONS
        self.device_key: str = entry.unique_id or entry.entry_id
        self.driver = JbdDriver(link, self.device_key, protocol=entry.options.get(CONF_PROTOCOL, DEFAULT_PROTOCOL))
        self.keep_connected: bool = entry.options.get(CONF_KEEP_CONNECTED, DEFAULT_KEEP_CONNECTED)
        self._protocol_option: str = entry.options.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
        self.data = PackwatchData()
        self.misses = 0
        self._probed = False
        self._next: dict[str, float] = {}
        self._last_full = 0.0  # epoch of the last full reading (cells included)
        self._last_point: tuple[float, float, float] | None = None  # (ts, V, A) for energy
        self._energy = {"in_wh": 0.0, "out_wh": 0.0}
        self._store: Store[dict[str, float]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._detector = EventDetector()
        self._unsub_login: CALLBACK_TYPE | None = None
        link.on_unsolicited = self._on_unsolicited
        if isinstance(link, HaWifiLink):
            link.on_change = self._on_link_change
            link.on_login = self._on_login
            link.on_info = self._on_info
            link.on_cloud_event = self._on_cloud_event

    # ----- lifecycle -----

    async def async_load(self) -> None:
        """Restore the energy totals."""
        stored = await self._store.async_load() or {}
        self._energy = {"in_wh": float(stored.get("in_wh", 0.0)), "out_wh": float(stored.get("out_wh", 0.0))}
        self._publish_energy()

    async def async_close(self) -> None:
        """Save, disconnect and stop listening."""
        if self._unsub_login:
            self._unsub_login()
            self._unsub_login = None
        await self._store.async_save(dict(self._energy))
        if self.channel is not None:
            await self.channel.async_stop()
        await self.link.close()

    def apply_options(self, options: dict[str, Any]) -> bool:
        """Apply changed options live. Returns True if the entry must be reloaded."""
        interval = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL[self.connection]))
        self.update_interval = timedelta(seconds=interval)
        self.keep_connected = options.get(CONF_KEEP_CONNECTED, DEFAULT_KEEP_CONNECTED)
        if isinstance(self.link, HaWifiLink) and self.connection == CONN_WIFI_SERVER:
            self.link.set_cloud_mode(options.get(CONF_CLOUD_MODE, DEFAULT_CLOUD_MODE))
            self._refresh_cloud()
            self.async_update_listeners()
        return options.get(CONF_PROTOCOL, DEFAULT_PROTOCOL) != self._protocol_option or self._resolver_changed(options)

    def _resolver_changed(self, options: dict[str, Any]) -> bool:
        cloud = getattr(self.channel, "cloud", None)
        return cloud is not None and (options.get(CONF_CLOUD_RESOLVER) or None) != cloud.resolver

    # ----- device registry -----

    @property
    def device_info(self) -> DeviceInfo:
        info = self.data.info
        device = DeviceInfo(
            identifiers={(DOMAIN, self.device_key)},
            manufacturer=MANUFACTURER,
            name=self.config_entry.title,
            model=info.model,
            sw_version=info.firmware,
            hw_version=info.hardware,
            serial_number=info.serial,
        )
        if self.connection == CONN_BLE:
            device["connections"] = {(CONNECTION_BLUETOOTH, self.config_entry.data[CONF_ADDRESS])}
        return device

    @callback
    def _update_device_registry(self) -> None:
        registry = dr.async_get(self.hass)
        device = registry.async_get_device(identifiers={(DOMAIN, self.device_key)})
        if device is None:
            return
        info = self.data.info
        registry.async_update_device(
            device.id,
            model=info.model,
            sw_version=info.firmware,
            hw_version=info.hardware,
            serial_number=info.serial,
        )

    @property
    def is_connected(self) -> bool:
        if self.connection == CONN_BLE and not self.keep_connected:
            return self.last_update_success and self._probed
        return self.link.connected

    # ----- polling -----

    async def _async_update_data(self) -> PackwatchData:
        try:
            await self._read_cycle()
        except LINK_ERRORS as err:
            # probe again after a reconnect, except for Bluetooth that disconnects between reads
            self._probed = self._probed and self.connection == CONN_BLE and not self.keep_connected
            await self._drop_link()
            if self._summary_fresh():
                return self.data  # a Wi-Fi module still pushes the BMS's own summary
            raise UpdateFailed(str(err) or type(err).__name__) from err
        finally:
            if self.connection == CONN_BLE and not self.keep_connected:
                await self.link.close()  # let the phone app connect between reads
        self._refresh_extras()
        return self.data

    async def _read_cycle(self) -> None:
        if not self.link.connected:
            if self.passive:
                raise LinkError("waiting for the Wi-Fi module to connect")
            await self.link.connect()
        if not self._probed:
            await self._probe()
        snapshot = await self.driver.read_status()
        if snapshot is None:
            self.misses += 1
            if self.misses >= OFFLINE_AFTER_MISSES:
                self.misses = 0
                self._probed = False
                raise LinkError(f"no answer to the last {OFFLINE_AFTER_MISSES} status reads")
            LOGGER.debug("%s: status read not answered (%d)", self.name, self.misses)
            return  # keep the last reading for now
        self.misses = 0
        self._apply_snapshot(snapshot, full=True)
        await self._slow_reads()

    async def _probe(self) -> None:
        info = await self.driver.probe()
        if not self.driver.capabilities:
            raise LinkError("the BMS did not answer")
        self.data.info = info.merge(self.data.info)  # fresh values win; keep the module's firmware
        self._probed = True
        now = time.monotonic()
        self._next = {
            "counters": now,
            "totals": now,
            "settings": now + 5,
            "clock": now + 30,
            "info": now + INFO_INTERVAL,
        }
        LOGGER.debug(
            "%s: %s protocol, capabilities %s",
            self.name,
            self.driver.protocol,
            sorted(self.driver.capabilities),
        )
        self._update_device_registry()

    async def _slow_reads(self) -> None:
        now = time.monotonic()
        cadence = {
            "counters": COUNTERS_INTERVAL,
            "totals": TOTALS_INTERVAL,
            "settings": SETTINGS_INTERVAL,
            "clock": CLOCK_INTERVAL,
            "info": INFO_INTERVAL,
        }
        for what, interval in cadence.items():
            if self._next.get(what, 0.0) > now:
                continue
            self._next[what] = now + interval
            try:
                await getattr(self, f"_read_{what}")()
            except ValueError as err:  # a block that did not decode; the next round retries
                LOGGER.debug("%s: %s read failed: %s", self.name, what, err)

    async def _read_counters(self) -> None:
        if (counters := await self.driver.read_counters()) is not None:
            self._set_counters(counters)

    async def _read_totals(self) -> None:
        if totals := await self.driver.read_totals():
            self.data.totals = totals

    async def _read_settings(self) -> None:
        if settings := await self.driver.read_settings():
            self.data.settings = settings
            if "capacity" in settings and self.driver.totals:
                self.data.totals = self.driver.totals

    async def _read_clock(self) -> None:
        clock = await self.driver.read_clock()
        text = clock.get("clock") if clock else None
        parsed = dt_util.parse_datetime(text) if text else None
        if parsed is None:
            return
        if parsed.tzinfo is None:  # the BMS keeps local time without a zone
            parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
        self.data.clock = parsed
        self.data.clock_drift = round(parsed.timestamp() - time.time())

    async def _read_info(self) -> None:
        if info := await self.driver.read_info():
            self.data.info = info.merge(self.data.info)
            self._update_device_registry()

    async def _drop_link(self) -> None:
        if not self.passive:  # a Wi-Fi module reconnects by itself; never drop its session
            await self.link.close()

    def _summary_fresh(self) -> bool:
        s = self.data.snapshot
        return self.passive and s is not None and s.source == "summary" and time.time() - s.ts < SUMMARY_FALLBACK

    @callback
    def _refresh_extras(self) -> None:
        if self.connection == CONN_BLE:
            service_info = bluetooth.async_last_service_info(
                self.hass, self.config_entry.data[CONF_ADDRESS], connectable=False
            )
            self.data.rssi = service_info.rssi if service_info else None
        self._refresh_cloud()

    @callback
    def _refresh_cloud(self) -> None:
        if self.channel is not None:
            self.data.cloud = self.channel.cloud_state()

    # ----- readings -----

    @callback
    def _apply_snapshot(self, s: Snapshot, full: bool) -> None:
        s.device_id = self.device_key
        if s.total_charge_ah is None and self.driver.totals:
            s.total_charge_ah = self.driver.totals.get("total_charge_ah")
            s.total_discharge_ah = self.driver.totals.get("total_discharge_ah")
        self.data.snapshot = s
        self.data.last_reading = dt_util.utc_from_timestamp(s.ts)
        if full:
            self._last_full = s.ts
        self._integrate(s)
        for event in self._detector.snapshot(s):
            self._fire(event)

    @callback
    def _set_counters(self, counters: ProtectionCounters) -> None:
        self.data.counters = counters
        _changed, events = self._detector.counters_changed(self.device_key, counters, time.time())
        for event in events:
            self._fire(event)

    @callback
    def _integrate(self, s: Snapshot) -> None:
        if s.voltage is None or s.current is None:
            return
        last, self._last_point = self._last_point, (s.ts, s.voltage, s.current)
        if last is None or not 0 < s.ts - last[0] <= ENERGY_MAX_GAP:
            return
        wh = (last[1] * last[2] + s.voltage * s.current) / 2 * (s.ts - last[0]) / 3600
        if wh >= 0:
            self._energy["in_wh"] += wh
        else:
            self._energy["out_wh"] -= wh
        self._publish_energy()
        self._store.async_delay_save(lambda: dict(self._energy), STORAGE_SAVE_DELAY)

    def _publish_energy(self) -> None:
        self.data.energy_in_kwh = round(self._energy["in_wh"] / 1000, 4)
        self.data.energy_out_kwh = round(self._energy["out_wh"] / 1000, 4)

    # ----- pushed data and link events -----

    @callback
    def _on_unsolicited(self, frame: bytes) -> None:
        decoded = self.driver.decode_unsolicited(frame)
        if isinstance(decoded, Snapshot):
            full = decoded.source == "up-status" or (decoded.source == "classic" and bool(decoded.cells))
            if not full and time.time() - self._last_full < SUMMARY_FALLBACK:
                return  # a full reading is fresh; the summary adds nothing
            current = self.data.snapshot
            if current is not None and decoded.ts <= current.ts:
                return
            self._apply_snapshot(decoded, full)
            self._refresh_extras()
            self.async_set_updated_data(self.data)
        elif isinstance(decoded, ProtectionCounters):
            self._set_counters(decoded)
            self.async_update_listeners()
        elif isinstance(decoded, BmsInfo):
            self._on_info(decoded)
        elif isinstance(decoded, dict) and "totals" in decoded:
            self.data.totals = decoded["totals"]
            self.async_update_listeners()

    @callback
    def _on_info(self, info: BmsInfo) -> None:
        self.data.info.merge(info)
        self._update_device_registry()
        self.async_update_listeners()

    @callback
    def _on_login(self, login: Any) -> None:
        self.data.info.module_firmware = login.module_firmware or self.data.info.module_firmware
        self._probed = False  # it may be another BMS now; probe again once the module settles
        self._fire(
            Event(
                self.device_key,
                "link",
                "Wi-Fi module logged in",
                data={"module_firmware": login.module_firmware},
            )
        )
        self._refresh_when_settled()

    @callback
    def _refresh_when_settled(self) -> None:
        """Read as soon as the module has settled after its login, not at the next interval."""
        if self._unsub_login:
            self._unsub_login()
        self._unsub_login = async_call_later(self.hass, WIFI_SETTLE_SECONDS + 1, self._refresh_after_login)

    @callback
    def _refresh_after_login(self, _now: datetime) -> None:
        self._unsub_login = None
        self.config_entry.async_create_task(self.hass, self.async_request_refresh())

    @callback
    def _on_link_change(self) -> None:
        link = self.link
        if (
            isinstance(link, HaWifiLink)
            and link.logged_in_at is not None
            and not link.connected
            and self._unsub_login is None
        ):
            self._refresh_when_settled()  # module seen talking without a login (HA MQTT, after a restart)
        self._refresh_cloud()
        self.async_update_listeners()

    @callback
    def _on_cloud_event(self, kind: str, message: str, data: dict[str, Any]) -> None:
        self._fire(Event(self.device_key, kind, message, data=data))
        LOGGER.warning("%s: %s", self.name, message)

    @callback
    def _fire(self, event: Event) -> None:
        registry = dr.async_get(self.hass)
        device = registry.async_get_device(identifiers={(DOMAIN, self.device_key)})
        self.hass.bus.async_fire(
            EVENT_PACKWATCH,
            {
                "device_id": device.id if device else None,
                "entry_id": self.config_entry.entry_id,
                "kind": event.kind,
                "severity": str(event.severity),
                "message": event.message,
                "data": event.data,
            },
        )


PackwatchConfigEntry: TypeAlias = ConfigEntry[PackwatchCoordinator]
