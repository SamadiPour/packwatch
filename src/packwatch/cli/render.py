"""Terminal rendering of readings (colour when the output is a terminal)."""

from __future__ import annotations

import os
import sys
import time
from typing import Any

from ..model import DeviceInfo, ProtectionCounters, Snapshot

COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def bold(t: str) -> str:
    return c(t, "1")


def dim(t: str) -> str:
    return c(t, "2")


def red(t: str) -> str:
    return c(t, "31")


def green(t: str) -> str:
    return c(t, "32")


def yellow(t: str) -> str:
    return c(t, "33")


def blue(t: str) -> str:
    return c(t, "34")


def fmt(v: Any, unit: str = "", digits: int = 2) -> str:
    if v is None:
        return dim("-")
    if isinstance(v, float):
        v = f"{v:.{digits}f}".rstrip("0").rstrip(".") if digits else f"{v:.0f}"
    return f"{v}{' ' + unit if unit else ''}"


BLOCKS = " ▁▂▃▄▅▆▇█"


def cell_bars(s: Snapshot, width: int = 24) -> list[str]:
    if not s.cells:
        return [dim("  (no cell voltages in this reading)")]
    lo, hi = min(s.cells), max(s.cells)
    floor = lo - max(5, (hi - lo) // 2)
    span = max(hi - floor, 1)
    out = []
    for i, mv in enumerate(s.cells, 1):
        n = int(round((mv - floor) / span * width))
        bar = "█" * n
        if mv == lo and hi != lo:
            bar = blue(bar)
        elif mv == hi and hi != lo:
            bar = red(bar)
        tag = yellow(" balancing") if i in s.balancing else ""
        out.append(f"  {i:>2} {mv:>5} mV {bar}{tag}")
    return out


def snapshot_lines(s: Snapshot, info: DeviceInfo | None = None) -> list[str]:
    cur = s.current or 0
    state = green("charging") if cur > 0.05 else yellow("discharging") if cur < -0.05 else dim("idle")
    lines = [
        bold(f"{s.device_id or 'battery'}") + dim(f"  {time.strftime('%H:%M:%S', time.localtime(s.ts))}  {s.source}")
        + (dim(f"  {info.model}") if info and info.model else ""),
        f"  {fmt(s.voltage, 'V')}  {fmt(s.current, 'A')}  {fmt(s.power, 'W', 0)}  {state}",
        f"  SOC {fmt(s.soc, '%', 1)}  SOH {fmt(s.soh, '%', 0)}  {fmt(s.remaining_ah, 'Ah')} of {fmt(s.full_ah, 'Ah')}"
        f"  cycles {fmt(s.cycles)}",
    ]
    if s.time_to_empty_h:
        lines.append(f"  empty in {s.time_to_empty_h:.1f} h at this rate")
    if s.time_to_full_h:
        lines.append(f"  full in {s.time_to_full_h:.1f} h at this rate")
    spread = s.cell_spread
    sp = fmt(spread, "mV")
    if spread is not None:
        sp = green(sp) if spread < 30 else yellow(sp) if spread < 100 else red(sp)
    lines.append(f"  cells {fmt(s.cell_min, 'mV')} (#{fmt(s.cell_min_index)}) .. {fmt(s.cell_max, 'mV')} "
                 f"(#{fmt(s.cell_max_index)})  spread {sp}")
    temps = ", ".join(f"{t:g}" for t in s.temps) if s.temps else "-"
    lines.append(f"  temps {temps} °C  MOSFET {fmt(s.temp_mos, '°C', 1)}  board {fmt(s.temp_ambient, '°C', 1)}")
    sw = lambda v: dim("-") if v is None else (green("on") if v else red("OFF"))  # noqa: E731
    lines.append(f"  switches: charge {sw(s.charge_fet)}  discharge {sw(s.discharge_fet)}")
    if s.charge_current_limit is not None:
        lines.append(f"  limits: charge {fmt(s.charge_voltage_limit, 'V')} {fmt(s.charge_current_limit, 'A')}, "
                     f"discharge {fmt(s.discharge_voltage_limit, 'V')} {fmt(s.discharge_current_limit, 'A')}")
    if s.faults:
        lines.append(red("  PROTECTION: " + ", ".join(s.faults)))
    if s.alarms:
        lines.append(yellow("  alarms: " + ", ".join(s.alarms)))
    if s.total_charge_ah is not None:
        lines.append(f"  lifetime: {fmt(s.total_charge_ah, 'Ah', 1)} in, {fmt(s.total_discharge_ah, 'Ah', 1)} out")
    lines += cell_bars(s)
    return lines


def info_lines(info: DeviceInfo) -> list[str]:
    out = [bold("BMS")]
    for k, v in info.to_dict().items():
        if v not in (None, [], {}):
            out.append(f"  {k:16} {v}")
    return out


def counters_lines(cnt: ProtectionCounters) -> list[str]:
    return [bold("protection trip counters")] + [
        f"  {k:28} {red(str(v)) if v else dim('0')}" for k, v in cnt.counts.items()]


def dict_lines(title: str, d: dict[str, Any], indent: int = 2) -> list[str]:
    out = [bold(title)] if title else []
    for k, v in d.items():
        if isinstance(v, dict):
            out += [" " * indent + f"{k}:"] + dict_lines("", v, indent + 2)
        elif isinstance(v, str) and len(v) > 80:
            out.append(" " * indent + f"{k:24} {v[:80]}{dim('...')}")
        else:
            out.append(" " * indent + f"{k:24} {v}")
    return out
