"""JBD UP-series protocol (UP16S and relatives; Modbus-like, sold under many battery brands).

Frame:  <address> <function> <start hi lo> <end hi lo> <length hi lo> <payload...> <CRC lo hi>
CRC:    CRC-16/MODBUS over everything before it, low byte first.
Read:   function 0x78 with length 0. Reply: same header, payload = the block.
Push:   function 0x51, the BMS's own periodic summary on its Bluetooth/Wi-Fi port.

Writes (function 0x79) are never built anywhere in packwatch.

Field offsets follow community notes on the UP16S (docs/protocol/jbd-up.md); blocks 0x1000 and
0x2000 were checked against a real UP16S.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..model import DeviceInfo, Snapshot, Status
from .checksum import crc16_modbus
from .tables import (
    CAN_PROTOCOLS,
    RS485_PROTOCOLS,
    STATUS_NAMES,
    UP_ALARM_BITS,
    UP_EXTERNAL_BITS,
    UP_FAULT_BITS,
    UP_MOS_BITS,
    bit_names,
    bits_set,
    name_of,
)

FC_READ = 0x78
FC_WRITE = 0x79  # never sent
FC_SLAVE = 0x45  # read slave data (a read)
FC_SUMMARY = 0x51  # unsolicited summary

# Known read blocks: start -> (end, name)
BLOCKS: dict[int, tuple[int, str]] = {
    0x1000: (0x10A0, "status"),
    0x1800: (0x1900, "protection"),
    0x1C00: (0x1CA0, "pack"),
    0x2000: (0x2050, "capacity"),
    0x2400: (0x2450, "module"),
    0x2800: (0x280F, "clock"),
    0x2810: (0x283C, "product"),
}
STATUS, PROTECTION, PACK, CAPACITY, MODULE, CLOCK, PRODUCT = 0x1000, 0x1800, 0x1C00, 0x2000, 0x2400, 0x2800, 0x2810

KNOWN_FUNCTIONS = frozenset({FC_READ, FC_WRITE, FC_SLAVE, FC_SUMMARY, 0x42, 0x43, 0x44, 0x46, 0x47, 0x50})


def read_request(start: int, end: int | None = None, address: int = 1) -> bytes:
    """<address> 78 <start> <end> 00 00 <CRC>. end defaults to the known end of the block."""
    if end is None:
        if start not in BLOCKS:
            raise ValueError(f"unknown block 0x{start:04X}: give the end register")
        end = BLOCKS[start][0]
    if not (0 <= start <= end <= 0xFFFF):
        raise ValueError("bad register range")
    f = bytes([address & 0xFF, FC_READ]) + start.to_bytes(2, "big") + end.to_bytes(2, "big") + b"\x00\x00"
    return f + crc16_modbus(f).to_bytes(2, "little")


@dataclass(slots=True, frozen=True)
class Frame:
    address: int
    function: int
    start: int
    end: int
    payload: bytes


def frame_length(buf: bytes) -> int | None:
    if len(buf) < 8:
        return None
    return 8 + int.from_bytes(buf[6:8], "big") + 2


def parse(frame: bytes) -> Frame | None:
    if len(frame) < 10:
        return None
    n = int.from_bytes(frame[6:8], "big")
    if len(frame) != 8 + n + 2:
        return None
    if crc16_modbus(frame[:-2]) != int.from_bytes(frame[-2:], "little"):
        return None
    return Frame(frame[0], frame[1], int.from_bytes(frame[2:4], "big"), int.from_bytes(frame[4:6], "big"),
                 bytes(frame[8:8 + n]))


def build(function: int, start: int, end: int, payload: bytes, address: int = 1) -> bytes:
    """A frame with payload, as a BMS sends it (simulator and tests)."""
    f = (bytes([address, function]) + start.to_bytes(2, "big") + end.to_bytes(2, "big")
         + len(payload).to_bytes(2, "big") + payload)
    return f + crc16_modbus(f).to_bytes(2, "little")


def _u16(p: bytes, o: int) -> int:
    return int.from_bytes(p[o:o + 2], "big")


def _u32(p: bytes, o: int) -> int:
    return int.from_bytes(p[o:o + 4], "big")


def _c(raw: int) -> float:
    """Temperature encoded as (raw - 500) / 10 degrees C."""
    return round((raw - 500) / 10, 1)


def _k(raw: int) -> float:
    """Temperature in 0.1 K."""
    return round((raw - 2731) / 10, 1)


def _text(p: bytes, o: int, n: int) -> str | None:
    t = p[o:o + n].split(b"\x00")[0].decode("ascii", errors="replace").strip()
    return t or None


def _has(p: bytes, o: int, n: int = 2) -> bool:
    """Whether the payload holds n bytes at offset o."""
    return len(p) >= o + n


def decode_status(p: bytes, device_id: str = "") -> Snapshot:
    """Block 0x1000-0x10A0: the BMS's full status, cells and temperatures included."""
    if len(p) < 70:
        raise ValueError(f"status block too short: {len(p)} bytes")
    n = _u16(p, 66)
    if n > 32 or not _has(p, 68, 2 * n + 2):
        raise ValueError(f"implausible cell count {n}")
    cells = [_u16(p, 68 + 2 * i) for i in range(n)]
    t = 68 + 2 * n
    m = _u16(p, t)
    if m > 16 or not _has(p, t + 2, 2 * m):
        raise ValueError(f"implausible temperature count {m}")
    temps = [_c(_u16(p, t + 2 + 2 * i)) for i in range(m)]
    o = t + 2 + 2 * m
    fault, alarm, mos = _u32(p, 24), _u32(p, 28), _u16(p, 32)
    status_raw = _u16(p, 20)
    s = Snapshot(
        device_id=device_id,
        source="up-status",
        voltage=_u16(p, 0) / 100,
        current=round((_u32(p, 4) - 300000) / 100, 2),
        soc=_u16(p, 8) / 100,
        remaining_ah=_u16(p, 10) / 100,
        full_ah=_u16(p, 12) / 100,
        rated_ah=_u16(p, 14) / 100,
        temp_mos=_c(_u16(p, 16)),
        temp_ambient=_c(_u16(p, 18)),
        status=Status(name_of(STATUS_NAMES, status_raw)) if status_raw < 3 else Status.UNKNOWN,
        soh=float(_u16(p, 22)),
        fault_bits=fault,
        alarm_bits=alarm,
        faults=bit_names(UP_FAULT_BITS, fault),
        alarms=bit_names(UP_ALARM_BITS, alarm),
        discharge_fet=bool(mos & 1),
        charge_fet=bool(mos & 2),
        cycles=_u16(p, 36),
        charge_voltage_limit=_u16(p, 58) / 10,
        charge_current_limit=_u16(p, 60) / 10,
        discharge_voltage_limit=_u16(p, 62) / 10,
        discharge_current_limit=_u16(p, 64) / 10,
        cells=cells,
        temps=temps,
    )
    s.extra.update({
        "mos_bits": mos,
        "switches": bit_names(UP_MOS_BITS, mos, 16),
        "external": bit_names(UP_EXTERNAL_BITS, _u16(p, 34), 16),
        "temp_avg": _c(_u16(p, 56)),
        "cell_count": n,
        "temp_count": m,
    })
    if _has(p, o + 2):
        s.balancing = bits_set(_u16(p, o + 2), 16)
    if _has(p, o + 4):
        fw = _u16(p, o + 4)
        s.extra["firmware"] = f"{fw >> 8}.{fw & 0xFF}"
    if _has(p, o + 6, 30):
        s.extra["pack_serial"] = _text(p, o + 6, 30)
    if _has(p, o + 36):
        s.packs = _u16(p, o + 36)
    if _has(p, o + 38):
        s.extra["packs_online"] = bits_set(_u16(p, o + 38), 16)
    if _has(p, o + 42):
        s.extra["can_protocol"] = name_of(CAN_PROTOCOLS, _u16(p, o + 42))
    if _has(p, o + 44):
        s.extra["rs485_protocol"] = name_of(RS485_PROTOCOLS, _u16(p, o + 44))
    return s


def decode_summary(p: bytes, device_id: str = "") -> Snapshot:
    """Function 0x51: the BMS's own periodic summary (no single cells).
    MOSFET bit order here: bit 0 charge, bit 1 discharge. Temperatures in 0.1 K."""
    if len(p) < 46:
        raise ValueError(f"summary too short: {len(p)} bytes")
    current = int.from_bytes(p[2:4], "big", signed=True) / 10
    mos = _u16(p, 18)
    fault = _u32(p, 30)
    s = Snapshot(
        device_id=device_id,
        source="summary",
        voltage=_u16(p, 0) / 100,
        current=current,
        soc=float(_u16(p, 4)),
        soh=float(_u16(p, 6)),
        temp_ambient=_k(_u16(p, 8)),
        charge_fet=bool(mos & 1),
        discharge_fet=bool(mos & 2),
        remaining_ah=_u16(p, 20) / 10,
        full_ah=_u16(p, 22) / 10,
        packs=_u16(p, 24),
        cycles=_u16(p, 28),
        fault_bits=fault,
        faults=bit_names(UP_FAULT_BITS, fault),
        status=Status.CHARGING if current > 0.05 else Status.DISCHARGING if current < -0.05 else Status.IDLE,
    )
    s.extra.update({
        "cell_max": _u16(p, 10), "cell_min": _u16(p, 12),
        "temp_max": _k(_u16(p, 14)), "temp_min": _k(_u16(p, 16)),
        "cell_max_index": p[35], "cell_min_index": p[37],
        "temp_max_sensor": p[39], "temp_min_sensor": p[41],
        "can_protocol": name_of(CAN_PROTOCOLS, _u16(p, 42)),
        "rs485_protocol": name_of(RS485_PROTOCOLS, _u16(p, 44)),
        "mos_bits": mos,
    })
    return s


def decode_capacity(p: bytes) -> dict[str, Any]:
    """Block 0x2000-0x2050: capacity, lifetime totals and configured limits."""
    if len(p) < 24:
        raise ValueError(f"capacity block too short: {len(p)} bytes")
    out: dict[str, Any] = {
        "rated_ah": _u16(p, 0) / 100,
        "full_ah": _u16(p, 2) / 100,
        "remaining_ah": _u16(p, 4) / 100,
        "soc": _u16(p, 6) / 100,
        "soh": _u16(p, 8),
        "cycles": _u16(p, 10),
        "cycle_falloff_factor": _u16(p, 12),
        "cycle_factor_pct": _u16(p, 14),
        "total_charge_ah": _u32(p, 16) / 10,
        "total_discharge_ah": _u32(p, 20) / 10,
    }
    if _has(p, 24):
        out["self_power_factor"] = _u16(p, 24)
    if _has(p, 26, 16):
        out["ocv_table"] = [{"mv": _u16(p, 26 + 4 * i), "soc": _u16(p, 28 + 4 * i)} for i in range(4)]
    if _has(p, 42, 8):
        out.update({
            "config_charge_voltage": _u16(p, 42) / 10,
            "config_charge_current": _u16(p, 44) / 10,
            "config_discharge_voltage": _u16(p, 46) / 10,
            "config_discharge_current": _u16(p, 48) / 10,
        })
    if _has(p, 50, 14):
        out.update({
            "cell_count": _u16(p, 50),
            "shunt_micro_ohm": _u16(p, 52),
            "temp_count": _u16(p, 54),
            "short_circuit_a": _u16(p, 56),
            "short_circuit_delay_us": _u16(p, 58),
            "capacity_algorithm_flags": _u16(p, 60),
            "function_config": _u16(p, 62),
        })
    return out


def decode_pack(p: bytes) -> dict[str, Any]:
    """Block 0x1C00-0x1CA0: balancing, full-charge and sleep settings, identity strings and dates.
    Offsets are inferred from community notes; values are reported, never interpreted for control."""
    if len(p) < 52:
        raise ValueError(f"pack block too short: {len(p)} bytes")
    out: dict[str, Any] = {
        "balance_start_mv": _u16(p, 4),
        "balance_delta_mv": _u16(p, 6),
        "heater_start_c": _c(_u16(p, 8)),
        "heater_stop_c": _c(_u16(p, 10)),
        "full_charge_voltage": _u16(p, 12) / 100,
        "full_charge_current_raw": _u16(p, 14),
        "bms_code": _text(p, 16, 30),
    }
    if _has(p, 46, 6):
        out["bms_date"] = _date3(p, 46)
    if _has(p, 52, 30):
        out["pack_serial"] = _text(p, 52, 30)
    if _has(p, 82, 6):
        out["pack_date"] = _date3(p, 82)
    if _has(p, 88, 30):
        out["manufacturer"] = _text(p, 88, 30)
    if _has(p, 118, 16):
        out.update({
            "can_protocol": name_of(CAN_PROTOCOLS, _u16(p, 118)),
            "sleep_voltage_mv": _u16(p, 120),
            "sleep_delay_min": _u16(p, 122),
            "balance_mode": {0: "charging", 1: "idle"}.get(_u16(p, 124), str(_u16(p, 124))),
            "rs485_protocol": name_of(RS485_PROTOCOLS, _u16(p, 126)),
            "can_baud_code": _u16(p, 128),
            "rs485_baud_code": _u16(p, 130),
            "sleep_current_a": _u16(p, 132) / 10,
        })
    return out


def _date3(p: bytes, o: int) -> str | None:
    y, m, d = _u16(p, o), _u16(p, o + 2), _u16(p, o + 4)
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    return f"{y + 2000 if y < 100 else y:04d}-{m:02d}-{d:02d}"


def decode_clock(p: bytes) -> dict[str, Any]:
    """Block 0x2800-0x280F: the BMS's real-time clock."""
    if len(p) < 12:
        raise ValueError("clock block too short")
    y, mo, d, h, mi, s = (_u16(p, 2 * i) for i in range(6))
    return {"clock": f"{y + 2000 if y < 100 else y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{s:02d}"}


def decode_product(p: bytes) -> DeviceInfo:
    """Block 0x2810-0x283C: model id, hardware revision, firmware, model and project strings."""
    if len(p) < 12:
        raise ValueError("product block too short")
    info = DeviceInfo(
        hardware=f"rev {_u16(p, 2)}",
        firmware=f"{_u16(p, 4)}.{_u16(p, 6)}.{_u16(p, 8)}",
        protocols=["up"],
    )
    if _has(p, 12, 16):
        info.model = _text(p, 12, 16)
    if _has(p, 28, 16):
        info.extra["project_code"] = _text(p, 28, 16)
    info.extra["model_id"] = _u16(p, 0)
    return info


def info_from_status(s: Snapshot) -> DeviceInfo:
    return DeviceInfo(
        firmware=s.extra.get("firmware"),
        serial=s.extra.get("pack_serial"),
        cell_count=s.extra.get("cell_count"),
        temp_count=s.extra.get("temp_count"),
        protocols=["up"],
    )
