"""Change detection: turns consecutive readings into events (protection on/off, alarms, switches,
limits, cycles, health, trip counters, settings)."""

from __future__ import annotations

from typing import Any

from ..model import BENIGN_FLAGS, Event, ProtectionCounters, Severity, Snapshot

SERIOUS_COUNTERS = {"short circuit", "cell under-voltage", "cell over-voltage", "discharge over-current",
                    "charge over-current", "pack under-voltage", "pack over-voltage"}


def _ctx(s: Snapshot) -> str:
    parts = []
    if s.voltage is not None:
        parts.append(f"{s.voltage:.2f} V")
    if s.current is not None:
        parts.append(f"{s.current:+.2f} A")
    if s.soc is not None:
        parts.append(f"{s.soc:g} %")
    if s.cell_min is not None and s.cell_max is not None:
        parts.append(f"cells {s.cell_min}-{s.cell_max} mV (low #{s.cell_min_index}, high #{s.cell_max_index})")
    return ", ".join(parts)


def _family(source: str) -> str:
    return "summary" if source == "summary" else "full"


class EventDetector:
    def __init__(self) -> None:
        self.last: dict[tuple[str, str], Snapshot] = {}
        self.counters: dict[str, ProtectionCounters] = {}

    def snapshot(self, s: Snapshot) -> list[Event]:
        key = (s.device_id, _family(s.source))
        old = self.last.get(key)
        self.last[key] = s
        if old is None:
            return []
        out: list[Event] = []
        ctx = _ctx(s)

        fields = (("voltage", s.voltage), ("current", s.current), ("soc", s.soc), ("cell_min", s.cell_min),
                  ("cell_max", s.cell_max), ("cell_min_index", s.cell_min_index), ("cell_max_index", s.cell_max_index))
        at = {k: v for k, v in fields if v is not None}

        def ev(kind: str, msg: str, sev: Severity = Severity.INFO, **data: Any) -> None:
            # "at": the pack's state at that moment, for displays; the message carries the same in words.
            out.append(Event(s.device_id, kind, f"{msg} ({ctx})" if ctx else msg, sev, s.ts, {**data, "at": at}))

        for attr, kind, sev in (("faults", "protection", Severity.CRITICAL), ("alarms", "alarm", Severity.WARNING)):
            before, now = set(getattr(old, attr)), set(getattr(s, attr))
            for name in sorted(now - before):
                ev(kind, f"{kind} on: {name}", Severity.INFO if name in BENIGN_FLAGS else sev, name=name, state="on")
            for name in sorted(before - now):
                ev(kind, f"{kind} cleared: {name}", Severity.INFO, name=name, state="off")
        for attr, label in (("charge_fet", "charge switch"), ("discharge_fet", "discharge switch")):
            a, b = getattr(old, attr), getattr(s, attr)
            if a is not None and b is not None and a != b:
                ev("switch", f"{label} {'on' if b else 'OFF'}", Severity.INFO if b else Severity.WARNING,
                   switch=attr, state=b)
        for attr, label in (("charge_current_limit", "charge current limit"),
                            ("discharge_current_limit", "discharge current limit"),
                            ("charge_voltage_limit", "charge voltage limit"),
                            ("discharge_voltage_limit", "discharge voltage limit")):
            a, b = getattr(old, attr), getattr(s, attr)
            if a is not None and b is not None and a != b:
                sev = Severity.WARNING if attr == "discharge_current_limit" and b == 0 else Severity.INFO
                ev("limit", f"{label} {a:g} -> {b:g}", sev, limit=attr, old=a, new=b)
        if old.cycles is not None and s.cycles is not None and s.cycles != old.cycles:
            ev("cycles", f"cycle count {old.cycles} -> {s.cycles}", old=old.cycles, new=s.cycles)
        if old.soh is not None and s.soh is not None and s.soh != old.soh:
            ev("health", f"state of health {old.soh:g} -> {s.soh:g} %", old=old.soh, new=s.soh)
        if old.packs is not None and s.packs is not None and s.packs != old.packs:
            ev("packs", f"packs {old.packs} -> {s.packs}", Severity.WARNING, old=old.packs, new=s.packs)
        for k in ("can_protocol", "rs485_protocol"):
            a, b = old.extra.get(k), s.extra.get(k)
            if a and b and a != b:
                ev("config", f"{k.replace('_', ' ')} {a} -> {b}", old=a, new=b)
        return out

    def counters_changed(self, device_id: str, c: ProtectionCounters, ts: float) -> tuple[bool, list[Event]]:
        """(changed, events). The first reading is stored but raises no event."""
        old = self.counters.get(device_id)
        self.counters[device_id] = c
        if old is None:
            return True, []
        diff = c.diff(old)
        if not diff:
            return False, []
        events = []
        for name, (a, b) in diff.items():
            sev = Severity.CRITICAL if name in SERIOUS_COUNTERS and (b or 0) > (a or 0) else Severity.WARNING
            events.append(Event(device_id, "counter", f"protection counter {name}: {a} -> {b}", sev, ts,
                                {"name": name, "old": a, "new": b}))
        return True, events


# Measured by the BMS, though read in one block with its settings; they have their own events (cycles, health).
MEASURED = {"capacity.cycles", "capacity.soh"}


def merge_settings(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """The settings known after a read. A section the BMS did not answer is missing from `new`: it keeps
    its last known value."""
    out = {**(old or {}), **new}
    if "pack" in out:
        out.pop("pack_raw", None)  # an undecodable reply does not replace a decoded one
    return out


def settings_diff(old: dict[str, Any] | None, new: dict[str, Any], prefix: str = "") -> list[str]:
    """Readable list of changed settings between two nested dicts. A key that one side lacks was not read
    then, which is not a change."""
    if old is None:
        return []
    out = []
    for k in sorted(set(old) & set(new)):
        a, b = old[k], new[k]
        if isinstance(a, dict) and isinstance(b, dict):
            out += settings_diff(a, b, f"{prefix}{k}.")
        elif a != b and f"{prefix}{k}" not in MEASURED:
            out.append(f"{prefix}{k}: {a} -> {b}")
    return out
