"""Configuration: one TOML file, validated into dataclasses.

Secrets can stay out of the file: a string value "env:NAME" is read from the environment variable
NAME, "file:/path" from a file (Docker/systemd credentials).
"""

from __future__ import annotations

import dataclasses
import os
import tomllib
import types
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TRANSPORTS = ("ble", "wifi", "serial", "tcp", "simulator")
CLOUD_MODES = ("off", "readonly", "mirror")


class ConfigError(ValueError):
    pass


def default_data_dir() -> Path:
    if env := os.environ.get("PACKWATCH_DATA"):
        return Path(env)
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "packwatch"


@dataclass
class General:
    data_dir: str = ""
    log_level: str = "info"


@dataclass
class Storage:
    path: str = "packwatch.db"  # relative to data_dir
    sample_interval: float = 0.0  # keep at most one sample per N s (0 = every reading), changes always kept
    retention_days: int = 0  # 0 = keep samples forever (hourly rollups are always kept)
    raw_retention_days: int = 3  # raw frames; 0 = do not store raw frames
    event_retention_days: int = 0


@dataclass
class Web:
    enabled: bool = True
    listen: str = "127.0.0.1:8080"
    token: str = ""
    auth: str = "changes"  # changes | all | none
    cors: bool = False


@dataclass
class Broker:
    host: str = "127.0.0.1"
    port: int = 1883
    username: str = ""
    password: str = ""
    tls: bool = False
    topic_root: str = "/bms_wifi/"


@dataclass
class Wifi:
    enabled: bool = False
    mode: str = "server"  # server | broker
    listen: str = "0.0.0.0:1883"
    auto_add: bool = True
    cloud: str = "off"
    cloud_host: str = "mqtt.jiabaida.com"
    cloud_port: int = 1883
    cloud_resolver: str = ""
    settle_seconds: float = 10.0
    broker: Broker = field(default_factory=Broker)


@dataclass
class Device:
    id: str = ""
    name: str = ""
    transport: str = ""
    address: str = ""
    protocol: str = "auto"
    enabled: bool = True
    interval: float = 0.0  # status reads; 0 = transport default
    counters_interval: float = 60.0
    totals_interval: float = 600.0
    settings_interval: float = 21600.0
    info_interval: float = 86400.0
    timeout: float = 0.0
    min_rssi: int = 0  # Bluetooth: do not connect below this signal (0 = no limit)
    baudrate: int = 9600
    up_address: int = 1
    cloud: str = ""  # Wi-Fi only; empty = wifi.cloud
    reconnect_max: float = 300.0
    keep_connected: bool = True  # Bluetooth: False = connect for each read, so the phone app can use it between

    def status_interval(self) -> float:
        if self.interval:
            return self.interval
        return {"wifi": 30.0, "ble": 10.0}.get(self.transport, 5.0)


@dataclass
class Mqtt:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 1883
    username: str = ""
    password: str = ""
    tls: bool = False
    client_id: str = "packwatch"
    base_topic: str = "packwatch"
    discovery: bool = True
    discovery_prefix: str = "homeassistant"
    retain: bool = True
    min_interval: float = 0.0
    cells: bool = True


@dataclass
class Influx:
    enabled: bool = False
    url: str = "http://127.0.0.1:8086"
    version: int = 2
    org: str = ""
    bucket: str = "packwatch"
    token: str = ""
    database: str = "packwatch"
    username: str = ""
    password: str = ""
    measurement: str = "battery"
    batch_seconds: float = 10.0
    cells: bool = True


@dataclass
class Prometheus:
    enabled: bool = True


@dataclass
class Alert:
    name: str = ""
    when: str = ""
    for_: str = "0s"
    severity: str = "warning"
    notify: list[str] = field(default_factory=list)
    repeat: str = "0"
    devices: list[str] = field(default_factory=list)
    enabled: bool = True


@dataclass
class Notifier:
    type: str = ""  # ntfy | webhook | mqtt | log
    url: str = ""
    token: str = ""
    topic: str = ""
    priority: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    min_severity: str = "warning"


@dataclass
class Alerts:
    builtin: bool = True
    notify: list[str] = field(default_factory=list)  # notifiers for built-in alerts


@dataclass
class Config:
    general: General = field(default_factory=General)
    storage: Storage = field(default_factory=Storage)
    web: Web = field(default_factory=Web)
    wifi: Wifi = field(default_factory=Wifi)
    devices: list[Device] = field(default_factory=list)
    mqtt: Mqtt = field(default_factory=Mqtt)
    influxdb: Influx = field(default_factory=Influx)
    prometheus: Prometheus = field(default_factory=Prometheus)
    alerts: list[Alert] = field(default_factory=list)
    alerting: Alerts = field(default_factory=Alerts)
    notifiers: dict[str, Notifier] = field(default_factory=dict)
    source: str = ""

    @property
    def data_dir(self) -> Path:
        return Path(os.path.expanduser(self.general.data_dir)) if self.general.data_dir else default_data_dir()

    @property
    def db_path(self) -> Path:
        p = Path(os.path.expanduser(self.storage.path))
        return p if p.is_absolute() or self.storage.path == ":memory:" else self.data_dir / p

    def device(self, device_id: str) -> Device | None:
        return next((d for d in self.devices if d.id == device_id), None)


def resolve_secret(value: Any) -> Any:
    if isinstance(value, str):
        if value.startswith("env:"):
            return os.environ.get(value[4:], "")
        if value.startswith("file:"):
            try:
                return Path(value[5:]).read_text(encoding="utf-8").strip()
            except OSError as e:
                raise ConfigError(f"cannot read secret file {value[5:]}: {e}") from e
    return value


def _build(cls: type, data: Any, path: str) -> Any:
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a table")
    hints = typing.get_type_hints(cls)
    names = {f.name.rstrip("_"): f.name for f in dataclasses.fields(cls) if f.name != "source"}
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key not in names:
            raise ConfigError(f"{path}.{key}: unknown setting")
        attr = names[key]
        kwargs[attr] = _convert(hints[attr], value, f"{path}.{key}")
    return cls(**kwargs)


def _convert(tp: Any, value: Any, path: str) -> Any:
    value = resolve_secret(value)
    origin = typing.get_origin(tp)
    if dataclasses.is_dataclass(tp):
        return _build(tp, value, path)  # type: ignore[arg-type]
    if origin is list:
        (item,) = typing.get_args(tp)
        if not isinstance(value, list):
            raise ConfigError(f"{path}: expected a list")
        return [_convert(item, v, f"{path}[{i}]") for i, v in enumerate(value)]
    if origin is dict:
        _, item = typing.get_args(tp)
        if not isinstance(value, dict):
            raise ConfigError(f"{path}: expected a table")
        return {k: _convert(item, v, f"{path}.{k}") for k, v in value.items()}
    if origin in (types.UnionType, typing.Union):
        return value
    if tp is float and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if tp in (int, float, str, bool) and not (isinstance(value, tp) and not (tp is int and isinstance(value, bool))):
        raise ConfigError(f"{path}: expected {tp.__name__}, got {type(value).__name__}")
    return value


def validate(cfg: Config) -> Config:
    seen = set()
    for i, d in enumerate(cfg.devices):
        where = f"devices[{i}]"
        if not d.id:
            raise ConfigError(f"{where}.id: required (a short stable name, e.g. 'house')")
        if not d.id.replace("-", "").replace("_", "").isalnum():
            raise ConfigError(f"{where}.id: letters, digits, - and _ only")
        if d.id in seen:
            raise ConfigError(f"{where}.id: duplicate {d.id!r}")
        seen.add(d.id)
        if d.transport not in TRANSPORTS:
            raise ConfigError(f"{where}.transport: one of {', '.join(TRANSPORTS)}")
        if d.transport != "simulator" and not d.address:
            raise ConfigError(f"{where}.address: required for transport {d.transport}")
        if d.protocol not in ("auto", "up", "classic"):
            raise ConfigError(f"{where}.protocol: auto, up or classic")
        if d.cloud and d.cloud not in CLOUD_MODES:
            raise ConfigError(f"{where}.cloud: one of {', '.join(CLOUD_MODES)}")
        if d.transport == "tcp" and ":" not in d.address:
            raise ConfigError(f"{where}.address: host:port for tcp")
        d.name = d.name or d.id
    if cfg.wifi.cloud not in CLOUD_MODES:
        raise ConfigError(f"wifi.cloud: one of {', '.join(CLOUD_MODES)}")
    if cfg.wifi.mode not in ("server", "broker"):
        raise ConfigError("wifi.mode: server or broker")
    if cfg.web.auth not in ("changes", "all", "none"):
        raise ConfigError("web.auth: changes, all or none")
    for i, a in enumerate(cfg.alerts):
        if not a.name or not a.when:
            raise ConfigError(f"alerts[{i}]: name and when are required")
        for target in a.notify:
            if target not in cfg.notifiers:
                raise ConfigError(f"alerts[{i}].notify: no notifier named {target!r}")
    for name, n in cfg.notifiers.items():
        if n.type not in ("ntfy", "webhook", "mqtt", "log"):
            raise ConfigError(f"notifiers.{name}.type: ntfy, webhook, mqtt or log")
        if n.type in ("ntfy", "webhook") and not n.url:
            raise ConfigError(f"notifiers.{name}.url: required")
    if env := os.environ.get("PACKWATCH_WEB_TOKEN"):
        cfg.web.token = env
    return cfg


def from_dict(data: dict[str, Any], source: str = "") -> Config:
    cfg = _build(Config, data, "config")
    cfg.source = source
    return validate(cfg)


def load(path: str | Path | None) -> Config:
    if path is None:
        return validate(Config())
    p = Path(path).expanduser()
    try:
        with p.open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError as e:
        raise ConfigError(f"config file not found: {p}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p}: {e}") from e
    return from_dict(data, str(p))


def find_default() -> Path | None:
    for p in (Path("packwatch.toml"), Path.home() / ".config" / "packwatch" / "packwatch.toml",
              Path("/etc/packwatch/packwatch.toml")):
        if p.exists():
            return p
    return None
