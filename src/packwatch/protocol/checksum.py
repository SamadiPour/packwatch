"""Checksums used by JBD BMS frames and the Wi-Fi module's frames."""

from __future__ import annotations


def crc16_modbus(data: bytes) -> int:
    """CRC-16/MODBUS: poly 0xA001 (reflected 0x8005), init 0xFFFF. UP-series frames send it low byte first."""
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c


def crc16_x25(data: bytes) -> int:
    """CRC-16/X-25 (as in GT06 tracker frames): poly 0x8408 reflected, init 0xFFFF, final xor 0xFFFF."""
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
    return c ^ 0xFFFF


def classic_checksum(data: bytes) -> int:
    """Classic JBD checksum: 0x10000 minus the byte sum, 16 bits, sent high byte first."""
    return (0x10000 - sum(data)) & 0xFFFF
