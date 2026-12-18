"""The whole application with simulated devices: recording, web API, auth, live stream, MQTT discovery."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

import pytest

from helpers import wait_for
from packwatch.core.app import App
from packwatch.simulator import SimBattery, SimBms, SimModule
from packwatch.simulator.module import SIM_CLIENT_ID


async def http(app: App, path: str, method: str = "GET", body: dict | None = None, token: str | None = None):
    url = f"http://127.0.0.1:{app.web.port}{path}"

    def go():
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    return await asyncio.to_thread(go)


@pytest.fixture
async def app(make_config):
    cfg = make_config(devices=[{"id": "sim", "transport": "simulator", "address": "60", "interval": 0.5}],
                      storage={"raw_retention_days": 1})
    a = App(cfg)
    await a.start()
    await wait_for(lambda: a.runners["sim"].last_snapshot is not None)
    yield a
    await a.stop()


async def test_api_reads(app):
    status, body, _ = await http(app, "/healthz")
    assert status == 200 and json.loads(body)["devices"]["sim"] == "online"
    _, body, _ = await http(app, "/api/v1/devices/sim/now")
    now = json.loads(body)
    assert now["state"] == "online" and len(now["snapshot"]["cells"]) == 16
    await asyncio.sleep(1.2)
    await app.db.flush()
    _, body, _ = await http(app, "/api/v1/devices/sim/history?hours=1&points=20&fields=voltage,soc,cell_spread")
    h = json.loads(body)
    assert h["rows"] and "voltage_max" in h["rows"][0]
    for path in ("/api/v1/overview", "/api/v1/devices", "/api/v1/devices/sim", "/api/v1/events",
                 "/api/v1/devices/sim/counters", "/api/v1/devices/sim/config", "/api/v1/devices/sim/daily",
                 "/api/v1/devices/sim/analytics?hours=1", "/api/v1/devices/sim/raw", "/api/v1/stats",
                 "/api/v1/devices/sim/samples?hours=1", "/api/v1/auth"):
        status, body, _ = await http(app, path)
        assert status == 200, path
        json.loads(body)
    status, _, _ = await http(app, "/api/v1/devices/nope/now")
    assert status == 404
    status, _, _ = await http(app, "/api/v1/devices/sim/cloud")
    assert status == 400  # not a Wi-Fi device


async def test_export_metrics_static(app):
    await asyncio.sleep(1.2)
    status, body, headers = await http(app, "/api/v1/export?format=csv&device=sim&hours=1")
    assert status == 200 and "attachment" in headers["Content-Disposition"]
    assert body.decode().splitlines()[0].startswith("time,ts,device_id")
    status, body, _ = await http(app, "/metrics")
    assert b'packwatch_up{device="sim"} 1' in body and b"packwatch_cell_millivolts" in body
    status, body, headers = await http(app, "/")
    assert status == 200 and "text/html" in headers["Content-Type"]
    status, _, _ = await http(app, "/../../etc/passwd")
    assert status == 200  # falls back to the dashboard, never outside the static folder


async def test_manual_read_on_loopback_without_token(app):
    status, body, _ = await http(app, "/api/v1/devices/sim/read", "POST", {"what": "counters"})
    assert status == 200 and json.loads(body)["result"]["cell under-voltage"] == 2
    status, _, _ = await http(app, "/api/v1/devices/sim/read", "POST", {"what": "write"})
    assert status == 400


async def test_proxied_request_needs_token(app):
    def go():
        req = urllib.request.Request(f"http://127.0.0.1:{app.web.port}/api/v1/devices/sim/read", method="POST",
                                     data=b'{"what":"status"}', headers={"X-Forwarded-For": "192.168.1.50"})
        try:
            return urllib.request.urlopen(req, timeout=10).status
        except urllib.error.HTTPError as e:
            return e.code
    assert await asyncio.to_thread(go) == 401  # behind a reverse proxy, loopback does not mean local


async def test_token_required_when_set(app):
    app.cfg.web.token = "t0ken"
    status, _, _ = await http(app, "/api/v1/devices/sim/read", "POST", {"what": "status"})
    assert status == 401
    status, _, _ = await http(app, "/api/v1/devices/sim/read", "POST", {"what": "status"}, token="wrong")
    assert status == 401
    status, _, _ = await http(app, "/api/v1/devices/sim/read", "POST", {"what": "status"}, token="t0ken")
    assert status == 200
    status, _, _ = await http(app, "/api/v1/devices")  # reads stay open with auth = changes
    assert status == 200
    app.cfg.web.auth = "all"
    status, _, _ = await http(app, "/api/v1/devices")
    assert status == 401


async def test_sse_stream(app):
    reader, writer = await asyncio.open_connection("127.0.0.1", app.web.port)
    writer.write(b"GET /api/v1/stream?device=sim HTTP/1.1\r\nHost: x\r\n\r\n")
    await writer.drain()
    data = b""
    while b"event: snapshot" not in data:
        data += await asyncio.wait_for(reader.read(65536), 5)
    assert b"text/event-stream" in data
    writer.close()


async def test_wifi_device_cloud_toggle(make_config, broker):
    cfg = make_config(wifi={"enabled": True, "listen": "127.0.0.1:0", "settle_seconds": 0.1,
                            "cloud_host": "127.0.0.1", "cloud_port": broker.port},
                      devices=[{"id": "w", "transport": "wifi", "address": "*", "interval": 1}])
    a = App(cfg)
    await a.start()
    module = SimModule("127.0.0.1", a.module_server.port, SimBms(SimBattery(seed=2)), summary_seconds=0.5)
    await module.start()
    try:
        await wait_for(lambda: a.runners["w"].last_snapshot is not None)
        assert a.runners["w"].link.module_id == SIM_CLIENT_ID
        await wait_for(lambda: a.runners["w"].info.module_firmware == "JBD.SIM.01.000")
        status, body, _ = await http(a, "/api/v1/devices/w/cloud", "PUT", {"mode": "readonly"})
        assert status == 200
        await wait_for(lambda: len(broker.clients) == 1)
        assert await a.db.get_kv("cloud:w") == "readonly"
        status, _, _ = await http(a, "/api/v1/devices/w/cloud", "PUT", {"mode": "sometimes"})
        assert status == 400
        await http(a, "/api/v1/devices/w/cloud", "PUT", {"mode": "off"})
        await wait_for(lambda: broker.clients == [])
    finally:
        await module.stop()
        await a.stop()


async def test_wifi_auto_add(make_config):
    cfg = make_config(wifi={"enabled": True, "listen": "127.0.0.1:0", "settle_seconds": 0.1})
    a = App(cfg)
    await a.start()
    module = SimModule("127.0.0.1", a.module_server.port, summary_seconds=0.5)
    await module.start()
    try:
        await wait_for(lambda: any(k.startswith("wifi_") for k in a.runners))
        rid = next(k for k in a.runners if k.startswith("wifi_"))
        await wait_for(lambda: a.runners[rid].state == "online")
    finally:
        await module.stop()
        await a.stop()


async def test_mqtt_sink_with_discovery(make_config, broker):
    cfg = make_config(devices=[{"id": "sim", "transport": "simulator", "address": "60", "interval": 0.5}],
                      mqtt={"enabled": True, "host": "127.0.0.1", "port": broker.port})
    a = App(cfg)
    await a.start()
    try:
        await wait_for(lambda: "packwatch/sim/state" in broker.topics())
        topics = broker.topics()
        assert "packwatch/status" in topics
        assert "homeassistant/sensor/packwatch_sim/voltage/config" in topics
        assert "homeassistant/sensor/packwatch_sim/cell16/config" in topics
        assert "homeassistant/binary_sensor/packwatch_sim/discharge_fet/config" in topics
        cfg_msg = next(p for t, p, _ in broker.published if t.endswith("/soc/config"))
        d = json.loads(cfg_msg)
        assert d["device_class"] == "battery" and d["unique_id"] == "packwatch_sim_soc"
        state = json.loads(next(p for t, p, _ in reversed(broker.published) if t == "packwatch/sim/state"))
        assert state["cell1"] and "energy_in_kwh" in state
        await wait_for(lambda: "homeassistant/sensor/packwatch_sim/counter_cell_under_voltage/config" in broker.topics())
        await a.set_sink_enabled("mqtt", False)
        n = len(broker.topics("packwatch/sim/state"))
        await asyncio.sleep(1.2)
        assert len(broker.topics("packwatch/sim/state")) == n
    finally:
        await a.stop()
