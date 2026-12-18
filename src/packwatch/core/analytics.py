"""Pack health analytics from stored samples.

- Per cell: min / max / mean voltage, mean offset from the pack average, how often it was the
  lowest or highest cell, and how often it was balancing. A cell that is often lowest under load and
  highest at full charge has less capacity than the others.
- Resistance estimates: at a load step (|delta I| >= 5 A between consecutive samples less than 60 s
  apart) R = -delta V / delta I for the pack and for each cell; the median over all steps is
  reported. An estimate only: it includes cables, busbars and the BMS shunt and depends on SOC and
  temperature. Compare it with itself over months, not with datasheets.
"""

from __future__ import annotations

import statistics
from typing import Any

from ..model import Snapshot

MIN_STEP_A = 5.0
MAX_STEP_S = 60.0


def analyse(samples: list[Snapshot]) -> dict[str, Any]:
    full = [s for s in samples if s.cells]
    out: dict[str, Any] = {"samples": len(samples), "with_cells": len(full)}
    if samples:
        out["from"], out["to"] = samples[0].ts, samples[-1].ts
    if not full:
        return out
    n = max(len(s.cells) for s in full)
    lows, highs, bal = [0] * n, [0] * n, [0] * n
    per: list[list[int]] = [[] for _ in range(n)]
    offsets: list[list[float]] = [[] for _ in range(n)]
    for s in full:
        avg = sum(s.cells) / len(s.cells)
        lo, hi = min(s.cells), max(s.cells)
        if hi - lo >= 3:  # ignore ties inside the noise
            lows[s.cells.index(lo)] += 1
            highs[s.cells.index(hi)] += 1
        for i, mv in enumerate(s.cells):
            per[i].append(mv)
            offsets[i].append(mv - avg)
        for c in s.balancing:
            if 1 <= c <= n:
                bal[c - 1] += 1
    cells = []
    for i in range(n):
        if not per[i]:
            continue
        cells.append({
            "cell": i + 1, "min": min(per[i]), "max": max(per[i]), "mean": round(statistics.fmean(per[i]), 1),
            "offset_mean": round(statistics.fmean(offsets[i]), 2),
            "lowest_pct": round(100 * lows[i] / len(full), 1), "highest_pct": round(100 * highs[i] / len(full), 1),
            "balancing_pct": round(100 * bal[i] / len(full), 1),
        })
    out["cells"] = cells
    spreads = [s.cell_spread for s in full if s.cell_spread is not None]
    if spreads:
        out["spread"] = {"min": min(spreads), "max": max(spreads), "mean": round(statistics.fmean(spreads), 1),
                         "p95": sorted(spreads)[int(0.95 * (len(spreads) - 1))]}
    pack_r: list[float] = []
    cell_r: list[list[float]] = [[] for _ in range(n)]
    for a, b in zip(full, full[1:], strict=False):
        if a.current is None or b.current is None or a.voltage is None or b.voltage is None:
            continue
        if not 0 < b.ts - a.ts <= MAX_STEP_S:
            continue
        di = b.current - a.current
        if abs(di) < MIN_STEP_A:
            continue
        pack_r.append((b.voltage - a.voltage) / di * 1000)  # mOhm: V = OCV + I*R
        for i in range(min(len(a.cells), len(b.cells))):
            cell_r[i].append((b.cells[i] - a.cells[i]) / di)  # mV/A = mOhm
    if pack_r:
        out["resistance"] = {
            "steps": len(pack_r),
            "pack_mohm": round(statistics.median(pack_r), 2),
            "cells_mohm": [round(statistics.median(r), 3) if r else None for r in cell_r],
        }
    currents = [(s.ts, s.current) for s in samples if s.current is not None]
    ah_in = ah_out = 0.0
    for (t0, i0), (t1, i1) in zip(currents, currents[1:], strict=False):
        dt = t1 - t0
        if 0 < dt <= 600:
            amp_h = (i0 + i1) / 2 * dt / 3600
            if amp_h > 0:
                ah_in += amp_h
            else:
                ah_out -= amp_h
    out["throughput_ah"] = {"in": round(ah_in, 2), "out": round(ah_out, 2)}
    cap = next((s.full_ah for s in reversed(samples) if s.full_ah), None)
    if cap:
        out["equivalent_cycles"] = round((ah_in + ah_out) / 2 / cap, 3)
    return out
