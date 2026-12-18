"""Protocol-independent data model.

Every driver turns its frames into these types; storage, sinks, alerts and the web UI only
ever see these. Units: V, A (positive = charging), Ah, %, mV for cells, degrees Celsius.
Times are Unix epoch seconds (UTC).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

# Flags a BMS raises in normal operation: the end of a full charge. Logged, but not treated as a problem.
BENIGN_FLAGS = frozenset({"full-charge protection"})


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Status(StrEnum):
    IDLE = "idle"
    CHARGING = "charging"
    DISCHARGING = "discharging"
    UNKNOWN = "unknown"


@dataclass(slots=True)
class Snapshot:
    """One complete reading of a battery pack."""

    device_id: str
    ts: float = field(default_factory=time.time)
    source: str = ""  # which frame(s) this came from: "up-status", "classic", "summary"

    voltage: float | None = None
    current: float | None = None
    soc: float | None = None
    soh: float | None = None
    remaining_ah: float | None = None
    full_ah: float | None = None
    rated_ah: float | None = None
    cycles: int | None = None
    status: Status = Status.UNKNOWN

    cells: list[int] = field(default_factory=list)  # mV, cell 1 first
    balancing: list[int] = field(default_factory=list)  # 1-based numbers of balancing cells
    temps: list[float] = field(default_factory=list)  # cell temperature sensors
    temp_mos: float | None = None
    temp_ambient: float | None = None

    charge_fet: bool | None = None
    discharge_fet: bool | None = None
    fault_bits: int | None = None  # UP level-2 protection
    alarm_bits: int | None = None  # UP level-1 alarm
    protection_bits: int | None = None  # classic protection status
    faults: list[str] = field(default_factory=list)
    alarms: list[str] = field(default_factory=list)

    charge_voltage_limit: float | None = None
    charge_current_limit: float | None = None
    discharge_voltage_limit: float | None = None
    discharge_current_limit: float | None = None

    total_charge_ah: float | None = None
    total_discharge_ah: float | None = None
    packs: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    # ----- derived values -----

    @property
    def power(self) -> float | None:
        if self.voltage is None or self.current is None:
            return None
        return round(self.voltage * self.current, 1)

    @property
    def cell_min(self) -> int | None:
        return min(self.cells) if self.cells else self.extra.get("cell_min")

    @property
    def cell_max(self) -> int | None:
        return max(self.cells) if self.cells else self.extra.get("cell_max")

    @property
    def cell_min_index(self) -> int | None:
        return self.cells.index(min(self.cells)) + 1 if self.cells else self.extra.get("cell_min_index")

    @property
    def cell_max_index(self) -> int | None:
        return self.cells.index(max(self.cells)) + 1 if self.cells else self.extra.get("cell_max_index")

    @property
    def cell_avg(self) -> float | None:
        return round(sum(self.cells) / len(self.cells), 1) if self.cells else None

    @property
    def cell_spread(self) -> int | None:
        lo, hi = self.cell_min, self.cell_max
        return None if lo is None or hi is None else hi - lo

    @property
    def temp_min(self) -> float | None:
        return min(self.temps) if self.temps else self.extra.get("temp_min")

    @property
    def temp_max(self) -> float | None:
        return max(self.temps) if self.temps else self.extra.get("temp_max")

    @property
    def serious_faults(self) -> list[str]:
        """Active protections except the normal end-of-charge one."""
        return [f for f in self.faults if f not in BENIGN_FLAGS]

    @property
    def serious_alarms(self) -> list[str]:
        return [a for a in self.alarms if a not in BENIGN_FLAGS]

    @property
    def remaining_wh(self) -> float | None:
        if self.remaining_ah is None or self.voltage is None:
            return None
        return round(self.remaining_ah * self.voltage, 1)

    @property
    def time_to_empty_h(self) -> float | None:
        """Hours left at the present discharge rate."""
        if self.remaining_ah is None or not self.current or self.current >= -0.05:
            return None
        return round(self.remaining_ah / -self.current, 2)

    @property
    def time_to_full_h(self) -> float | None:
        """Hours to full at the present charge rate."""
        if self.remaining_ah is None or self.full_ah is None or not self.current or self.current <= 0.05:
            return None
        return round(max(self.full_ah - self.remaining_ah, 0) / self.current, 2)

    def metric(self, name: str) -> Any:
        """A field or derived value by name; `cell3` or `cell[3]` is cell 3, `temp2` is sensor 2."""
        if name.startswith("cell") and name[4:].strip("[]").isdigit():
            i = int(name[4:].strip("[]")) - 1
            return self.cells[i] if 0 <= i < len(self.cells) else None
        if name.startswith("temp") and name[4:].strip("[]").isdigit():
            i = int(name[4:].strip("[]")) - 1
            return self.temps[i] if 0 <= i < len(self.temps) else None
        if name in DERIVED:
            return getattr(self, name)
        if name in self.__dataclass_fields__:
            return getattr(self, name)
        return self.extra.get(name)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = str(self.status)
        for name in DERIVED:
            d[name] = getattr(self, name)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Snapshot:
        kwargs = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        if "status" in kwargs:
            try:
                kwargs["status"] = Status(kwargs["status"])
            except ValueError:
                kwargs["status"] = Status.UNKNOWN
        return cls(**kwargs)

    def merge(self, other: Snapshot) -> Snapshot:
        """Fill fields that are None or empty here from another snapshot of the same moment."""
        for name in self.__dataclass_fields__:
            if name in ("device_id", "ts", "extra"):
                continue
            mine = getattr(self, name)
            if mine is None or mine == [] or mine == Status.UNKNOWN:
                setattr(self, name, getattr(other, name))
        for k, v in other.extra.items():
            self.extra.setdefault(k, v)
        if other.source and other.source not in self.source.split("+"):
            self.source = f"{self.source}+{other.source}" if self.source else other.source
        return self


DERIVED = (
    "power", "cell_min", "cell_max", "cell_min_index", "cell_max_index", "cell_avg", "cell_spread",
    "temp_min", "temp_max", "remaining_wh", "time_to_empty_h", "time_to_full_h", "serious_faults", "serious_alarms",
)


@dataclass(slots=True)
class DeviceInfo:
    """Identity of a BMS, as far as it reports one."""

    model: str | None = None
    firmware: str | None = None
    hardware: str | None = None
    serial: str | None = None
    manufacturer: str | None = None
    production_date: str | None = None
    cell_count: int | None = None
    temp_count: int | None = None
    module_firmware: str | None = None  # Wi-Fi module
    protocols: list[str] = field(default_factory=list)  # "up", "classic", "summary"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def merge(self, other: DeviceInfo) -> DeviceInfo:
        for name in self.__dataclass_fields__:
            if name == "extra":
                continue
            if getattr(self, name) in (None, []) and getattr(other, name) not in (None, []):
                setattr(self, name, getattr(other, name))
        self.extra.update(other.extra)
        return self


@dataclass(slots=True)
class ProtectionCounters:
    """How often each protection has tripped since the BMS was made (no timestamps)."""

    counts: dict[str, int] = field(default_factory=dict)

    def diff(self, old: ProtectionCounters | None) -> dict[str, tuple[int | None, int]]:
        if old is None:
            return {}
        return {k: (old.counts.get(k), v) for k, v in self.counts.items() if old.counts.get(k) != v}

    def to_dict(self) -> dict[str, int]:
        return dict(self.counts)


@dataclass(slots=True)
class Event:
    """Something that changed or went wrong."""

    device_id: str
    kind: str  # fault, alarm, fet, limit, counter, link, config, alert, cloud, info, ...
    message: str
    severity: Severity = Severity.INFO
    ts: float = field(default_factory=time.time)
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = str(self.severity)
        return d
