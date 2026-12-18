"""A simulated battery pack: enough physics to make charts look real and to exercise every code path.

Cells follow a LiFePO4 open-circuit curve plus per-cell capacity and resistance spread; current
follows a daily profile (charge by day, load by night, random spikes); temperatures follow I^2R;
the "BMS" balances high cells, raises alarms and opens its switches at the usual limits, and counts
protection trips. `speed` makes simulated time run faster than wall time.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field

# LiFePO4 OCV curve (SOC %, mV)
OCV = [(0, 2500), (5, 3000), (10, 3150), (20, 3220), (30, 3255), (40, 3280), (50, 3295), (60, 3310),
       (70, 3330), (80, 3340), (90, 3365), (95, 3400), (98, 3450), (100, 3550)]


def ocv(soc: float) -> float:
    soc = min(max(soc, 0.0), 100.0)
    for (s0, v0), (s1, v1) in zip(OCV, OCV[1:], strict=False):
        if soc <= s1:
            return v0 + (v1 - v0) * (soc - s0) / (s1 - s0)
    return OCV[-1][1]


@dataclass
class SimBattery:
    cells: int = 16
    capacity_ah: float = 100.0
    soc: float = 62.0
    seed: int = 1
    speed: float = 1.0
    ambient_c: float = 24.0
    sensors: int = 4
    fixed_current: float | None = None  # for tests: hold this current
    t0: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        self.cell_soc = [self.soc + self.rng.uniform(-1.5, 1.5) for _ in range(self.cells)]
        self.cell_r = [0.0009 + self.rng.uniform(0, 0.0004) for _ in range(self.cells)]  # ohm
        self.cell_cap = [self.capacity_ah * (1 + self.rng.uniform(-0.02, 0.01)) for _ in range(self.cells)]
        self.current = 0.0
        self.temps = [self.ambient_c + self.rng.uniform(0, 1) for _ in range(self.sensors)]
        self.mos_c = self.ambient_c + 2
        self.balancing: set[int] = set()
        self.charge_fet = True
        self.discharge_fet = True
        self.cycles = 12
        self.total_in_ah = 1520.4
        self.total_out_ah = 1488.9
        self.counters = [0, 0, 1, 0, 2, 0, 0, 0, 0, 0, 0, 0]
        self.fault = 0
        self.alarm = 0
        self._sim_t = self.t0
        self._wall = time.monotonic()
        self._throughput = 0.0

    # ----- time -----

    def now(self) -> float:
        return self._sim_t

    def step(self, dt: float | None = None) -> None:
        """Advance by dt simulated seconds (default: wall time since the last step x speed)."""
        if dt is None:
            w = time.monotonic()
            dt = (w - self._wall) * self.speed
            self._wall = w
        while dt > 0:
            h = min(dt, 5.0)
            self._advance(h)
            dt -= h

    def _profile(self) -> float:
        if self.fixed_current is not None:
            return self.fixed_current
        hour = (time.localtime(self._sim_t).tm_hour + time.localtime(self._sim_t).tm_min / 60)
        sun = max(0.0, math.sin((hour - 6) / 12 * math.pi))  # 6:00-18:00
        night = hour >= 18 or hour < 7
        load = 3 + 3 * (1 if night else 0.3) + (15 if self.rng.random() < 0.01 else 0)
        return round(45 * sun - load + self.rng.gauss(0, 0.4), 2)

    def _advance(self, dt: float) -> None:
        self._sim_t += dt
        i = self._profile()
        avg = sum(self.cell_soc) / self.cells
        if i > 0 and (not self.charge_fet or avg >= 99.5):
            i = 0.0
        if i < 0 and not self.discharge_fet:
            i = 0.0
        self.current = i
        for k in range(self.cells):
            bleed = -0.06 if k in self.balancing else 0.0
            self.cell_soc[k] += (i + bleed) * dt / 3600 / self.cell_cap[k] * 100
            self.cell_soc[k] = min(max(self.cell_soc[k], 0.0), 100.0)
        if i > 0:
            self.total_in_ah += i * dt / 3600
        else:
            self.total_out_ah += -i * dt / 3600
        self._throughput += abs(i) * dt / 3600
        if self._throughput >= 2 * self.capacity_ah:
            self._throughput -= 2 * self.capacity_ah
            self.cycles += 1
        heat = (i * i) * 0.0009
        for k in range(self.sensors):
            target = self.ambient_c + heat * (0.8 + 0.1 * k)
            self.temps[k] += (target - self.temps[k]) * min(1.0, dt / 600)
        self.mos_c += (self.ambient_c + heat * 2.5 + 1.5 - self.mos_c) * min(1.0, dt / 300)
        self.soc = sum(self.cell_soc) / self.cells
        self._bms_logic()

    def _bms_logic(self) -> None:
        mv = self.cell_mv()
        hi, lo = max(mv), min(mv)
        self.balancing = {k for k, v in enumerate(mv) if v > 3380 and v - lo > 15} if self.current >= 0 else set()
        self.alarm = 0
        if hi - lo > 100:
            self.alarm |= 1 << 13  # cell voltage difference
        if self.soc < 15:
            self.alarm |= 1 << 15  # SOC low
        if max(self.temps) > 45:
            self.alarm |= 1 << 6
        was = self.fault
        self.fault = 0
        if hi >= 3650:
            self.fault |= 1 << 0
        if lo <= 2700:
            self.fault |= 1 << 1
        if self.fault & 1 and not was & 1:
            self.counters[3] += 1
        if self.fault & 2 and not was & 2:
            self.counters[4] += 1
        self.charge_fet = not self.fault & 1
        self.discharge_fet = not self.fault & 2

    # ----- readings -----

    def cell_mv(self) -> list[int]:
        return [int(round(ocv(s) + self.current * r * 1000 + self.rng.gauss(0, 0.6)))
                for s, r in zip(self.cell_soc, self.cell_r, strict=False)]

    @property
    def voltage(self) -> float:
        return sum(self.cell_mv()) / 1000

    @property
    def remaining_ah(self) -> float:
        return self.capacity_ah * self.soc / 100

    @property
    def charge_limit(self) -> float:
        return 0.0 if not self.charge_fet else (5.0 if self.soc > 97 else 100.0)

    @property
    def discharge_limit(self) -> float:
        return 0.0 if not self.discharge_fet else 100.0

    def status(self) -> int:
        return 1 if self.current > 0.05 else 2 if self.current < -0.05 else 0
