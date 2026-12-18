"""A simulated JBD BMS: answers the same read requests a real board does, with frames built from a
SimBattery. `family="up"` answers UP, classic and product-info frames like a UP16S; `family="classic"`
answers classic frames only. Anything else gets no answer and is recorded in `refused`."""

from __future__ import annotations

import time

from ..protocol import classic, product_info, up
from .battery import SimBattery

SIM_MODEL = "UP16S000-SIM"
SIM_FIRMWARE = "SIM-01.00"
SIM_SERIAL = "SIMULATED-PACK-0001"


def _u16(v: float) -> bytes:
    return (int(round(v)) & 0xFFFF).to_bytes(2, "big")


def _u32(v: float) -> bytes:
    return (int(round(v)) & 0xFFFFFFFF).to_bytes(4, "big")


def _c(t: float) -> bytes:
    return _u16(t * 10 + 500)


def _k(t: float) -> bytes:
    return _u16(t * 10 + 2731)


def _txt(s: str, n: int) -> bytes:
    return s.encode()[:n].ljust(n, b"\x00")


class SimBms:
    def __init__(self, battery: SimBattery | None = None, family: str = "up") -> None:
        self.b = battery or SimBattery()
        self.family = family
        self.refused: list[bytes] = []
        self.requests = 0

    # ----- frames -----

    def status_block(self) -> bytes:
        b = self.b
        cells = b.cell_mv()
        hi, lo = max(cells), min(cells)
        tmax, tmin = max(b.temps), min(b.temps)
        mos = (1 if b.discharge_fet else 0) | (2 if b.charge_fet else 0)
        bal = sum(1 << k for k in b.balancing)
        p = (
            _u16(sum(cells) / 10) + _u16(0) + _u32(b.current * 100 + 300000) + _u16(b.soc * 100)
            + _u16(b.remaining_ah * 100) + _u16(b.capacity_ah * 100) + _u16(b.capacity_ah * 100)
            + _c(b.mos_c) + _c(b.ambient_c) + _u16(b.status()) + _u16(100) + _u32(b.fault) + _u32(b.alarm)
            + _u16(mos) + _u16(0) + _u16(b.cycles)
            + _u16(cells.index(hi) + 1) + _u16(hi) + _u16(cells.index(lo) + 1) + _u16(lo)
            + _u16(sum(cells) / len(cells))
            + _u16(b.temps.index(tmax) + 1) + _c(tmax) + _u16(b.temps.index(tmin) + 1) + _c(tmin)
            + _c(sum(b.temps) / len(b.temps))
            + _u16(584) + _u16(b.charge_limit * 10) + _u16(432) + _u16(b.discharge_limit * 10)
            + _u16(len(cells)) + b"".join(_u16(v) for v in cells)
            + _u16(len(b.temps)) + b"".join(_c(t) for t in b.temps)
            + _u16(0) + _u16(bal) + _u16(0x0301) + _txt(SIM_SERIAL, 30) + _u16(1) + _u16(1) + _u16(0x5AA6)
            + _u16(5) + _u16(2) + bytes(4)
        )
        return p

    def summary_block(self) -> bytes:
        b = self.b
        cells = b.cell_mv()
        hi, lo = max(cells), min(cells)
        mos = (1 if b.charge_fet else 0) | (2 if b.discharge_fet else 0)
        return (
            _u16(sum(cells) / 10) + int(round(b.current * 10)).to_bytes(2, "big", signed=True) + _u16(b.soc)
            + _u16(100) + _k(b.ambient_c) + _u16(hi) + _u16(lo) + _k(max(b.temps)) + _k(min(b.temps))
            + _u16(mos) + _u16(b.remaining_ah * 10) + _u16(b.capacity_ah * 10) + _u16(1) + _u16(1)
            + _u16(b.cycles) + _u32(b.fault) + bytes([0, cells.index(hi) + 1, 0, cells.index(lo) + 1,
                                                       0, b.temps.index(max(b.temps)) + 1,
                                                       0, b.temps.index(min(b.temps)) + 1])
            + _u16(5) + _u16(2) + _u16(0x5AA6) + bytes(16)
        )

    def capacity_block(self) -> bytes:
        b = self.b
        ocv = b"".join(_u16(mv) + _u16(s) for mv, s in ((3100, 20), (3200, 30), (3450, 80), (3550, 90)))
        return (_u16(b.capacity_ah * 100) + _u16(b.capacity_ah * 100) + _u16(b.remaining_ah * 100)
                + _u16(b.soc * 100) + _u16(100) + _u16(b.cycles) + _u16(200) + _u16(80)
                + _u32(b.total_in_ah * 10) + _u32(b.total_out_ah * 10) + _u16(40) + ocv
                + _u16(584) + _u16(1000) + _u16(432) + _u16(1000) + _u16(b.cells) + _u16(150) + _u16(len(b.temps))
                + _u16(300) + _u16(32) + _u16(5) + _u16(0) + bytes(16))

    def pack_block(self) -> bytes:
        return (bytes(4) + _u16(3400) + _u16(30) + _c(5) + _c(10) + _u16(5600) + _u16(500)
                + _txt(SIM_MODEL, 30) + _u16(26) + _u16(1) + _u16(15) + _txt(SIM_SERIAL, 30)
                + _u16(26) + _u16(2) + _u16(1) + _txt("SIMULATED-MAKER", 30)
                + _u16(5) + _u16(3000) + _u16(30) + _u16(0) + _u16(2) + _u16(0) + _u16(0) + _u16(5) + bytes(2))

    def clock_block(self) -> bytes:
        t = time.localtime(self.b.now())
        fields = (t.tm_year - 2000, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec)
        return b"".join(_u16(v) for v in fields) + bytes(4)

    def product_block(self) -> bytes:
        return _u16(0x16) + _u16(13) + _u16(13) + _u16(3) + _u16(2) + _u16(0) + _txt(SIM_MODEL, 16) + _txt("SIM", 16)

    def classic_basic(self) -> bytes:
        b = self.b
        cells = b.cell_mv()
        bal = sum(1 << k for k in b.balancing)
        prot = (1 if b.fault & 1 else 0) | (2 if b.fault & 2 else 0)
        fet = (1 if b.charge_fet else 0) | (2 if b.discharge_fet else 0)
        date = (26 << 9) | (1 << 5) | 15
        return (_u16(sum(cells) / 10) + int(round(b.current * 100)).to_bytes(2, "big", signed=True)
                + _u16(b.remaining_ah * 100) + _u16(b.capacity_ah * 100) + _u16(b.cycles) + _u16(date)
                + _u16(bal & 0xFFFF) + _u16(bal >> 16) + _u16(prot) + bytes([0x10, int(round(b.soc)), fet,
                                                                           len(cells), len(b.temps)])
                + b"".join(_k(t) for t in b.temps))

    def summary_frame(self) -> bytes:
        self.b.step()
        return up.build(up.FC_SUMMARY, 0, 0, self.summary_block())

    # ----- request handling -----

    def handle(self, frame: bytes) -> bytes | None:
        self.requests += 1
        self.b.step()
        if frame == product_info.REQUEST and self.family == "up":
            return product_info.build_reply(SIM_MODEL, SIM_FIRMWARE, SIM_SERIAL)
        if (len(frame) == 7 and frame[:2] == b"\xdd\xa5" and frame[2] in classic.READ_REGISTERS
                and frame == classic.read_request(frame[2])):
            reg = frame[2]
            data = {
                classic.REG_BASIC: self.classic_basic,
                classic.REG_CELLS: lambda: b"".join(_u16(v) for v in self.b.cell_mv()),
                classic.REG_VERSION: lambda: SIM_MODEL.encode(),
                classic.REG_COUNTERS: lambda: b"".join(_u16(v) for v in self.b.counters),
            }[reg]()
            return classic.build_reply(reg, data)
        f = up.parse(frame)
        if f and self.family == "up" and f.function == up.FC_READ and not f.payload:
            block = {up.STATUS: self.status_block, up.CAPACITY: self.capacity_block, up.PACK: self.pack_block,
                     up.CLOCK: self.clock_block, up.PRODUCT: self.product_block,
                     up.PROTECTION: lambda: bytes(208), up.MODULE: lambda: bytes(14)}.get(f.start)
            if block:
                return up.build(up.FC_READ, f.start, f.end, block(), f.address)
        self.refused.append(frame)
        return None
