"""JBD driver: UP series and classic boards, auto-detected."""

from __future__ import annotations

import logging
import time
from typing import Any

from ..model import DeviceInfo, ProtectionCounters, Snapshot
from ..protocol import classic, product_info, up
from ..transports.base import Link
from .base import BmsDriver, Decoded

log = logging.getLogger(__name__)

TIMEOUTS = {"ble": 5.0, "serial": 2.0, "tcp": 3.0, "wifi": 10.0}
GIVE_UP_AFTER = 3  # optional reads unanswered this often in a row are paused
RETRY_PAUSED = 3600.0


class JbdDriver(BmsDriver):
    family = "jbd"

    def __init__(self, link: Link, device_id: str, protocol: str = "auto", address: int = 1,
                 timeout: float | None = None) -> None:
        super().__init__(link, device_id)
        if protocol not in ("auto", "up", "classic"):
            raise ValueError("protocol must be auto, up or classic")
        self.protocol = protocol
        self.address = address
        self.timeout = timeout or TIMEOUTS.get(link.kind, 5.0)
        self.misses: dict[str, int] = {}
        self.paused: dict[str, float] = {}
        self.totals: dict[str, Any] = {}

    # ----- helpers -----

    async def _ask(self, cap: str, frame: bytes, optional: bool = True) -> bytes | None:
        if optional and cap in self.paused and time.monotonic() - self.paused[cap] < RETRY_PAUSED:
            return None
        reply = await self.link.request(frame, self.timeout)
        if reply is None:
            self.misses[cap] = self.misses.get(cap, 0) + 1
            if optional and self.misses[cap] >= GIVE_UP_AFTER:
                self.paused[cap] = time.monotonic()
                self.capabilities.discard(cap)
                log.info("%s: %s not answered %d times; pausing it", self.device_id, cap, GIVE_UP_AFTER)
            return None
        self.misses[cap] = 0
        self.paused.pop(cap, None)
        self.capabilities.add(cap)
        return reply

    async def _up(self, cap: str, start: int, optional: bool = True) -> bytes | None:
        reply = await self._ask(cap, up.read_request(start, address=self.address), optional)
        f = up.parse(reply) if reply else None
        return f.payload if f and f.payload else None

    async def _classic(self, cap: str, register: int, optional: bool = True) -> bytes | None:
        reply = await self._ask(cap, classic.read_request(register), optional)
        r = classic.parse_reply(reply) if reply else None
        return r.data if r and r.status == 0 else None

    # ----- driver API -----

    async def probe(self) -> DeviceInfo:
        found = DeviceInfo()
        if self.protocol in ("auto", "up"):
            p = await self._up("up_status", up.STATUS, optional=False)
            if p:
                self.protocol = "up"
                try:
                    found = up.info_from_status(up.decode_status(p, self.device_id))
                except ValueError as e:
                    log.warning("%s: status block not understood: %s", self.device_id, e)
        if self.protocol in ("auto", "classic"):
            d = await self._classic("classic_basic", classic.REG_BASIC, optional=False)
            if d:
                self.protocol = "classic"
                found = classic.info_from_basic(classic.decode_basic(d, self.device_id))
        info = await self.read_info() or DeviceInfo()
        if found.firmware:
            info.extra["status_firmware"] = found.firmware
        info.merge(found)  # identity strings from product info win over the status block's numbers
        info.protocols = sorted(({self.protocol} | set(info.protocols)) - {"auto"})
        return info

    async def read_status(self) -> Snapshot | None:
        if self.protocol == "up":
            p = await self._up("up_status", up.STATUS, optional=False)
            if not p:
                return None
            s = up.decode_status(p, self.device_id)
        elif self.protocol == "classic":
            d = await self._classic("classic_basic", classic.REG_BASIC, optional=False)
            if not d:
                return None
            s = classic.decode_basic(d, self.device_id)
            cells = await self._classic("classic_cells", classic.REG_CELLS, optional=False)
            if cells:
                s.cells = classic.decode_cells(cells)
        else:
            await self.probe()
            return None
        if self.totals:
            s.total_charge_ah = self.totals.get("total_charge_ah")
            s.total_discharge_ah = self.totals.get("total_discharge_ah")
        return s

    async def read_counters(self) -> ProtectionCounters | None:
        d = await self._classic("counters", classic.REG_COUNTERS)
        return classic.decode_counters(d) if d else None

    async def read_totals(self) -> dict[str, Any] | None:
        if self.protocol != "up":
            return None
        p = await self._up("up_capacity", up.CAPACITY)
        if not p:
            return None
        try:
            self.totals = up.decode_capacity(p)
        except ValueError:
            return None
        return self.totals

    async def read_info(self) -> DeviceInfo | None:
        info = DeviceInfo()
        if self.protocol in ("up", "auto"):
            reply = await self._ask("product_info", product_info.REQUEST)
            if reply and (pi := product_info.decode(reply)):
                info.merge(pi)
            p = await self._up("up_product", up.PRODUCT)
            if p:
                try:
                    pr = up.decode_product(p)
                    info.merge(pr)
                    info.extra.setdefault("up_firmware", pr.firmware)
                except ValueError:
                    pass
        if self.protocol in ("classic", "auto"):
            d = await self._classic("classic_version", classic.REG_VERSION)
            if d:
                info.merge(classic.decode_version(d))
        return info if any(v not in (None, [], {}) for v in info.to_dict().values()) else None

    async def read_settings(self) -> dict[str, Any] | None:
        """Configuration as far as the board reports it with plain reads. Never written."""
        if self.protocol != "up":
            return None
        out: dict[str, Any] = {}
        p = await self._up("up_pack", up.PACK)
        if p:
            try:
                out["pack"] = up.decode_pack(p)
            except ValueError:
                out["pack_raw"] = p.hex()
        cap = await self.read_totals()
        if cap:
            out["capacity"] = {k: v for k, v in cap.items()
                               if k not in ("remaining_ah", "soc", "total_charge_ah", "total_discharge_ah")}
        prot = await self._up("up_protection", up.PROTECTION)
        if prot:
            out["protection_raw"] = prot.hex()  # layout not public yet; kept raw for comparison over time
        return out or None

    async def read_clock(self) -> dict[str, Any] | None:
        if self.protocol != "up":
            return None
        p = await self._up("up_clock", up.CLOCK)
        try:
            return up.decode_clock(p) if p else None
        except ValueError:
            return None

    def decode_unsolicited(self, frame: bytes) -> Decoded:
        try:
            if frame[:1] == bytes([classic.START]):
                r = classic.parse_reply(frame)
                if not r or r.status:
                    return None
                if r.register == classic.REG_BASIC:
                    return classic.decode_basic(r.data, self.device_id)
                if r.register == classic.REG_COUNTERS:
                    return classic.decode_counters(r.data)
                return None
            if frame[:2] == product_info.MAGIC:
                return product_info.decode(frame)
            f = up.parse(frame)
            if not f or not f.payload:
                return None
            if f.function == up.FC_SUMMARY:
                return up.decode_summary(f.payload, self.device_id)
            if f.function == up.FC_READ and f.start == up.STATUS:
                return up.decode_status(f.payload, self.device_id)
            if f.function == up.FC_READ and f.start == up.CAPACITY:
                self.totals = up.decode_capacity(f.payload)
                return {"totals": self.totals}
        except ValueError as e:
            log.debug("%s: unsolicited frame not understood: %s", self.device_id, e)
        return None
