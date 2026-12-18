"""Read-only guard.

packwatch never changes a BMS. Every frame on its way to a BMS (over any transport, and every
request relayed from a vendor cloud in read-only mode) passes `check_read_only`, which only lets
known read requests through. There is no code anywhere in packwatch that builds a write frame.
"""

from __future__ import annotations

from . import classic, product_info, up


class ReadOnlyViolation(ValueError):
    """A frame that is not a known read request was about to be sent to a BMS."""


def is_read_request(frame: bytes) -> bool:
    if frame == product_info.REQUEST:
        return True
    # Classic: exactly DD A5 <known register> 00 <checksum> 77.
    if len(frame) == 7 and frame[:2] == bytes([classic.START, classic.READ]):
        return frame[2] in classic.READ_REGISTERS and frame == classic.read_request(frame[2])
    # UP: read functions with an empty payload and a valid CRC.
    f = up.parse(frame)
    if f is not None:
        return f.function in (up.FC_READ, up.FC_SLAVE) and not f.payload and f.start <= f.end
    return False


def check_read_only(frame: bytes) -> bytes:
    if not is_read_request(frame):
        raise ReadOnlyViolation(f"refused to send a frame that is not a known read request: {frame[:12].hex()}")
    return frame
