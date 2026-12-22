"""The application: builds links, drivers and runners from the config, records everything, and runs
the Wi-Fi module server, sinks, alerts, maintenance and the web server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from typing import Any

from ..config import Config, Device
from ..drivers import JbdDriver
from ..model import DeviceInfo, Event, ProtectionCounters, Severity, Snapshot
from ..storage import Database
from ..storage.rollup import rollup
from ..transports.base import Link
from ..transports.wifi import CloudMode, CloudSettings, ModuleServer, WifiModuleLink
from ..transports.wifi.broker import BrokerChannel
from .alerts import AlertEngine
from .bus import Bus
from .device import DeviceRunner, Sink
from .events import EventDetector, merge_settings, settings_diff

log = logging.getLogger(__name__)

SUMMARY_FALLBACK = 90.0  # store the BMS's own summary only when no full reading came for this long
MAX_GAP = 600.0


def split_hostport(text: str, default_port: int) -> tuple[str, int]:
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        return host, int(rest.lstrip(":") or default_port)
    if text.count(":") == 1:
        host, port = text.split(":")
        return host or "0.0.0.0", int(port)
    return text, default_port


def make_link(d: Device) -> Link:
    if d.transport == "ble":
        from ..transports.ble import BleLink
        return BleLink(d.address, name=d.name, min_rssi=d.min_rssi or None)
    if d.transport == "serial":
        from ..transports.serial import SerialLink
        return SerialLink(d.address, d.baudrate, name=d.name)
    if d.transport == "tcp":
        from ..transports.tcp import TcpLink
        host, port = split_hostport(d.address, 8899)
        return TcpLink(host, port, name=d.name)
    if d.transport == "simulator":
        from ..simulator import SimBattery, SimBms, SimLink
        speed = float(d.address) if d.address.replace(".", "").isdigit() else 1.0
        return SimLink(SimBms(SimBattery(speed=speed, seed=abs(hash(d.id)) % 1000)), name=d.name)
    raise ValueError(f"no link for transport {d.transport}")


class App(Sink):
    def __init__(self, cfg: Config, db: Database | None = None) -> None:
        self.cfg = cfg
        self.bus = Bus()
        self.db = db or Database(cfg.db_path if cfg.storage.path != ":memory:" else ":memory:")
        self.detector = EventDetector()
        self.alerts = AlertEngine(cfg)
        self.runners: dict[str, DeviceRunner] = {}
        self.wifi_links: dict[str, WifiModuleLink] = {}
        self.module_server: ModuleServer | None = None
        self.broker: BrokerChannel | None = None
        self.sinks: dict[str, Any] = {}
        self.web: Any = None
        self.started = time.time()
        self.energy: dict[str, dict[str, float]] = {}
        self._last_point: dict[str, tuple[float, float, float]] = {}
        self._last_stored: dict[str, float] = {}
        self._last_full: dict[str, float] = {}
        self._last_settings: dict[str, dict[str, Any]] = {}
        self._gap_logged: set[str] = set()
        self._tasks: list[asyncio.Task] = []
        self.overrides: dict[str, Any] = {}

    # ----- lifecycle -----

    async def start(self) -> None:
        await self.db.open()
        self.overrides = await self.db.all_kv()
        self.energy = self.overrides.get("energy", {}) or {}
        for d in self.cfg.devices:
            if d.enabled:
                await self.add_device(d)
        if self.cfg.wifi.enabled:
            await self._start_wifi()
        await self._start_sinks()
        if self.cfg.web.enabled:
            from ..web.server import WebServer
            host, port = split_hostport(self.cfg.web.listen, 8080)
            self.web = WebServer(self, host, port)
            await self.web.start()
        self._tasks = [asyncio.create_task(self._maintenance(), name="maintenance"),
                       asyncio.create_task(self._watchdog(), name="watchdog")]
        await self.event(Event("packwatch", "app", f"packwatch started with {len(self.runners)} device(s)"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for r in list(self.runners.values()):
            await r.stop()
        if self.module_server:
            await self.module_server.close()
        if self.broker:
            await self.broker.close()
        for s in self.sinks.values():
            with contextlib.suppress(Exception):
                await s.stop()
        if self.web:
            await self.web.stop()
        await self.db.set_kv("energy", self.energy)
        await self.bus.drain()
        await self.db.close()

    async def run_forever(self) -> None:
        await self.start()
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    # ----- devices -----

    async def add_device(self, d: Device) -> DeviceRunner:
        if d.transport == "wifi":
            link: Link = self.wifi_links.get(d.address.lower()) or self._wifi_link(d)
        else:
            link = make_link(d)
        if self.cfg.storage.raw_retention_days > 0:
            link.on_raw = lambda direction, frame, _id=d.id: self.db.add_raw(_id, time.time(), direction, frame)
        driver = JbdDriver(link, d.id, protocol=d.protocol, address=d.up_address, timeout=d.timeout or None)
        runner = DeviceRunner(d, link, driver, self)
        self.runners[d.id] = runner
        await self.db.upsert_device(d.id, d.name, d.transport, d.address if d.transport != "wifi" else "", d.protocol)
        runner.start()
        return runner

    def _wifi_link(self, d: Device) -> WifiModuleLink:
        mode = self.overrides.get(f"cloud:{d.id}") or d.cloud or self.cfg.wifi.cloud
        link = WifiModuleLink(d.address, name=d.name, settle_seconds=self.cfg.wifi.settle_seconds,
                              cloud_mode=CloudMode(mode))
        link.on_login = lambda login, _id=d.id: self._on_login(_id, login)
        link.on_info = lambda info, _id=d.id: self.on_info(_id, info)
        link.on_cloud_event = lambda kind, msg, data, _id=d.id: self._spawn(self.event(
            Event(_id, kind, msg, Severity.WARNING, data=data)))
        self.wifi_links[d.address.lower()] = link
        return link

    def _on_login(self, device_id: str, login: Any) -> None:
        r = self.runners.get(device_id)
        if r is not None and login.module_firmware:
            r.info.module_firmware = login.module_firmware
        self._spawn(self.event(Event(
            device_id, "link", f"Wi-Fi module logged in (firmware {login.module_firmware}, BMS {login.bms_name})",
            data={"module_firmware": login.module_firmware, "bms_name": login.bms_name})))

    def _resolve_module(self, client_id: str, peer: str) -> WifiModuleLink | None:
        key = client_id.lower()
        if key in self.wifi_links:
            return self.wifi_links[key]
        wildcard = self.wifi_links.get("*")
        if wildcard is not None and (not wildcard.attached or wildcard.module_id == client_id):
            wildcard.module_id = client_id  # address "*": the first module that connects
            return wildcard
        if not self.cfg.wifi.auto_add:
            return None
        slug = re.sub(r"[^a-zA-Z0-9]", "", client_id)[-8:].lower() or "module"
        d = Device(id=f"wifi_{slug}", name=f"Wi-Fi {slug}", transport="wifi", address=client_id)
        link = self._wifi_link(d)
        self._spawn(self.add_device(d))
        self._spawn(self.event(Event(d.id, "link", f"new Wi-Fi module from {peer} added as {d.id}")))
        return link

    async def _start_wifi(self) -> None:
        w = self.cfg.wifi
        if w.mode == "broker":
            b = w.broker
            self.broker = BrokerChannel(b.host, b.port, self._resolve_module, username=b.username or None,
                                        password=b.password or None, tls=b.tls, topic_root=b.topic_root)
            await self.broker.start()
            return
        host, port = split_hostport(w.listen, 1883)
        self.module_server = ModuleServer(
            host, port, self._resolve_module,
            cloud=CloudSettings(w.cloud_host, w.cloud_port, w.cloud_resolver or None))
        await self.module_server.start()

    async def set_cloud_mode(self, device_id: str, mode: str) -> dict[str, Any]:
        r = self.runners.get(device_id)
        if not r or not isinstance(r.link, WifiModuleLink):
            raise ValueError("not a Wi-Fi module device")
        old = r.link.cloud_mode
        r.link.set_cloud_mode(CloudMode(mode))
        await self.db.set_kv(f"cloud:{device_id}", mode)
        self.overrides[f"cloud:{device_id}"] = mode
        await self.event(Event(device_id, "cloud", f"cloud relay {old} -> {mode}", Severity.INFO,
                               data={"old": str(old), "new": mode}))
        return self.cloud_state(device_id) or {}

    def cloud_state(self, device_id: str) -> dict[str, Any] | None:
        r = self.runners.get(device_id)
        if not r or not isinstance(r.link, WifiModuleLink):
            return None
        relay = self.module_server.relay_state(r.link.module_id) if self.module_server else None
        return relay or {"mode": str(r.link.cloud_mode), "state": "stopped", "error": None,
                         "host": self.cfg.wifi.cloud_host, **r.link.cloud_stats}

    # ----- sinks -----

    async def _start_sinks(self) -> None:
        if self.cfg.mqtt.enabled:
            from ..sinks.mqtt import MqttSink
            self.sinks["mqtt"] = MqttSink(self, self.cfg.mqtt)
        if self.cfg.influxdb.enabled:
            from ..sinks.influx import InfluxSink
            self.sinks["influxdb"] = InfluxSink(self, self.cfg.influxdb)
        for name, sink in self.sinks.items():
            sink.enabled = self.overrides.get(f"sink:{name}", True)
            await sink.start()
        mqtt = self.sinks.get("mqtt")
        for n in self.alerts.notifiers.values():
            if mqtt is not None:
                n.mqtt_publish = mqtt.publish_raw

    async def set_sink_enabled(self, name: str, enabled: bool) -> None:
        sink = self.sinks.get(name)
        if sink is None:
            raise ValueError(f"no sink named {name}")
        sink.enabled = enabled
        await self.db.set_kv(f"sink:{name}", enabled)
        await self.event(Event("packwatch", "config", f"{name} {'enabled' if enabled else 'disabled'}"))

    # ----- recording (Sink interface) -----

    def _spawn(self, coro: Any) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.append(t)
        t.add_done_callback(lambda x: self._tasks.remove(x) if x in self._tasks else None)

    async def event(self, e: Event, notify: list[str] | None = None) -> None:
        await self.db.add_event(e)
        self.bus.publish("event", e)
        level = {"info": logging.INFO, "warning": logging.WARNING, "critical": logging.ERROR}[str(e.severity)]
        log.log(level, "%s %s: %s", e.device_id, e.kind, e.message)
        if notify is not None:
            await self.alerts.notify(e, notify)
        elif e.severity != Severity.INFO and e.kind in ("counter", "link", "protection"):
            await self.alerts.notify(e)

    def _integrate(self, s: Snapshot) -> None:
        if s.voltage is None or s.current is None:
            return
        e = self.energy.setdefault(s.device_id, {"in_wh": 0.0, "out_wh": 0.0})
        last = self._last_point.get(s.device_id)
        self._last_point[s.device_id] = (s.ts, s.voltage, s.current)
        if last and 0 < s.ts - last[0] <= MAX_GAP:
            p = (last[1] * last[2] + s.voltage * s.current) / 2
            wh = p * (s.ts - last[0]) / 3600
            if wh >= 0:
                e["in_wh"] += wh
            else:
                e["out_wh"] -= wh
        s.extra["energy_in_kwh"] = round(e["in_wh"] / 1000, 4)
        s.extra["energy_out_kwh"] = round(e["out_wh"] / 1000, 4)

    def on_snapshot(self, s: Snapshot) -> None:
        if s.source == "summary" or (s.source == "classic" and not s.cells):
            if time.time() - self._last_full.get(s.device_id, 0) < SUMMARY_FALLBACK:
                return  # a full reading is fresh; the summary adds nothing
        else:
            self._last_full[s.device_id] = s.ts
        self._gap_logged.discard(s.device_id)
        self._integrate(s)
        events = self.detector.snapshot(s)
        fired = self.alerts.evaluate(s)
        interval = self.cfg.storage.sample_interval
        if not interval or events or s.ts - self._last_stored.get(s.device_id, 0) >= interval:
            self._last_stored[s.device_id] = s.ts
            self.db.add_sample(s)
        self.bus.publish("snapshot", s)
        for e in events:
            self._spawn(self.event(e))
        for e, targets in fired:
            self._spawn(self.event(e, targets))

    def on_counters(self, device_id: str, c: ProtectionCounters) -> None:
        now = time.time()
        changed, events = self.detector.counters_changed(device_id, c, now)
        if changed:
            self._spawn(self.db.add_counters(device_id, now, c))
            self.bus.publish("counters", (device_id, c))
        for e in events:
            self._spawn(self.event(e))

    def on_info(self, device_id: str, info: DeviceInfo) -> None:
        r = self.runners.get(device_id)
        name = r.cfg.name if r else device_id
        self._spawn(self.db.upsert_device(device_id, name, r.cfg.transport if r else "",
                                          r.cfg.address if r and r.cfg.transport != "wifi" else "",
                                          getattr(r.driver, "protocol", "") if r else "", info))
        self._spawn(self._config(device_id, "info", info.to_dict()))
        self.bus.publish("info", (device_id, info))

    def on_config(self, device_id: str, kind: str, data: dict[str, Any]) -> None:
        self._spawn(self._config(device_id, kind, data))

    async def _known_settings(self, device_id: str) -> dict[str, Any] | None:
        """Last known value of every settings section: from memory, else from the stored history. Older
        versions stored reads with sections missing, so the newest row alone may be incomplete."""
        if device_id in self._last_settings:
            return self._last_settings[device_id]
        known: dict[str, Any] = {}
        for row in await self.db.config(device_id, "settings", 20):  # newest first
            known = merge_settings(row["data"], known)
        return known or None

    async def _config(self, device_id: str, kind: str, data: dict[str, Any]) -> None:
        old = None
        if kind == "settings":
            old = await self._known_settings(device_id)
            data = self._last_settings[device_id] = merge_settings(old, data)
        stored = await self.db.add_config(device_id, kind, data)
        if kind == "clock" and "clock" in data:
            import datetime as dt
            with contextlib.suppress(ValueError):
                drift = dt.datetime.strptime(data["clock"], "%Y-%m-%d %H:%M:%S").timestamp() - time.time()
                key = f"clock_drift:{device_id}"
                last = self.overrides.get(key)
                # Log a wrong clock once, and again only when the offset moves by more than 5 minutes.
                if abs(drift) > 300 and (last is None or abs(drift - last) > 300):
                    await self.event(Event(device_id, "clock", f"BMS clock is {drift / 60:+.0f} min off",
                                           Severity.WARNING, data={"drift_s": round(drift)}))
                    self.overrides[key] = round(drift)
                    await self.db.set_kv(key, round(drift))
            return
        if stored and kind == "settings":
            changes = settings_diff(old, data)
            if changes:
                await self.event(Event(device_id, "config", "BMS settings changed: " + "; ".join(changes[:12]),
                                       Severity.WARNING, data={"changes": changes}))
        self.bus.publish("config", (device_id, kind, data))

    def on_state(self, device_id: str, state: dict[str, Any]) -> None:
        self.bus.publish("state", (device_id, state))
        st = state["state"]
        if st in ("online", "offline", "error"):
            sev = Severity.INFO if st == "online" else Severity.WARNING
            msg = {"online": "connected", "offline": "connection lost", "error": "error"}[st]
            if state.get("error"):
                msg += f": {state['error']}"
            self._spawn(self.event(Event(device_id, "link", msg, sev, data=state)))

    # ----- background -----

    async def _maintenance(self) -> None:
        last_prune = 0.0
        while True:
            await asyncio.sleep(300)
            try:
                for device_id in list(self.runners):
                    await rollup(self.db, device_id)
                await self.db.set_kv("energy", self.energy)
                if time.time() - last_prune > 86400:
                    last_prune = time.time()
                    s = self.cfg.storage
                    pruned = await self.db.prune(s.retention_days, s.raw_retention_days, s.event_retention_days)
                    if any(pruned.values()):
                        log.info("pruned %s", pruned)
            except Exception:
                log.exception("maintenance failed")

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(30)
            now = time.time()
            for r in self.runners.values():
                limit = max(300.0, 5 * r.cfg.status_interval())
                last = r.last_ok or self.started
                if now - last > limit and r.id not in self._gap_logged:
                    self._gap_logged.add(r.id)
                    await self.event(Event(r.id, "link", f"no data for {int((now - last) / 60)} min "
                                                         f"(state {r.state})", Severity.WARNING))

    # ----- views -----

    def overview(self) -> dict[str, Any]:
        return {
            "version": __import__("packwatch").__version__,
            "started": self.started,
            "devices": [self.device_view(i) for i in self.runners],
            "wifi": {"enabled": self.cfg.wifi.enabled, "mode": self.cfg.wifi.mode,
                     "listen": self.cfg.wifi.listen if self.cfg.wifi.enabled else None,
                     "modules": sorted(self.module_server.sessions) if self.module_server else []},
            "sinks": {n: {"enabled": s.enabled, **s.describe()} for n, s in self.sinks.items()},
            "alerts": self.alerts.describe(),
        }

    def device_view(self, device_id: str) -> dict[str, Any]:
        r = self.runners[device_id]
        out = r.describe()
        out["cloud"] = self.cloud_state(device_id)
        e = self.energy.get(device_id, {})
        out["energy_kwh"] = {"in": round(e.get("in_wh", 0.0) / 1000, 3), "out": round(e.get("out_wh", 0.0) / 1000, 3)}
        return out
