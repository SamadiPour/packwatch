"""packwatch must never send anything but read requests to a BMS."""

from __future__ import annotations

import pytest

from packwatch.protocol import ReadOnlyViolation, check_read_only, classic, is_read_request, product_info, up
from packwatch.protocol.checksum import crc16_modbus
from packwatch.simulator import SimBms, SimLink


def up_frame(fc: int, start: int, end: int, payload: bytes = b"") -> bytes:
    f = bytes([1, fc]) + start.to_bytes(2, "big") + end.to_bytes(2, "big") + len(payload).to_bytes(2, "big") + payload
    return f + crc16_modbus(f).to_bytes(2, "little")


ALLOWED = [
    classic.read_request(0x03), classic.read_request(0x04), classic.read_request(0x05), classic.read_request(0xAA),
    up.read_request(up.STATUS), up.read_request(up.CAPACITY), up.read_request(up.PACK), product_info.REQUEST,
    up_frame(up.FC_SLAVE, 0, 0x54),
]

REFUSED = [
    bytes.fromhex("dd5a000256785fff77"),  # classic: enter factory mode (a write)
    bytes.fromhex("dd5ae1020000ff1d77"),  # classic: MOSFET control (a write)
    bytes.fromhex("dda51000fff077"),  # classic read of an EEPROM register (needs factory mode)
    up_frame(up.FC_WRITE, 0x2902, 0x2904, bytes.fromhex("114a42440000")),  # UP: switch MOSFETs off
    up_frame(up.FC_WRITE, 0x2908, 0x290A, bytes.fromhex("114a4244a502")),  # UP: deep sleep
    up_frame(up.FC_READ, 0x1000, 0x10A0, b"\x00\x01"),  # a "read" carrying data
    up_frame(0x46, 0, 0),  # slave reset
    b"",
    b"\x00" * 10,
    up.read_request(up.STATUS)[:-1] + b"\x00",  # bad CRC
]


@pytest.mark.parametrize("frame", ALLOWED)
def test_reads_pass(frame):
    assert is_read_request(frame)
    assert check_read_only(frame) == frame


@pytest.mark.parametrize("frame", REFUSED)
def test_everything_else_refused(frame):
    assert not is_read_request(frame)
    with pytest.raises(ReadOnlyViolation):
        check_read_only(frame)


async def test_link_refuses_write_before_sending():
    bms = SimBms()
    link = SimLink(bms)
    await link.connect()
    with pytest.raises(ReadOnlyViolation):
        await link.request(REFUSED[3])
    assert bms.requests == 0  # nothing reached the BMS


def test_no_write_builders_in_codebase():
    """Guard against a future write helper: no module may build function 0x79 or classic 0x5A frames."""
    import pathlib
    import re
    root = pathlib.Path(__file__).parents[1] / "src" / "packwatch"
    offenders = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"bytes\(\[\s*(?:0x)?[Dd][Dd]\s*,\s*0x5[Aa]", text) or re.search(r"\[addr\w*,\s*FC_WRITE", text):
            offenders.append(str(path))
    assert offenders == []
