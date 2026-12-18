"""Names for bit fields and enumerations reported by JBD BMS boards.

Sources: JBD's classic RS485/UART protocol description and community notes on the UP series
(see docs/protocol/). Bits not listed here are reported as "bit <n>".
"""

from __future__ import annotations

from collections.abc import Sequence

# UP series, block 0x1000 offset 24: level-2 protection ("fault"), the BMS has acted.
UP_FAULT_BITS = (
    "cell over-voltage", "cell under-voltage", "pack over-voltage", "pack under-voltage",
    "charge over-current 1", "charge over-current 2", "discharge over-current 1", "discharge over-current 2",
    "charge over-temperature", "charge under-temperature", "discharge over-temperature",
    "discharge under-temperature", "MOSFET over-temperature", "ambient over-temperature",
    "ambient under-temperature", "cell voltage difference", "temperature difference", "SOC low",
    "short circuit", "cell offline", "temperature sensor failure", "charge MOSFET fault",
    "discharge MOSFET fault", "current limiting anomaly", "aerosol", "full-charge protection",
    "AFE communication", "reverse connection",
)

# UP series, block 0x1000 offset 28: level-1 alarm (warning only).
UP_ALARM_BITS = (
    "cell over-voltage", "cell under-voltage", "pack over-voltage", "pack under-voltage",
    "charge over-current", "discharge over-current", "charge over-temperature", "charge under-temperature",
    "discharge over-temperature", "discharge under-temperature", "MOSFET over-temperature",
    "ambient over-temperature", "ambient under-temperature", "cell voltage difference",
    "temperature difference", "SOC low", "EEPROM fault", "RTC abnormal", "full-charge protection",
)

# UP series, block 0x1000 offset 32: switches and actuators.
UP_MOS_BITS = (
    "discharge", "charge", "precharge", "heater", "fan", "dry contact 1", "dry contact 2", "current limiting",
)

# UP series, block 0x1000 offset 34: external devices seen.
UP_EXTERNAL_BITS = ("charger", "load", "switch")

# Classic protocol, register 0x03 bytes 16-17: protection status.
CLASSIC_PROTECTION_BITS = (
    "cell over-voltage", "cell under-voltage", "pack over-voltage", "pack under-voltage",
    "charge over-temperature", "charge under-temperature", "discharge over-temperature",
    "discharge under-temperature", "charge over-current", "discharge over-current", "short circuit",
    "front-end IC error", "MOSFET locked by software",
)

# Classic protocol, register 0xAA: protection trip counters, two bytes each.
COUNTER_NAMES = (
    "short circuit", "charge over-current", "discharge over-current", "cell over-voltage",
    "cell under-voltage", "charge over-temperature", "charge under-temperature",
    "discharge over-temperature", "discharge under-temperature", "pack over-voltage",
    "pack under-voltage", "counter 12",
)

STATUS_NAMES = ("idle", "charging", "discharging")

CAN_PROTOCOLS = (
    "Pylon", "Growatt", "Goodwe", "Sofar", "Victron", "Voltronic", "LXP", "Deye", "Ginlong", "SMA",
    "VMII", "SRNE", "INVT", "Soroups", "Must", "Aiswei",
)
RS485_PROTOCOLS = (
    "Pylon", "Growatt", "Voltronic", "LXP", "Deye", "INVT", "SRNE", "IY-Power", "SMK", "PACE",
    "HNJD", "SAKO", "EXT-06", "EXT-07", "EXT-08", "EXT-09",
)


def name_of(table: Sequence[str], index: int) -> str:
    return table[index] if 0 <= index < len(table) else str(index)


def bit_names(table: Sequence[str], mask: int | None, width: int = 32) -> list[str]:
    if not mask:
        return []
    return [table[b] if b < len(table) else f"bit {b}" for b in range(width) if mask >> b & 1]


def bits_set(mask: int | None, width: int = 32) -> list[int]:
    """1-based positions of set bits (cell numbers for balancing masks)."""
    if not mask:
        return []
    return [b + 1 for b in range(width) if mask >> b & 1]
