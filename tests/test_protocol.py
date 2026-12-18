"""Frame builders, parsers and decoders (synthetic vectors only)."""

from __future__ import annotations

import pytest

from packwatch.model import Status
from packwatch.protocol import FrameAssembler, classic, decode_any, product_info, up, wifi_frames
from packwatch.protocol.checksum import classic_checksum, crc16_modbus, crc16_x25
from packwatch.simulator import SimBattery, SimBms


def test_checksums_known_vectors():
    assert crc16_modbus(b"123456789") == 0x4B37
    assert crc16_x25(b"123456789") == 0x906E
    assert classic_checksum(bytes([0x03, 0x00])) == 0xFFFD


def test_classic_read_requests():
    assert classic.read_request(0x03) == bytes.fromhex("dda50300fffd77")
    assert classic.read_request(0x04) == bytes.fromhex("dda50400fffc77")
    assert classic.read_request(0xAA) == bytes.fromhex("dda5aa00ff5677")
    with pytest.raises(ValueError):
        classic.read_request(0x10)


def test_up_read_request_reference():
    # The published reference request for the status block.
    assert up.read_request(0x1000) == bytes.fromhex("01781000 10a0 0000 7fb2".replace(" ", ""))
    with pytest.raises(ValueError):
        up.read_request(0x1234)


def test_classic_basic_decode_hand_built():
    data = (
        (5321).to_bytes(2, "big") + (-1234).to_bytes(2, "big", signed=True) + (4500).to_bytes(2, "big")
        + (10000).to_bytes(2, "big") + (7).to_bytes(2, "big") + ((25 << 9) | (3 << 5) | 9).to_bytes(2, "big")
        + (0b101).to_bytes(2, "big") + (0).to_bytes(2, "big") + (1 << 10).to_bytes(2, "big")
        + bytes([0x21, 45, 0b10, 16, 2]) + (2981).to_bytes(2, "big") + (3031).to_bytes(2, "big")
    )
    frame = classic.build_reply(0x03, data)
    r = classic.parse_reply(frame)
    assert r and r.register == 3
    s = classic.decode_basic(r.data, "x")
    assert s.voltage == 53.21 and s.current == -12.34 and s.remaining_ah == 45.0 and s.rated_ah == 100.0
    assert s.cycles == 7 and s.soc == 45.0
    assert s.charge_fet is False and s.discharge_fet is True
    assert s.balancing == [1, 3]
    assert s.faults == ["short circuit"]
    assert s.temps == [25.0, 30.0]
    assert s.extra["production_date"] == "2025-03-09"
    assert s.status == Status.DISCHARGING


def test_classic_parse_rejects_damage():
    frame = bytearray(classic.build_reply(0x04, bytes.fromhex("0d050d06")))
    assert classic.parse_reply(bytes(frame))
    frame[5] ^= 0xFF
    assert classic.parse_reply(bytes(frame)) is None
    assert classic.parse_reply(b"\xdd\x04\x00") is None


def test_up_status_roundtrip_from_simulator():
    bat = SimBattery(seed=2, cells=16)
    bms = SimBms(bat)
    frame = bms.handle(up.read_request(up.STATUS))
    f = up.parse(frame)
    assert f and f.function == up.FC_READ and f.start == up.STATUS
    s = up.decode_status(f.payload, "sim")
    assert len(s.cells) == 16 and len(s.temps) == 4
    assert abs(s.voltage - sum(s.cells) / 1000) < 0.02
    assert s.charge_fet and s.discharge_fet
    assert s.extra["can_protocol"] == "Voltronic"
    assert s.extra["pack_serial"].startswith("SIMULATED")
    assert s.charge_voltage_limit == 58.4


def test_up_status_rejects_garbage():
    with pytest.raises(ValueError):
        up.decode_status(bytes(20))
    bad = bytearray(120)
    bad[66:68] = (200).to_bytes(2, "big")  # 200 cells
    with pytest.raises(ValueError):
        up.decode_status(bytes(bad))


def test_up_capacity_layout():
    p = bytearray(64)
    p[0:2] = (10200).to_bytes(2, "big")
    p[6:8] = (9407).to_bytes(2, "big")
    p[16:20] = (993).to_bytes(4, "big")
    p[20:24] = (588).to_bytes(4, "big")
    p[26:28] = (3100).to_bytes(2, "big")
    p[28:30] = (20).to_bytes(2, "big")
    p[42:44] = (584).to_bytes(2, "big")
    p[50:52] = (16).to_bytes(2, "big")
    c = up.decode_capacity(bytes(p))
    assert c["rated_ah"] == 102.0 and c["soc"] == 94.07
    assert c["total_charge_ah"] == 99.3 and c["total_discharge_ah"] == 58.8
    assert c["ocv_table"][0] == {"mv": 3100, "soc": 20}
    assert c["config_charge_voltage"] == 58.4 and c["cell_count"] == 16


def test_up_summary_decode():
    bms = SimBms(SimBattery(seed=5))
    f = up.parse(bms.summary_frame())
    s = up.decode_summary(f.payload, "sim")
    assert s.source == "summary" and not s.cells
    assert s.cell_min is not None and s.cell_max >= s.cell_min
    assert s.temp_max is not None


def test_product_info_roundtrip():
    assert product_info.REQUEST.hex() == "3b3c00000000000000000100" + f"{crc16_modbus(bytes.fromhex('00000000000000000100')):04x}" + "0d"
    reply = product_info.build_reply("MODEL-X", "FW-1", "SER-123")
    assert product_info.is_frame(reply)
    info = product_info.decode(reply)
    assert info and (info.model, info.firmware, info.serial) == ("MODEL-X", "FW-1", "SER-123")
    empty = product_info.build_reply("", "", "")
    assert product_info.decode(empty) is None


def test_wifi_frames():
    content = b"\x01\x02\x03"
    f = wifi_frames.wrap(content, 7)
    u = wifi_frames.unwrap(f)
    assert u and u.kind == wifi_frames.TYPE_REQUEST and u.content == content and u.serial == 7
    short = wifi_frames.wrap_short(b"\xaa", 3, wifi_frames.TYPE_LOGIN)
    assert wifi_frames.unwrap(short).kind == b"\x01"
    reply = wifi_frames.login_reply(5)
    assert reply.hex() == "7878050100" + "05" + reply[6:8].hex() + "0d0a"
    assert wifi_frames.unwrap(reply) is not None
    assert wifi_frames.to_bytes(wifi_frames.to_text(f)) == f
    bad = bytearray(f)
    bad[6] ^= 1
    assert wifi_frames.unwrap(bytes(bad)) is None


def test_login_parse_drops_wifi_name():
    content = wifi_frames.build_login(bytes.fromhex("020000000009"), "JBD.TEST.01", "JBD-TEST", "my-home-wifi")
    login = wifi_frames.parse_login(content)
    assert login.module_id == "02:00:00:00:00:09"
    assert login.module_firmware == "JBD.TEST.01" and login.bms_name == "JBD-TEST"
    assert "my-home-wifi" not in repr(login)


@pytest.mark.parametrize("chunk", [1, 7, 20, 64])
def test_assembler_reassembles_chunks(chunk):
    bms = SimBms(SimBattery(seed=1))
    frames = [bms.handle(up.read_request(up.STATUS)), bms.handle(classic.read_request(0x04)),
              product_info.build_reply("M", "F", "S"), bms.handle(classic.read_request(0x03))]
    stream = b"\x00\xff\x13" + b"".join(frames) + b"\x99"
    asm, out = FrameAssembler(), []
    for i in range(0, len(stream), chunk):
        out += asm.feed(stream[i:i + chunk])
    assert out == frames
    assert asm.dropped >= 3


def test_assembler_skips_corrupt_frame():
    good = classic.build_reply(0x04, bytes.fromhex("0d050d06"))
    bad = bytearray(good)
    bad[4] ^= 0x55
    out = FrameAssembler().feed(bytes(bad) + good)
    assert out == [good]


def test_decode_any_paths():
    bms = SimBms(SimBattery(seed=1))
    assert decode_any(classic.read_request(3))["read_only"] is True
    assert "snapshot" in decode_any(bms.handle(up.read_request(up.STATUS)))
    assert "capacity" in decode_any(bms.handle(up.read_request(up.CAPACITY)))
    assert "cells_mv" in decode_any(bms.handle(classic.read_request(4)))
    wrapped = wifi_frames.wrap(classic.read_request(3) + b"\x01\x02\x03\x04", 1)
    d = decode_any(wrapped)
    assert d["request_id"] == "01020304" and d["inner"]["type"] == "classic read request"
    assert decode_any(b"\x00\x01\x02")["type"] == "unknown"
