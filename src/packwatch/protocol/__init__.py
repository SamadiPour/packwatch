"""Sans-I/O protocol code: frame builders (reads only), parsers and decoders. No sockets, no threads."""

from __future__ import annotations

from typing import Any

from . import classic, product_info, up, wifi_frames
from .assembler import FrameAssembler
from .safety import ReadOnlyViolation, check_read_only, is_read_request

__all__ = [
    "FrameAssembler",
    "ReadOnlyViolation",
    "check_read_only",
    "classic",
    "decode_any",
    "is_read_request",
    "product_info",
    "up",
    "wifi_frames",
]


def decode_any(frame: bytes, device_id: str = "") -> dict[str, Any]:
    """Best-effort decode of any frame packwatch knows, for the `decode` command and diagnostics."""
    out: dict[str, Any] = {"length": len(frame)}
    if frame[:2] in (b"\x79\x79", b"\x78\x78"):
        m = wifi_frames.unwrap(frame)
        if m is None:
            return {**out, "type": "module frame", "error": "bad length or CRC"}
        out.update(type="module frame", kind=m.kind.hex(), serial=m.serial)
        content = m.content
        if m.kind == wifi_frames.TYPE_LOGIN and len(content) > 12:
            login = wifi_frames.parse_login(content)
            out["login"] = {"module_firmware": login.module_firmware, "bms_name": login.bms_name}
            return out
        if m.kind == wifi_frames.TYPE_REQUEST and len(content) > 4:
            out["request_id"] = content[-4:].hex()
            content = content[:-4]
        out["inner"] = decode_any(content, device_id)
        return out
    if frame[:1] == bytes([classic.START]):
        if frame[1:2] == bytes([classic.READ]):
            return {**out, "type": "classic read request", "register": f"0x{frame[2]:02X}",
                    "read_only": is_read_request(frame)}
        r = classic.parse_reply(frame)
        if r is None:
            return {**out, "type": "classic", "error": "bad checksum or length"}
        out.update(type="classic reply", register=f"0x{r.register:02X}", status=r.status)
        if r.register == classic.REG_BASIC:
            out["snapshot"] = classic.decode_basic(r.data, device_id).to_dict()
        elif r.register == classic.REG_CELLS:
            out["cells_mv"] = classic.decode_cells(r.data)
        elif r.register == classic.REG_VERSION:
            out["info"] = classic.decode_version(r.data).to_dict()
        elif r.register == classic.REG_COUNTERS:
            out["counters"] = classic.decode_counters(r.data).to_dict()
        return out
    if frame[:2] == product_info.MAGIC:
        if frame == product_info.REQUEST:
            return {**out, "type": "product info request", "read_only": True}
        info = product_info.decode(frame)
        return {**out, "type": "product info reply", "crc_ok": product_info.is_frame(frame),
                "info": info.to_dict() if info else None}
    f = up.parse(frame)
    if f is None:
        return {**out, "type": "unknown"}
    out.update(type="up", address=f.address, function=f"0x{f.function:02X}",
               start=f"0x{f.start:04X}", end=f"0x{f.end:04X}")
    if not f.payload:
        out["read_only"] = is_read_request(frame)
        return out
    try:
        if f.function == up.FC_SUMMARY:
            out["snapshot"] = up.decode_summary(f.payload, device_id).to_dict()
        elif f.function == up.FC_READ and f.start == up.STATUS:
            out["snapshot"] = up.decode_status(f.payload, device_id).to_dict()
        elif f.function == up.FC_READ and f.start == up.CAPACITY:
            out["capacity"] = up.decode_capacity(f.payload)
        elif f.function == up.FC_READ and f.start == up.PACK:
            out["pack"] = up.decode_pack(f.payload)
        elif f.function == up.FC_READ and f.start == up.CLOCK:
            out["clock"] = up.decode_clock(f.payload)
        elif f.function == up.FC_READ and f.start == up.PRODUCT:
            out["info"] = up.decode_product(f.payload).to_dict()
        else:
            out["payload"] = f.payload.hex()
    except ValueError as e:
        out["error"] = str(e)
    return out
