"""Stream links (simulator, TCP, Bluetooth with a fake client) and the JBD driver."""

from __future__ import annotations

import asyncio

import pytest

from packwatch.drivers import JbdDriver
from packwatch.drivers import jbd as jbd_mod
from packwatch.protocol import classic, up
from packwatch.simulator import SimBattery, SimBms, SimLink, SimTcpServer
from packwatch.transports.base import LinkError, reply_matches
from packwatch.transports.ble import BleLink, looks_like_jbd
from packwatch.transports.tcp import TcpLink


def test_reply_matching():
    bms = SimBms()
    assert reply_matches(classic.read_request(4), bms.handle(classic.read_request(4)))
    assert not reply_matches(classic.read_request(3), bms.handle(classic.read_request(4)))
    assert reply_matches(up.read_request(up.STATUS), bms.handle(up.read_request(up.STATUS)))
    assert not reply_matches(up.read_request(up.CAPACITY), bms.handle(up.read_request(up.STATUS)))


@pytest.mark.parametrize("family,expected", [("up", "up"), ("classic", "classic")])
async def test_driver_autodetects(family, expected, monkeypatch):
    link = SimLink(SimBms(SimBattery(seed=7), family=family), latency=0.001)
    await link.connect()
    drv = JbdDriver(link, "d", timeout=0.3)
    info = await drv.probe()
    assert drv.protocol == expected
    assert info.cell_count == 16
    s = await drv.read_status()
    assert s and len(s.cells) == 16 and s.voltage
    assert (await drv.read_counters()).counts["cell under-voltage"] == 2
    if family == "up":
        assert (await drv.read_totals())["total_charge_ah"] > 0
        assert s.total_charge_ah is None  # totals join the next status
        assert (await drv.read_status()).total_charge_ah > 0
        st = await drv.read_settings()
        assert st["pack"]["balance_start_mv"] == 3400 and "protection_raw" in st
        assert "clock" in await drv.read_clock()
    else:
        assert await drv.read_settings() is None


async def test_optional_reads_pause_after_misses(monkeypatch):
    bms = SimBms(family="classic")
    link = SimLink(bms, latency=0.001)
    await link.connect()
    drv = JbdDriver(link, "d", protocol="classic", timeout=0.05)
    for _ in range(jbd_mod.GIVE_UP_AFTER):
        await drv._ask("product_info", __import__("packwatch.protocol.product_info", fromlist=["REQUEST"]).REQUEST)
    assert "product_info" in drv.paused
    before = bms.requests
    assert await drv._ask("product_info", b"\x3b\x3c") is None  # paused: nothing sent
    assert bms.requests == before


async def test_tcp_link_against_simulated_bridge():
    srv = SimTcpServer(bms=SimBms(SimBattery(seed=2)))
    await srv.start()
    link = TcpLink("127.0.0.1", srv.port)
    await link.connect()
    try:
        drv = JbdDriver(link, "tcp")
        await drv.probe()
        assert drv.protocol == "up"
        assert (await drv.read_status()).cells
    finally:
        await link.close()
        await srv.close()


async def test_tcp_link_connect_error():
    link = TcpLink("127.0.0.1", 1, connect_timeout=1)
    with pytest.raises(LinkError):
        await link.connect()


class FakeChar:
    uuid = "0000ff02-0000-1000-8000-00805f9b34fb"


class FakeBleClient:
    """Stands in for bleak's client: answers writes through notifications in 20-byte chunks."""

    def __init__(self, bms: SimBms) -> None:
        self.bms = bms
        self.is_connected = True
        self.services = None
        self.notify = None
        self.writes: list[bytes] = []

    async def start_notify(self, uuid, cb):
        self.notify = cb

    async def stop_notify(self, uuid):
        self.notify = None

    async def write_gatt_char(self, char, data, response=False):
        self.writes.append(bytes(data))
        reply = self.bms.handle(bytes(data))
        if reply:
            async def send():
                await asyncio.sleep(0.005)
                for i in range(0, len(reply), 20):
                    self.notify(None, bytearray(reply[i:i + 20]))
            asyncio.get_running_loop().create_task(send())

    async def disconnect(self):
        self.is_connected = False


async def test_ble_link_with_injected_client():
    pytest.importorskip("bleak")
    fake = FakeBleClient(SimBms(SimBattery(seed=8)))

    async def factory(device, on_disconnect):
        return fake

    link = BleLink("AA:BB:CC:DD:EE:FF", client_factory=factory)
    await link.connect()
    drv = JbdDriver(link, "ble")
    await drv.probe()
    s = await drv.read_status()
    assert s and len(s.cells) == 16
    assert all(w[:2] in (b"\xdd\xa5", b"\x01\x78", b"\x3b\x3c") for w in fake.writes)
    await link.close()
    assert not fake.is_connected


def test_ble_name_matching():
    assert looks_like_jbd("JBD-UP16S000-100A", None)
    assert looks_like_jbd(None, ["0000FF00-0000-1000-8000-00805F9B34FB"])
    assert not looks_like_jbd("Headphones", ["0000180f-0000-1000-8000-00805f9b34fb"])
