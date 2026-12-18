"""JBD "product info" frames (3B 3C), as used by JBD's app and cloud on UP-series boards.

Request: 3B 3C 00 <7 zero bytes> 01 00 <CRC-16/MODBUS big-endian over direction..length> 0D
Reply:   3B 3C 01 <7 zero bytes> <command> <length> <TLV...> <CRC> 0D
TLV tags: 1 unknown, 2 BMS model, 3 BMS firmware, 4 serial number.
"""

from __future__ import annotations

from ..model import DeviceInfo
from .checksum import crc16_modbus

MAGIC = b"\x3b\x3c"
TAGS = {2: "model", 3: "firmware", 4: "serial"}


def read_request() -> bytes:
    body = b"\x00" + bytes(7) + b"\x01\x00"
    return MAGIC + body + crc16_modbus(body).to_bytes(2, "big") + b"\x0d"


REQUEST = read_request()


def frame_length(buf: bytes) -> int | None:
    if len(buf) < 12:
        return None
    return 12 + buf[11] + 3


def is_frame(frame: bytes) -> bool:
    if len(frame) < 15 or frame[:2] != MAGIC or frame[-1] != 0x0D:
        return False
    if len(frame) != 12 + frame[11] + 3:
        return False
    return crc16_modbus(frame[2:-3]) == int.from_bytes(frame[-3:-1], "big")


def decode(frame: bytes, require_crc: bool = False) -> DeviceInfo | None:
    """Model, firmware and serial from a reply. None if it is not a reply or carries no identity
    (a module's own query sometimes gets an empty answer)."""
    if frame[:2] != MAGIC or len(frame) < 12 or frame[2] != 1:
        return None
    if require_crc and not is_frame(frame):
        return None
    out: dict[str, str] = {}
    k, end = 12, min(len(frame), 12 + frame[11])
    while k + 2 <= end and frame[k] in (1, 2, 3, 4):
        tag, n = frame[k], frame[k + 1]
        if tag in TAGS:
            v = frame[k + 2:k + 2 + n].rstrip(b"\x00").decode("ascii", errors="replace").strip()
            if v:
                out[TAGS[tag]] = v
        k += 2 + n
    if not out:
        return None
    return DeviceInfo(model=out.get("model"), firmware=out.get("firmware"), serial=out.get("serial"),
                      protocols=["up"])


def build_reply(model: str, firmware: str, serial: str) -> bytes:
    """A reply as a BMS sends it (simulator and tests)."""
    tlv = b"\x01\x04\x00\x00\x00\x00"
    for tag, value in ((2, model), (3, firmware), (4, serial)):
        v = value.encode("ascii")
        tlv += bytes([tag, len(v)]) + v
    body = b"\x01" + bytes(7) + b"\x01" + bytes([len(tlv)]) + tlv
    return MAGIC + body + crc16_modbus(body).to_bytes(2, "big") + b"\x0d"
