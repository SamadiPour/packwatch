"""Driver interface: turns a Link into model objects. One driver per BMS family."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..model import DeviceInfo, ProtectionCounters, Snapshot
from ..transports.base import Link

Decoded = Snapshot | DeviceInfo | ProtectionCounters | dict[str, Any] | None


class BmsDriver(ABC):
    family = "generic"

    def __init__(self, link: Link, device_id: str) -> None:
        self.link = link
        self.device_id = device_id
        self.capabilities: set[str] = set()

    @abstractmethod
    async def probe(self) -> DeviceInfo:
        """Find out what the board answers. Called after each (re)connect."""

    @abstractmethod
    async def read_status(self) -> Snapshot | None: ...

    async def read_counters(self) -> ProtectionCounters | None:
        return None

    async def read_totals(self) -> dict[str, Any] | None:
        return None

    async def read_info(self) -> DeviceInfo | None:
        return None

    async def read_settings(self) -> dict[str, Any] | None:
        return None

    async def read_clock(self) -> dict[str, Any] | None:
        return None

    def decode_unsolicited(self, frame: bytes) -> Decoded:
        return None
