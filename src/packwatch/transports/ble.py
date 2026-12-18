"""Bluetooth LE link (bleak). Needs `pip install packwatch[ble]`.

JBD boards expose service 0xFF00: notifications on 0xFF01 (BMS to us), writes on 0xFF02.
Only one Bluetooth client can be connected at a time: while packwatch is connected the vendor's
phone app cannot connect (its cloud view, if any, still works).

Home Assistant passes its own BLEDevice and connection helper: give `device=` a BLEDevice and
`client_factory=` a coroutine that returns a connected client (e.g. bleak-retry-connector's
establish_connection).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .base import LinkError, StreamLink

log = logging.getLogger(__name__)

SERVICE_UUID = "0000ff00-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"
NAME_PREFIXES = ("JBD", "SP0", "SP1", "SP2", "SP3", "SP4", "DP0", "DP1", "xiaoxiang", "Overkill")

ClientFactory = Callable[[Any, Callable[[Any], None]], Awaitable[Any]]


def looks_like_jbd(name: str | None, service_uuids: list[str] | None) -> bool:
    if service_uuids and SERVICE_UUID in [u.lower() for u in service_uuids]:
        return True
    if not name:
        return False
    return any(name.startswith(p) for p in NAME_PREFIXES)


async def scan(timeout: float = 10.0, show_all: bool = False) -> list[dict[str, Any]]:
    """Bluetooth devices that look like JBD boards (or all of them), strongest signal first."""
    try:
        from bleak import BleakScanner
    except ImportError as e:
        raise LinkError("Bluetooth needs bleak: pip install 'packwatch[ble]'") from e
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    out = []
    for dev, adv in found.values():
        name = adv.local_name or dev.name
        if show_all or looks_like_jbd(name, adv.service_uuids):
            out.append({"address": dev.address, "name": name, "rssi": adv.rssi,
                        "jbd": looks_like_jbd(name, adv.service_uuids)})
    return sorted(out, key=lambda d: -(d["rssi"] or -999))


class BleLink(StreamLink):
    kind = "ble"

    def __init__(self, address: str | None = None, *, device: Any = None, name: str = "",
                 min_rssi: int | None = None, scan_timeout: float = 15.0,
                 client_factory: ClientFactory | None = None) -> None:
        if not address and device is None:
            raise ValueError("give an address or a BLEDevice")
        super().__init__(name or address or getattr(device, "address", "ble"))
        self.address = address or device.address
        self.device = device
        self.min_rssi = min_rssi
        self.scan_timeout = scan_timeout
        self.client_factory = client_factory
        self.rssi: int | None = None
        self._client: Any = None
        self._write_char: Any = WRITE_UUID

    @property
    def connected(self) -> bool:
        return bool(self._client and self._client.is_connected)

    async def _find_device(self) -> Any:
        from bleak import BleakScanner

        found: dict[str, Any] = {}

        def seen(dev: Any, adv: Any) -> None:
            if dev.address.lower() == self.address.lower():
                found["dev"], self.rssi = dev, adv.rssi

        async with BleakScanner(detection_callback=seen):
            for _ in range(int(self.scan_timeout * 4)):
                if "dev" in found and (self.min_rssi is None or (self.rssi or -999) >= self.min_rssi):
                    return found["dev"]
                await asyncio.sleep(0.25)
        if "dev" in found:
            raise LinkError(f"{self.address}: signal {self.rssi} dBm is below the minimum {self.min_rssi} dBm; "
                            "move closer (nothing was sent)")
        raise LinkError(f"{self.address}: not found in {self.scan_timeout:.0f} s")

    async def connect(self) -> None:
        try:
            from bleak import BleakClient
        except ImportError as e:
            raise LinkError("Bluetooth needs bleak: pip install 'packwatch[ble]'") from e
        try:
            if self.client_factory:
                self._client = await self.client_factory(self.device or self.address, self._on_disconnect)
            else:
                target = self.device or await self._find_device()
                self._client = BleakClient(target, disconnected_callback=self._on_disconnect, timeout=20.0)
                await self._client.connect()
            service = self._client.services.get_service(SERVICE_UUID) if self._client.services else None
            if service is not None:
                self._write_char = service.get_characteristic(WRITE_UUID) or WRITE_UUID
            await self._client.start_notify(NOTIFY_UUID, self._on_notify)
            await asyncio.sleep(0.3)
        except LinkError:
            raise
        except Exception as e:
            await self.close()
            raise LinkError(f"{self.address}: cannot connect: {e}") from e

    def _on_notify(self, _char: Any, data: bytearray) -> None:
        self._on_bytes(bytes(data))

    def _on_disconnect(self, _client: Any) -> None:
        log.info("%s: Bluetooth disconnected", self.name)

    async def _write(self, data: bytes) -> None:
        if not self.connected:
            raise LinkError("not connected")
        await self._client.write_gatt_char(self._write_char, data, response=False)

    async def close(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                if self._client.is_connected:
                    await self._client.stop_notify(NOTIFY_UUID)
            with contextlib.suppress(Exception):
                await self._client.disconnect()
        self._client = None
