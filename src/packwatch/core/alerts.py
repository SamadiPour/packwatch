"""Alert rules and notifications.

A rule fires when its expression has been true for `for` (e.g. "2m"), sends to its notifiers,
repeats every `repeat` while still true (0 = never), and sends a "resolved" note when it clears.
Built-in rules cover BMS protection, switches off, alarms, imbalance, low charge and heat; device
offline and protection-counter changes come from events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import Alert, Config, Notifier
from ..model import Event, Severity, Snapshot
from .expr import Expression

log = logging.getLogger(__name__)

SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}

# The BMS's summary push leaves these empty rather than unset.
SUMMARY_LISTS = frozenset({"cells", "temps", "balancing", "alarms", "serious_alarms"})


def parse_duration(text: str | float | int) -> float:
    if isinstance(text, int | float):
        return float(text)
    text = text.strip()
    if not text or text == "0":
        return 0.0
    total = 0.0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([smhd]?)", text):
        total += float(num) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return total


BUILTIN = [
    Alert(name="BMS protection active", when="serious_faults or protection_bits", for_="0s", severity="critical"),
    Alert(name="Discharge switch off", when="discharge_fet == false", for_="10s", severity="critical"),
    Alert(name="Charge switch off", when="charge_fet == false and soc < 95", for_="60s", severity="warning"),
    Alert(name="BMS alarm", when="serious_alarms", for_="30s", severity="warning"),
    Alert(name="Cell imbalance", when="cell_spread > 100", for_="5m", severity="warning", repeat="6h"),
    Alert(name="Low charge", when="soc < 15", for_="2m", severity="warning", repeat="1h"),
    Alert(name="High temperature", when="temp_max > 50 or temp_mos > 75", for_="1m", severity="warning",
          repeat="1h"),
]


def known(s: Snapshot) -> Callable[[str], Any]:
    """A rule's values. A summary (the BMS's own push) has no single cells, sensors, balancing, alarms or
    alarm and protection bits: there they read as missing, like any value a board does not report."""
    if s.source != "summary":
        return s.metric
    return lambda name: None if name in SUMMARY_LISTS else s.metric(name)


def details(rule: Rule, s: Snapshot) -> str:
    """What made a rule fire, in words: the active names for list values, else the values it looked at."""
    parts = []
    for name in sorted(rule.expr.names):
        v = s.metric(name.replace("[", "").replace("]", ""))
        if isinstance(v, list):
            if v:
                parts.append(", ".join(map(str, v)))
        elif v is not None:
            parts.append(f"{name} {v:g}" if isinstance(v, float) else f"{name} {v}")
    return "; ".join(parts) or rule.cfg.when


@dataclass
class RuleState:
    since: float | None = None
    active: bool = False
    last_sent: float = 0.0


@dataclass
class Rule:
    cfg: Alert
    expr: Expression
    for_s: float
    repeat_s: float
    state: dict[str, RuleState] = field(default_factory=dict)


class AlertEngine:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        alerts = ([*BUILTIN] if cfg.alerting.builtin else []) + [a for a in cfg.alerts if a.enabled]
        self.rules: list[Rule] = []
        for a in alerts:
            if a in BUILTIN and not a.notify:
                a = Alert(**{**a.__dict__, "notify": list(cfg.alerting.notify)})
            self.rules.append(Rule(a, Expression(a.when), parse_duration(a.for_), parse_duration(a.repeat)))
        self.notifiers = {name: build_notifier(name, n) for name, n in cfg.notifiers.items()}

    def describe(self) -> list[dict[str, Any]]:
        return [{"name": r.cfg.name, "when": r.cfg.when, "for": r.cfg.for_, "severity": r.cfg.severity,
                 "notify": r.cfg.notify, "active": [d for d, s in r.state.items() if s.active]} for r in self.rules]

    def evaluate(self, s: Snapshot) -> list[tuple[Event, list[str]]]:
        """Events to store and the notifiers each should go to."""
        out = []
        now = s.ts
        get = known(s)
        for r in self.rules:
            if r.cfg.devices and s.device_id not in r.cfg.devices:
                continue
            st = r.state.setdefault(s.device_id, RuleState())
            try:
                true = r.expr.evaluate(get)
            except Exception:
                log.exception("alert %s failed", r.cfg.name)
                continue
            if true:
                if st.since is None:
                    st.since = now
                due = now - st.since >= r.for_s
                if due and not st.active:
                    st.active, st.last_sent = True, now
                    out.append((Event(s.device_id, "alert", f"{r.cfg.name}: {details(r, s)}",
                                      Severity(r.cfg.severity), now, {"rule": r.cfg.name, "state": "firing"}),
                                r.cfg.notify))
                elif st.active and r.repeat_s and now - st.last_sent >= r.repeat_s:
                    st.last_sent = now
                    out.append((Event(s.device_id, "alert", f"{r.cfg.name} (still): {details(r, s)}",
                                      Severity(r.cfg.severity), now,
                                      {"rule": r.cfg.name, "state": "repeat"}), r.cfg.notify))
            else:
                if s.source == "summary" and any(get(n.replace("[", "").replace("]", "")) is None
                                                 for n in r.expr.names):
                    continue  # it reads a value the summary does not carry: unknown, not cleared
                st.since = None
                if st.active:
                    st.active = False
                    out.append((Event(s.device_id, "alert", f"{r.cfg.name}: resolved", Severity.INFO, now,
                                      {"rule": r.cfg.name, "state": "resolved"}), r.cfg.notify))
        return out

    async def notify(self, event: Event, names: list[str] | None = None) -> None:
        targets = names if names is not None else list(self.cfg.alerting.notify)
        for name in targets:
            n = self.notifiers.get(name)
            if n is None:
                continue
            if event.data.get("state") != "resolved" and SEVERITY_RANK[str(event.severity)] < \
                    SEVERITY_RANK.get(n.cfg.min_severity, 1):
                continue
            try:
                await n.send(event)
            except Exception as e:
                log.warning("notifier %s failed: %s", name, e)


class NotifierBase:
    def __init__(self, name: str, cfg: Notifier) -> None:
        self.name, self.cfg = name, cfg
        self.mqtt_publish: Any = None  # set by the app for type "mqtt"

    async def send(self, e: Event) -> None:
        raise NotImplementedError


def _post(url: str, data: bytes, headers: dict[str, str], timeout: float = 10) -> int:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")  # noqa: S310
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310  (user-configured URL)
        return r.status


class NtfyNotifier(NotifierBase):
    async def send(self, e: Event) -> None:
        headers = {"Title": f"packwatch {e.device_id}: {e.kind}",
                   "Priority": self.cfg.priority or {"critical": "urgent", "warning": "high"}.get(str(e.severity),
                                                                                                "default"),
                   "Tags": {"critical": "rotating_light", "warning": "warning"}.get(str(e.severity), "battery")}
        if self.cfg.token:
            headers["Authorization"] = f"Bearer {self.cfg.token}"
        headers.update(self.cfg.headers)
        await asyncio.to_thread(_post, self.cfg.url, e.message.encode(), headers)


class WebhookNotifier(NotifierBase):
    async def send(self, e: Event) -> None:
        headers = {"Content-Type": "application/json", **self.cfg.headers}
        if self.cfg.token:
            headers.setdefault("Authorization", f"Bearer {self.cfg.token}")
        await asyncio.to_thread(_post, self.cfg.url, json.dumps(e.to_dict()).encode(), headers)


class MqttNotifier(NotifierBase):
    async def send(self, e: Event) -> None:
        if self.mqtt_publish:
            await self.mqtt_publish(self.cfg.topic or f"packwatch/{e.device_id}/alert", json.dumps(e.to_dict()))


class LogNotifier(NotifierBase):
    async def send(self, e: Event) -> None:
        log.warning("ALERT %s %s: %s", e.severity, e.device_id, e.message)


def build_notifier(name: str, cfg: Notifier) -> NotifierBase:
    cls = {"ntfy": NtfyNotifier, "webhook": WebhookNotifier, "mqtt": MqttNotifier, "log": LogNotifier}[cfg.type]
    return cls(name, cfg)


def now() -> float:
    return time.time()
