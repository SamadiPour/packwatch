"""Wi-Fi module: embedded server, simulated module, cloud relay (fake vendor cloud), broker mode."""

from __future__ import annotations

import asyncio

from helpers import wait_for
from packwatch.drivers import JbdDriver
from packwatch.model import Snapshot
from packwatch.protocol import classic, up
from packwatch.protocol import wifi_frames as wf
from packwatch.simulator import SimBattery, SimBms, SimModule
from packwatch.simulator.module import SIM_CLIENT_ID
from packwatch.transports.wifi import CloudMode, CloudSettings, ModuleServer, WifiModuleLink
from packwatch.transports.wifi.broker import BrokerChannel
from packwatch.transports.wifi.mqtt import (
    ConnectInfo,
    build_connect,
    encode_length,
    parse_connect,
    topic_matches,
)


def test_mqtt_codec_helpers():
    assert encode_length(0) == b"\x00"
    assert encode_length(127) == b"\x7f"
    assert encode_length(128) == b"\x80\x01"
    assert encode_length(16383) == b"\xff\x7f"
    info = ConnectInfo(4, "client-1", 60, True, b"alice", b"s3cret", "will/topic", b"bye", 0, True)
    parsed = parse_connect(build_connect(info)[2:])
    assert parsed.client_id == "client-1" and parsed.username == b"alice" and parsed.password == b"s3cret"
    assert parsed.will_topic == "will/topic" and parsed.will_retain
    assert "s3cret" not in repr(parsed) and "alice" not in repr(parsed)
    assert topic_matches("/bms_wifi/+/device/#", "/bms_wifi/abc/device/login")
    assert not topic_matches("/bms_wifi/+/device/#", "/bms_wifi/abc/plat/passthrough")


async def start_server(link: WifiModuleLink, cloud: CloudSettings | None = None) -> ModuleServer:
    server = ModuleServer("127.0.0.1", 0, lambda cid, peer: link if cid == link.module_id else None, cloud=cloud)
    await server.start()
    return server


async def test_module_login_and_reads():
    link = WifiModuleLink(SIM_CLIENT_ID, settle_seconds=0.1)
    unsolicited: list[bytes] = []
    link.on_unsolicited = unsolicited.append
    logins = []
    link.on_login = logins.append
    server = await start_server(link)
    module = SimModule("127.0.0.1", server.port, SimBms(SimBattery(seed=3)), summary_seconds=0.3)
    await module.start()
    try:
        await wait_for(lambda: link.connected)
        assert module.logged_in.is_set()
        assert logins and logins[0].bms_name.startswith("JBD-")
        drv = JbdDriver(link, "wifi")
        info = await drv.probe()
        assert drv.protocol == "up" and info.serial.startswith("SIMULATED")
        s = await drv.read_status()
        assert isinstance(s, Snapshot) and len(s.cells) == 16
        c = await drv.read_counters()
        assert c and "cell under-voltage" in c.counts
        await wait_for(lambda: any(up.parse(f) and up.parse(f).function == up.FC_SUMMARY for f in unsolicited))
    finally:
        await module.stop()
        await server.close()


async def test_unknown_module_refused():
    link = WifiModuleLink("someone-else", settle_seconds=0.1)
    server = await start_server(link)
    module = SimModule("127.0.0.1", server.port)
    try:
        try:
            await module.start()
            raised = False
        except Exception:
            raised = True
        assert raised  # CONNACK "identifier rejected"
    finally:
        await module.stop()
        await server.close()


async def test_reply_tagged_with_wrong_frame_is_not_taken():
    """The module tags the BMS's next answer with the latest request id; a summary that comes back as the
    'reply' must not be returned as the answer to a status request."""
    link = WifiModuleLink("m1", settle_seconds=0)
    sent = []

    async def publish(suffix, payload):
        sent.append((suffix, payload))

    link.attach(publish)
    await link.on_uplink("device/login", wf.to_text(wf.wrap_short(wf.build_login(b"\x02" * 6, "f", "b"), 1,
                                                                    wf.TYPE_LOGIN)))
    got = []
    link.on_unsolicited = got.append
    bms = SimBms(SimBattery(seed=1))

    async def respond():
        await wait_for(lambda: any(s == "plat/passthrough" for s, _ in sent))
        req = wf.unwrap(wf.to_bytes(sent[-1][1]))
        rid = req.content[-4:]
        summary = bms.summary_frame()
        await link.on_uplink("plat/passthrough/reply", wf.to_text(wf.wrap(summary + rid, 2)))
        real = bms.handle(req.content[:-4])
        await link.on_uplink("plat/passthrough/reply", wf.to_text(wf.wrap(real + rid, 3)))

    task = asyncio.create_task(respond())
    reply = await link.request(up.read_request(up.STATUS), timeout=5)
    await task
    assert up.parse(reply).start == up.STATUS
    assert got and up.parse(got[0]).function == up.FC_SUMMARY


async def test_cloud_relay_readonly(broker):
    """Module -> packwatch -> fake cloud. In readonly mode the cloud's reads reach the BMS and its answers go
    back to the cloud; writes and portal commands are dropped; packwatch's own requests stay local."""
    async def cloud(b, topic, payload):  # the fake cloud answers logins, as the vendor's does
        if topic.endswith("/device/login"):
            await b.send(topic + "/reply", wf.to_text(wf.login_reply(1)))

    broker.on_publish = cloud
    link = WifiModuleLink(SIM_CLIENT_ID, settle_seconds=0.1, cloud_mode=CloudMode.READONLY)
    events = []
    link.on_cloud_event = lambda kind, msg, data: events.append(msg)
    server = await start_server(link, CloudSettings("127.0.0.1", broker.port))
    bms = SimBms(SimBattery(seed=4))
    module = SimModule("127.0.0.1", server.port, bms, summary_seconds=0.3)
    await module.start()
    prefix = f"/bms_wifi/{SIM_CLIENT_ID}/"
    try:
        await wait_for(lambda: len(broker.clients) == 1 and broker.clients[0].subs)
        cloud_client = broker.clients[0]
        assert cloud_client.info.client_id == SIM_CLIENT_ID
        assert cloud_client.info.username == b"module" and cloud_client.info.password == b"module-secret"
        assert prefix + "plat/passthrough" in cloud_client.subs
        await wait_for(lambda: link.connected)
        # the module's own messages reach the cloud
        await wait_for(lambda: prefix + "device/passthrough" in broker.topics())
        # the cloud answers the login (relay forwards it), and asks for a read
        rid = b"\xc1\x0d\x00\x01"
        await broker.send(prefix + "plat/passthrough", wf.to_text(wf.wrap(classic.read_request(4) + rid, 9)))
        await wait_for(lambda: any(t == prefix + "plat/passthrough/reply" and wf.unwrap(wf.to_bytes(p)).content[-4:] == rid
                                   for t, p, _ in broker.published))
        # a write from the cloud is dropped, a portal command too
        before = bms.requests
        write = bytes.fromhex("01792902290400 06114a42440000".replace(" ", ""))
        await broker.send(prefix + "plat/passthrough", wf.to_text(wf.wrap(write + b"\x00\x00\x00\x02", 10)))
        await broker.send(prefix + "plat/cmd", wf.to_text(wf.wrap(b"\x01\x02", 11, b"\x9a\x01")))
        await wait_for(lambda: len(events) >= 2)
        assert bms.requests == before
        assert not any(s == "plat/cmd" for s, _ in module.received)
        # packwatch's own request: answered locally, never forwarded to the cloud
        drv = JbdDriver(link, "w")
        n_before = len(broker.topics(prefix + "plat/passthrough/reply"))
        await drv.probe()
        assert await drv.read_status() is not None
        await asyncio.sleep(0.2)
        assert len(broker.topics(prefix + "plat/passthrough/reply")) == n_before
        assert link.cloud_stats["dropped"] == 2
    finally:
        await module.stop()
        await server.close()


async def test_cloud_mode_off_never_connects(broker):
    link = WifiModuleLink(SIM_CLIENT_ID, settle_seconds=0.1, cloud_mode=CloudMode.OFF)
    server = await start_server(link, CloudSettings("127.0.0.1", broker.port))
    module = SimModule("127.0.0.1", server.port)
    await module.start()
    try:
        await wait_for(lambda: link.connected)
        await asyncio.sleep(0.3)
        assert broker.clients == [] and broker.published == []
        link.set_cloud_mode("readonly")  # switch on at runtime
        await wait_for(lambda: len(broker.clients) == 1)
        link.set_cloud_mode("off")
        await wait_for(lambda: broker.clients == [])
    finally:
        await module.stop()
        await server.close()


async def test_cloud_loop_detected():
    """If the vendor host resolves to our own server (local DNS override), the relay must not connect to itself."""
    link = WifiModuleLink(SIM_CLIENT_ID, settle_seconds=0.1, cloud_mode=CloudMode.READONLY)
    server = ModuleServer("127.0.0.1", 0, lambda cid, peer: link)
    await server.start()
    server.cloud = CloudSettings("127.0.0.1", server.port)
    module = SimModule("127.0.0.1", server.port)
    await module.start()
    try:
        await wait_for(lambda: server.relay_state(SIM_CLIENT_ID) is not None
                       and server.relay_state(SIM_CLIENT_ID)["state"] == "error")
        assert "resolves only to this machine" in server.relay_state(SIM_CLIENT_ID)["error"]
        assert len(server.sessions) == 1
    finally:
        await module.stop()
        await server.close()


async def test_broker_mode(broker):
    links = {}

    def resolve(mid, peer):
        links.setdefault(mid, WifiModuleLink(mid, settle_seconds=0.1))
        return links[mid]

    channel = BrokerChannel("127.0.0.1", broker.port, resolve)
    await channel.start()
    module = SimModule("127.0.0.1", broker.port, summary_seconds=0.3)
    await wait_for(lambda: channel.state == "connected")
    await module.start()
    try:
        await wait_for(lambda: SIM_CLIENT_ID in links and links[SIM_CLIENT_ID].connected)
        drv = JbdDriver(links[SIM_CLIENT_ID], "b")
        await drv.probe()
        assert (await drv.read_status()).cells
    finally:
        await module.stop()
        await channel.close()
