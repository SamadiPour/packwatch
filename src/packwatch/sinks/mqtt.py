"""MQTT publisher with Home Assistant discovery.

Topics (base = mqtt.base_topic, default "packwatch"):
  <base>/status                    online / offline (retained, last will)
  <base>/<device>/availability     online / offline (retained)
  <base>/<device>/state            JSON reading (retained if mqtt.retain)
  <base>/<device>/counters         JSON protection trip counters (retained)
  <base>/<device>/info             JSON identity (retained)
  <base>/<device>/event            JSON event (not retained)
Home Assistant discovery configs go to <discovery_prefix>/<component>/packwatch_<device>/<key>/config and
are sent again whenever Home Assistant announces itself on <discovery_prefix>/status.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from ..config import Mqtt
from ..model import DeviceInfo, Event, ProtectionCounters, Snapshot
from ..transports.wifi.mqtt import MqttClient, MqttError

if TYPE_CHECKING:
    from ..core.app import App

log = logging.getLogger(__name__)

# key, name, unit, device_class, state_class, icon, entity_category
SENSORS: list[tuple[str, str, str | None, str | None, str | None, str | None, str | None]] = [
    ("voltage", "Voltage", "V", "voltage", "measurement", None, None),
    ("current", "Current", "A", "current", "measurement", None, None),
    ("power", "Power", "W", "power", "measurement", None, None),
    ("soc", "State of charge", "%", "battery", "measurement", None, None),
    ("soh", "State of health", "%", None, "measurement", "mdi:battery-heart-variant", None),
    ("remaining_ah", "Remaining capacity", "Ah", None, "measurement", "mdi:battery-50", None),
    ("remaining_wh", "Remaining energy", "Wh", "energy_storage", "measurement", None, None),
    ("full_ah", "Full capacity", "Ah", None, "measurement", "mdi:battery", None),
    ("cycles", "Cycles", None, None, "total_increasing", "mdi:battery-sync", None),
    ("status", "Status", None, "enum", None, "mdi:battery-charging", None),
    ("cell_min", "Lowest cell", "mV", "voltage", "measurement", None, None),
    ("cell_max", "Highest cell", "mV", "voltage", "measurement", None, None),
    ("cell_avg", "Average cell", "mV", "voltage", "measurement", None, None),
    ("cell_spread", "Cell spread", "mV", "voltage", "measurement", "mdi:scale-unbalanced", None),
    ("cell_min_index", "Lowest cell number", None, None, None, "mdi:numeric", "diagnostic"),
    ("cell_max_index", "Highest cell number", None, None, None, "mdi:numeric", "diagnostic"),
    ("temp_max", "Highest temperature", "°C", "temperature", "measurement", None, None),
    ("temp_min", "Lowest temperature", "°C", "temperature", "measurement", None, None),
    ("temp_mos", "MOSFET temperature", "°C", "temperature", "measurement", None, None),
    ("temp_ambient", "Board temperature", "°C", "temperature", "measurement", None, None),
    ("charge_voltage_limit", "Charge voltage limit", "V", "voltage", "measurement", None, "diagnostic"),
    ("charge_current_limit", "Charge current limit", "A", "current", "measurement", None, "diagnostic"),
    ("discharge_voltage_limit", "Discharge voltage limit", "V", "voltage", "measurement", None, "diagnostic"),
    ("discharge_current_limit", "Discharge current limit", "A", "current", "measurement", None, "diagnostic"),
    ("total_charge_ah", "Lifetime charge", "Ah", None, "total_increasing", "mdi:battery-arrow-up", "diagnostic"),
    ("total_discharge_ah", "Lifetime discharge", "Ah", None, "total_increasing", "mdi:battery-arrow-down",
     "diagnostic"),
    ("energy_in_kwh", "Energy charged", "kWh", "energy", "total_increasing", None, None),
    ("energy_out_kwh", "Energy discharged", "kWh", "energy", "total_increasing", None, None),
    ("time_to_empty_h", "Time to empty", "h", "duration", "measurement", None, None),
    ("time_to_full_h", "Time to full", "h", "duration", "measurement", None, None),
    ("faults", "Protection", None, None, None, "mdi:shield-alert", None),
    ("alarms", "Alarms", None, None, None, "mdi:alert", None),
]
BINARY = [
    ("charge_fet", "Charge switch", "power", None),
    ("discharge_fet", "Discharge switch", "power", None),
    ("balancing", "Balancing", None, "diagnostic"),
    ("protection", "Protection active", "problem", None),
    ("alarm", "Alarm active", "problem", None),
]


def state_payload(s: Snapshot, cells: bool = True) -> dict[str, Any]:
    d: dict[str, Any] = {"ts": round(s.ts, 1), "source": s.source}
    for key, *_ in SENSORS:
        if key in ("faults", "alarms"):
            d[key] = ", ".join(getattr(s, key)) or "none"
        elif key in ("energy_in_kwh", "energy_out_kwh"):
            d[key] = s.extra.get(key)
        elif key == "status":
            d[key] = str(s.status)
        else:
            d[key] = s.metric(key)
    d["charge_fet"] = s.charge_fet
    d["discharge_fet"] = s.discharge_fet
    d["balancing"] = bool(s.balancing)
    d["balancing_cells"] = s.balancing
    d["protection"] = bool(s.faults)
    d["alarm"] = bool(s.alarms)
    if cells:
        for i, mv in enumerate(s.cells, 1):
            d[f"cell{i}"] = mv
        for i, t in enumerate(s.temps, 1):
            d[f"temp{i}"] = t
    return d


class MqttSink:
    def __init__(self, app: App, cfg: Mqtt) -> None:
        self.app, self.cfg = app, cfg
        self.enabled = True
        self.client: MqttClient | None = None
        self.state = "stopped"
        self.error: str | None = None
        self.published = 0
        self._task: asyncio.Task | None = None
        self._last: dict[str, float] = {}
        self._announced: dict[str, tuple[int, int]] = {}  # device -> (cells, temps) announced
        self._counter_keys: dict[str, list[str]] = {}

    def describe(self) -> dict[str, Any]:
        return {"type": "mqtt", "state": self.state, "error": self.error, "published": self.published,
                "broker": f"{self.cfg.host}:{self.cfg.port}"}

    @property
    def base(self) -> str:
        return self.cfg.base_topic.rstrip("/")

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="mqtt-sink")
        self.app.bus.subscribe("snapshot", self._on_snapshot)
        self.app.bus.subscribe("event", self._on_event)
        self.app.bus.subscribe("counters", self._on_counters)
        self.app.bus.subscribe("info", self._on_info)
        self.app.bus.subscribe("state", self._on_state)

    async def stop(self) -> None:
        if self.client and self.client.connected:
            with contextlib.suppress(Exception):
                await self.client.publish(f"{self.base}/status", "offline", retain=True)
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self.client:
            await self.client.close()

    async def _run(self) -> None:
        delay = 5.0
        while True:
            try:
                self.state = "connecting"
                self.client = MqttClient(self.cfg.host, self.cfg.port, client_id=self.cfg.client_id,
                                         username=self.cfg.username or None, password=self.cfg.password or None,
                                         tls=self.cfg.tls, will=(f"{self.base}/status", b"offline", True))
                self.client.on_message = self._on_message
                await self.client.connect()
                await self.client.publish(f"{self.base}/status", "online", retain=True)
                if self.cfg.discovery:
                    await self.client.subscribe([f"{self.cfg.discovery_prefix}/status"])
                self.state, self.error, delay = "connected", None, 5.0
                self._announced.clear()
                for device_id, runner in self.app.runners.items():
                    await self._availability(device_id, runner.state)
                    if runner.last_snapshot:
                        await self._on_snapshot(runner.last_snapshot)
                assert self.client.closed is not None
                await self.client.closed
                self.state = "disconnected"
            except asyncio.CancelledError:
                raise
            except (MqttError, OSError) as e:
                self.state, self.error = "error", str(e)
                log.warning("MQTT %s:%s: %s", self.cfg.host, self.cfg.port, e)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    async def _on_message(self, topic: str, payload: bytes) -> None:
        if topic == f"{self.cfg.discovery_prefix}/status" and payload == b"online":
            self._announced.clear()  # Home Assistant restarted: announce again with the next reading
            self._counter_keys.clear()

    async def publish_raw(self, topic: str, payload: str | bytes, retain: bool = False) -> None:
        if self.client and self.client.connected:
            await self.client.publish(topic, payload, retain=retain)
            self.published += 1

    async def _pub(self, topic: str, data: Any, retain: bool = False) -> None:
        if not self.enabled:
            return
        await self.publish_raw(topic, json.dumps(data, separators=(",", ":"), default=str), retain)

    async def _availability(self, device_id: str, state: str) -> None:
        await self.publish_raw(f"{self.base}/{device_id}/availability",
                               "online" if state in ("online", "sleeping") else "offline", retain=True)

    async def _on_state(self, payload: tuple[str, dict[str, Any]]) -> None:
        if self.enabled:
            await self._availability(payload[0], payload[1]["state"])

    async def _on_snapshot(self, s: Snapshot) -> None:
        if not self.enabled or not self.client or not self.client.connected:
            return
        if self.cfg.min_interval and time.time() - self._last.get(s.device_id, 0) < self.cfg.min_interval:
            return
        self._last[s.device_id] = time.time()
        if self.cfg.discovery:
            dims = (len(s.cells) if self.cfg.cells else 0, len(s.temps) if self.cfg.cells else 0)
            if self._announced.get(s.device_id, (-1, -1)) < dims or s.device_id not in self._announced:
                await self._discovery(s.device_id, *dims)
                self._announced[s.device_id] = dims
        await self._pub(f"{self.base}/{s.device_id}/state", state_payload(s, self.cfg.cells), self.cfg.retain)

    async def _on_event(self, e: Event) -> None:
        await self._pub(f"{self.base}/{e.device_id}/event", e.to_dict())

    async def _on_counters(self, payload: tuple[str, ProtectionCounters]) -> None:
        device_id, c = payload
        await self._pub(f"{self.base}/{device_id}/counters", c.to_dict(), True)
        if self.cfg.discovery and self._counter_keys.get(device_id) != list(c.counts):
            self._counter_keys[device_id] = list(c.counts)
            for name in c.counts:
                key = "counter_" + name.replace(" ", "_").replace("-", "_")
                await self._config("sensor", device_id, key, {
                    "name": f"Trips: {name}", "state_topic": f"{self.base}/{device_id}/counters",
                    "value_template": f"{{{{ value_json[{json.dumps(name)}] }}}}", "state_class": "total_increasing",
                    "icon": "mdi:counter", "entity_category": "diagnostic"})

    async def _on_info(self, payload: tuple[str, DeviceInfo]) -> None:
        device_id, info = payload
        await self._pub(f"{self.base}/{device_id}/info", info.to_dict(), True)

    def _device(self, device_id: str) -> dict[str, Any]:
        r = self.app.runners.get(device_id)
        info = r.info if r else DeviceInfo()
        d = {"identifiers": [f"packwatch_{device_id}"], "name": r.cfg.name if r else device_id,
             "manufacturer": "JBD", "model": info.model or "BMS"}
        if info.firmware:
            d["sw_version"] = info.firmware
        return d

    async def _config(self, component: str, device_id: str, key: str, body: dict[str, Any]) -> None:
        body = {
            "unique_id": f"packwatch_{device_id}_{key}",
            "object_id": f"packwatch_{device_id}_{key}",
            "availability": [{"topic": f"{self.base}/status"}, {"topic": f"{self.base}/{device_id}/availability"}],
            "availability_mode": "all",
            "device": self._device(device_id),
            "origin": {"name": "packwatch", "sw_version": __import__("packwatch").__version__,
                       "support_url": "https://github.com/SamadiPour/packwatch"},
            **body,
        }
        topic = f"{self.cfg.discovery_prefix}/{component}/packwatch_{device_id}/{key}/config"
        await self.publish_raw(topic, json.dumps(body, separators=(",", ":")), retain=True)

    async def _discovery(self, device_id: str, cells: int, temps: int) -> None:
        state = f"{self.base}/{device_id}/state"
        for key, name, unit, dclass, sclass, icon, cat in SENSORS:
            body: dict[str, Any] = {"name": name, "state_topic": state,
                                    "value_template": f"{{{{ value_json.{key} }}}}"}
            if unit:
                body["unit_of_measurement"] = unit
            if dclass:
                body["device_class"] = dclass
            if sclass:
                body["state_class"] = sclass
            if icon:
                body["icon"] = icon
            if cat:
                body["entity_category"] = cat
            if key == "status":
                body["options"] = ["idle", "charging", "discharging", "unknown"]
            if key in ("cell_min", "cell_max", "cell_avg", "cell_spread"):
                body["suggested_display_precision"] = 0
            await self._config("sensor", device_id, key, body)
        for i in range(1, cells + 1):
            await self._config("sensor", device_id, f"cell{i}", {
                "name": f"Cell {i}", "state_topic": state, "value_template": f"{{{{ value_json.cell{i} }}}}",
                "unit_of_measurement": "mV", "device_class": "voltage", "state_class": "measurement",
                "suggested_display_precision": 0})
        for i in range(1, temps + 1):
            await self._config("sensor", device_id, f"temp{i}", {
                "name": f"Temperature {i}", "state_topic": state, "value_template": f"{{{{ value_json.temp{i} }}}}",
                "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"})
        for key, name, dclass, cat in BINARY:
            body = {"name": name, "state_topic": state,
                    "value_template": f"{{{{ 'ON' if value_json.{key} else 'OFF' }}}}"}
            if dclass:
                body["device_class"] = dclass
            if cat:
                body["entity_category"] = cat
            await self._config("binary_sensor", device_id, key, body)
