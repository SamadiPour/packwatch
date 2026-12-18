"""Prometheus text exposition of the latest readings (served at /metrics)."""

from __future__ import annotations

from typing import Any

from ..model import Snapshot

GAUGES = [
    ("voltage", "packwatch_voltage_volts", "Pack voltage"),
    ("current", "packwatch_current_amperes", "Pack current, positive while charging"),
    ("power", "packwatch_power_watts", "Pack power, positive while charging"),
    ("soc", "packwatch_soc_percent", "State of charge"),
    ("soh", "packwatch_soh_percent", "State of health"),
    ("remaining_ah", "packwatch_remaining_ah", "Remaining capacity"),
    ("full_ah", "packwatch_full_ah", "Full-charge capacity"),
    ("cycles", "packwatch_cycles_total", "Cycle count reported by the BMS"),
    ("cell_min", "packwatch_cell_min_millivolts", "Lowest cell voltage"),
    ("cell_max", "packwatch_cell_max_millivolts", "Highest cell voltage"),
    ("cell_spread", "packwatch_cell_spread_millivolts", "Highest minus lowest cell"),
    ("temp_max", "packwatch_temperature_max_celsius", "Highest cell temperature"),
    ("temp_min", "packwatch_temperature_min_celsius", "Lowest cell temperature"),
    ("temp_mos", "packwatch_mosfet_temperature_celsius", "MOSFET temperature"),
    ("temp_ambient", "packwatch_ambient_temperature_celsius", "Board temperature"),
    ("charge_current_limit", "packwatch_charge_current_limit_amperes", "Charge current the BMS allows"),
    ("discharge_current_limit", "packwatch_discharge_current_limit_amperes", "Discharge current the BMS allows"),
    ("total_charge_ah", "packwatch_lifetime_charge_ah", "Lifetime charge reported by the BMS"),
    ("total_discharge_ah", "packwatch_lifetime_discharge_ah", "Lifetime discharge reported by the BMS"),
]


def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(latest: dict[str, Snapshot | None], states: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = []

    def family(name: str, help_: str, kind: str = "gauge") -> None:
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} {kind}")

    family("packwatch_up", "1 while the BMS answers")
    for dev, st in states.items():
        lines.append(f'packwatch_up{{device="{_esc(dev)}"}} {1 if st.get("state") == "online" else 0}')
    for attr, name, help_ in GAUGES:
        rows = [(d, s.metric(attr)) for d, s in latest.items() if s is not None and s.metric(attr) is not None]
        if not rows:
            continue
        family(name, help_)
        for d, v in rows:
            lines.append(f'{name}{{device="{_esc(d)}"}} {float(v):g}')
    family("packwatch_cell_millivolts", "Cell voltage")
    for d, s in latest.items():
        for i, mv in enumerate(s.cells if s else [], 1):
            lines.append(f'packwatch_cell_millivolts{{device="{_esc(d)}",cell="{i}"}} {mv}')
    family("packwatch_temperature_celsius", "Cell temperature sensor")
    for d, s in latest.items():
        for i, t in enumerate(s.temps if s else [], 1):
            lines.append(f'packwatch_temperature_celsius{{device="{_esc(d)}",sensor="{i}"}} {t:g}')
    family("packwatch_balancing", "1 while the cell is balancing")
    for d, s in latest.items():
        if s and s.cells:
            for i in range(1, len(s.cells) + 1):
                lines.append(f'packwatch_balancing{{device="{_esc(d)}",cell="{i}"}} {1 if i in s.balancing else 0}')
    family("packwatch_switch", "BMS switch state (1 on)")
    for d, s in latest.items():
        if s is None:
            continue
        for sw, v in (("charge", s.charge_fet), ("discharge", s.discharge_fet)):
            if v is not None:
                lines.append(f'packwatch_switch{{device="{_esc(d)}",switch="{sw}"}} {int(v)}')
    family("packwatch_protection_active", "Number of active protections and alarms")
    for d, s in latest.items():
        if s is not None:
            lines.append(f'packwatch_protection_active{{device="{_esc(d)}",level="protection"}} {len(s.faults)}')
            lines.append(f'packwatch_protection_active{{device="{_esc(d)}",level="alarm"}} {len(s.alarms)}')
    family("packwatch_energy_kwh_total", "Energy counted by packwatch", "counter")
    for d, s in latest.items():
        if s is not None:
            for k, direction in (("energy_in_kwh", "in"), ("energy_out_kwh", "out")):
                if k in s.extra:
                    lines.append(f'packwatch_energy_kwh_total{{device="{_esc(d)}",direction="{direction}"}} '
                                 f'{s.extra[k]:g}')
    family("packwatch_last_reading_timestamp_seconds", "Time of the last reading")
    for d, s in latest.items():
        if s is not None:
            lines.append(f'packwatch_last_reading_timestamp_seconds{{device="{_esc(d)}"}} {s.ts:.0f}')
    return "\n".join(lines) + "\n"
