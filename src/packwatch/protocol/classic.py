"""Classic JBD protocol (also sold as Xiaoxiang / Overkill Solar / "SP" boards).

Request:  DD A5 <register> 00 <checksum hi> <checksum lo> 77      (read; A5 = read)
Reply:    DD <register> <status> <length> <data...> <checksum hi> <checksum lo> 77
Checksum: 0x10000 minus the sum of the bytes from the register (request) or status (reply)
          up to the end of the data.

Only reads exist in this module. Writes (DD 5A ...) are never built anywhere in packwatch.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..model import DeviceInfo, ProtectionCounters, Snapshot, Status
from .checksum import classic_checksum
from .tables import CLASSIC_PROTECTION_BITS, COUNTER_NAMES, bit_names, bits_set, name_of

START, END, READ, WRITE = 0xDD, 0x77, 0xA5, 0x5A

REG_BASIC = 0x03  # pack status
REG_CELLS = 0x04  # cell voltages
REG_VERSION = 0x05  # hardware version / model string
REG_COUNTERS = 0xAA  # protection trip counters (not on every board)

READ_REGISTERS = frozenset({REG_BASIC, REG_CELLS, REG_VERSION, REG_COUNTERS})


def read_request(register: int) -> bytes:
    """DD A5 <register> 00 <checksum> 77."""
    if register not in READ_REGISTERS:
        raise ValueError(f"register 0x{register:02X} is not a known classic read register")
    body = bytes([register, 0x00])
    return bytes([START, READ]) + body + classic_checksum(body).to_bytes(2, "big") + bytes([END])


@dataclass(slots=True, frozen=True)
class Reply:
    register: int
    status: int
    data: bytes


def frame_length(buf: bytes) -> int | None:
    """Length of the classic frame at the start of buf, or None if more bytes are needed."""
    if len(buf) < 4:
        return None
    return buf[3] + 7


def parse_reply(frame: bytes) -> Reply | None:
    """Validate one reply frame. None if it is damaged or not a classic reply."""
    if len(frame) < 7 or frame[0] != START or frame[-1] != END:
        return None
    n = frame[3]
    if len(frame) != n + 7:
        return None
    if classic_checksum(frame[2:4 + n]) != int.from_bytes(frame[4 + n:6 + n], "big"):
        return None
    return Reply(frame[1], frame[2], bytes(frame[4:4 + n]))


def build_reply(register: int, data: bytes, status: int = 0) -> bytes:
    """A reply frame, as a BMS sends it (used by the simulator and tests)."""
    body = bytes([status, len(data)]) + data
    return bytes([START, register]) + body + classic_checksum(body).to_bytes(2, "big") + bytes([END])


def _u16(d: bytes, o: int) -> int:
    return int.from_bytes(d[o:o + 2], "big")


def _s16(d: bytes, o: int) -> int:
    return int.from_bytes(d[o:o + 2], "big", signed=True)


def _kelvin(raw: int) -> float:
    return round((raw - 2731) / 10, 1)


def decode_date(raw: int) -> str | None:
    if not raw:
        return None
    y, m, d = (raw >> 9) + 2000, (raw >> 5) & 0x0F, raw & 0x1F
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{m:02d}-{d:02d}"


def decode_basic(data: bytes, device_id: str = "") -> Snapshot:
    """Register 0x03.

    0 voltage (10 mV), 2 current (10 mA, signed, + = charging), 4 remaining (10 mAh), 6 nominal (10 mAh),
    8 cycles, 10 production date, 12 balance cells 1-16, 14 balance cells 17-32, 16 protection status,
    18 software version, 19 SOC %, 20 FET (bit 0 charge, bit 1 discharge), 21 cell count, 22 NTC count,
    23 NTC temperatures (0.1 K each). Newer firmware appends humidity, alarm, full capacity,
    remaining capacity and balance current; those are read when present.
    """
    if len(data) < 23:
        raise ValueError(f"basic info too short: {len(data)} bytes")
    ntc = data[22]
    temps = [_kelvin(_u16(data, 23 + 2 * i)) for i in range(ntc) if 25 + 2 * i <= len(data)]
    balance = _u16(data, 12) | _u16(data, 14) << 16
    protection = _u16(data, 16)
    fet = data[20]
    current = _s16(data, 2) / 100
    s = Snapshot(
        device_id=device_id,
        source="classic",
        voltage=_u16(data, 0) / 100,
        current=current,
        remaining_ah=_u16(data, 4) / 100,
        rated_ah=_u16(data, 6) / 100,
        cycles=_u16(data, 8),
        soc=float(data[19]),
        charge_fet=bool(fet & 1),
        discharge_fet=bool(fet & 2),
        protection_bits=protection,
        faults=bit_names(CLASSIC_PROTECTION_BITS, protection, 16),
        balancing=bits_set(balance),
        temps=temps,
        status=Status.CHARGING if current > 0.05 else Status.DISCHARGING if current < -0.05 else Status.IDLE,
    )
    s.extra.update({
        "software_version": data[18],
        "production_date": decode_date(_u16(data, 10)),
        "cell_count": data[21],
        "temp_count": ntc,
    })
    tail = 23 + 2 * ntc
    ext = data[tail:]
    if len(ext) >= 1:
        s.extra["humidity"] = ext[0]
    if len(ext) >= 3:
        s.extra["alarm_bits"] = _u16(ext, 1)
    if len(ext) >= 5:
        s.full_ah = _u16(ext, 3) / 100
    if len(ext) >= 7:
        s.extra["remaining_ah_ext"] = _u16(ext, 5) / 100
    if len(ext) >= 9:
        s.extra["balance_current_ma"] = _u16(ext, 7)
    if s.full_ah is None:
        s.full_ah = s.rated_ah
    return s


def decode_cells(data: bytes) -> list[int]:
    """Register 0x04: cell voltages in mV, two bytes each."""
    return [_u16(data, i) for i in range(0, len(data) - 1, 2)]


def decode_version(data: bytes) -> DeviceInfo:
    """Register 0x05: hardware version string (often the board model)."""
    text = data.rstrip(b"\x00").decode("ascii", errors="replace").strip()
    return DeviceInfo(model=text or None, hardware=text or None, protocols=["classic"])


def decode_counters(data: bytes) -> ProtectionCounters:
    """Register 0xAA: trip counters, two bytes each, in COUNTER_NAMES order."""
    return ProtectionCounters({name_of(COUNTER_NAMES, i): _u16(data, 2 * i) for i in range(len(data) // 2)})


def info_from_basic(s: Snapshot) -> DeviceInfo:
    v = s.extra.get("software_version")
    return DeviceInfo(
        firmware=f"{v >> 4}.{v & 0x0F}" if isinstance(v, int) else None,
        production_date=s.extra.get("production_date"),
        cell_count=s.extra.get("cell_count"),
        temp_count=s.extra.get("temp_count"),
        protocols=["classic"],
    )
