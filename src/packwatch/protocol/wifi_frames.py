"""Frames of JBD's Wi-Fi module (BW03 family) on its MQTT link.

The module publishes hex text of GT06-style frames:
  79 79 <length: 2 bytes> <type: 2 bytes> <content> <serial: 2 bytes> <CRC-16/X-25> 0D 0A
  78 78 <length: 1 byte>  <type: 1 byte>  <content> <serial: 2 bytes> <CRC-16/X-25> 0D 0A
The length counts from the type to the CRC; the CRC covers length..serial.

Types seen:
  01     login (module ID, module firmware, BMS name, Wi-Fi name); answered with 78 78 05 01 ...
  94 01  device info (a product-info reply)
  9C 03  one BMS frame the module forwards on its own (the BMS's 0x51 summary, sometimes classic 0x03)
  9B 06  request to the BMS: BMS frame + 4-byte request ID; the reply carries the same ID
"""

from __future__ import annotations

from dataclasses import dataclass

from .checksum import crc16_x25

TYPE_LOGIN = b"\x01"
TYPE_INFO = b"\x94\x01"
TYPE_FORWARD = b"\x9c\x03"
TYPE_REQUEST = b"\x9b\x06"


@dataclass(slots=True, frozen=True)
class ModuleFrame:
    kind: bytes
    content: bytes
    serial: int


def wrap(content: bytes, serial: int, kind: bytes = TYPE_REQUEST) -> bytes:
    """A long (79 79) frame."""
    body = kind + content + (serial & 0xFFFF).to_bytes(2, "big")
    head = (len(body) + 2).to_bytes(2, "big") + body
    return b"\x79\x79" + head + crc16_x25(head).to_bytes(2, "big") + b"\r\n"


def wrap_short(content: bytes, serial: int, kind: bytes) -> bytes:
    """A short (78 78) frame."""
    body = kind + content + (serial & 0xFFFF).to_bytes(2, "big")
    head = bytes([len(body) + 2]) + body
    return b"\x78\x78" + head + crc16_x25(head).to_bytes(2, "big") + b"\r\n"


def unwrap(frame: bytes) -> ModuleFrame | None:
    if len(frame) < 10 or frame[-2:] != b"\r\n":
        return None
    if frame[:2] == b"\x79\x79":
        n, head, kind_len = int.from_bytes(frame[2:4], "big"), 4, 2
    elif frame[:2] == b"\x78\x78":
        n, head, kind_len = frame[2], 3, 1
    else:
        return None
    if n != len(frame) - head - 2:
        return None
    if crc16_x25(frame[2:-4]) != int.from_bytes(frame[-4:-2], "big"):
        return None
    return ModuleFrame(bytes(frame[head:head + kind_len]), bytes(frame[head + kind_len:-6]),
                       int.from_bytes(frame[-6:-4], "big"))


def login_reply(serial: int) -> bytes:
    """78 78 05 01 <serial> <CRC> 0D 0A."""
    head = b"\x05\x01" + (serial & 0xFFFF).to_bytes(2, "big")
    return b"\x78\x78" + head + crc16_x25(head).to_bytes(2, "big") + b"\r\n"


def to_bytes(payload: bytes) -> bytes:
    """The module sends frames as hex text; accept raw binary too."""
    try:
        return bytes.fromhex(payload.strip().decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return payload


def to_text(frame: bytes) -> bytes:
    """Frames go to the module as uppercase hex text, as the vendor's server sends them."""
    return frame.hex().upper().encode()


@dataclass(slots=True, frozen=True)
class Login:
    module_id: str  # 6 bytes, the module's MAC
    module_firmware: str | None
    bms_name: str | None
    # The Wi-Fi network name is also in the login; packwatch never keeps it.


def parse_login(content: bytes) -> Login:
    """Login content: 2 bytes, 6-byte module ID, 4 unknown bytes, then length-prefixed strings
    (module firmware, BMS name, Wi-Fi name)."""
    parts: list[str] = []
    k = 12
    while k < len(content) and len(parts) < 2:
        n = content[k]
        parts.append(content[k + 1:k + 1 + n].decode("ascii", errors="replace"))
        k += 1 + n
    return Login(
        module_id=content[2:8].hex(":"),
        module_firmware=parts[0] if parts else None,
        bms_name=parts[1] if len(parts) > 1 else None,
    )


def build_login(module_mac: bytes, firmware: str, bms_name: str, wifi_name: str = "network") -> bytes:
    """Login content, as a module sends it (simulator and tests)."""
    out = b"\x00\x00" + module_mac + b"\x00\x01\x80\x01"
    for s in (firmware, bms_name, wifi_name):
        b = s.encode()
        out += bytes([len(b)]) + b
    return out
