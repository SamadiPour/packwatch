"""SQLite storage, rollups, exports and imports."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import time

import pytest

from packwatch.model import DeviceInfo, Event, ProtectionCounters, Severity, Snapshot, Status
from packwatch.protocol import up
from packwatch.simulator import SimBattery, SimBms
from packwatch.storage import export as ex
from packwatch.storage.rollup import integrate, rollup


def sim_series(n: int = 240, step: float = 30.0, device: str = "d1", start: float | None = None) -> list[Snapshot]:
    bat = SimBattery(seed=11, t0=start or time.time() - n * step)
    bms = SimBms(bat)
    out = []
    for _ in range(n):
        bat.step(step)
        s = up.decode_status(bms.status_block(), device)
        s.ts = bat.now()
        out.append(s)
    return out


async def test_sample_roundtrip(db):
    s = sim_series(1)[0]
    s.faults = ["cell under-voltage"]
    s.extra["custom"] = 5
    db.add_sample(s)
    await db.flush()
    back = await db.latest("d1")
    assert back.cells == s.cells and back.temps == s.temps and back.balancing == s.balancing
    assert back.voltage == s.voltage and back.status == s.status and back.faults == ["cell under-voltage"]
    assert back.extra["custom"] == 5 and back.charge_fet is True


async def test_summary_rows_keep_bms_min_max(db):
    s = Snapshot("d1", source="summary", voltage=53.0, extra={"cell_min": 3300, "cell_max": 3310})
    db.add_sample(s)
    await db.flush()
    back = await db.latest("d1")
    assert back.cell_min == 3300 and back.cell_max == 3310 and back.cell_spread == 10


async def test_history_buckets(db):
    for s in sim_series(240):
        db.add_sample(s)
    await db.flush()
    h = await db.history("d1", time.time() - 3 * 3600, time.time(), points=12, fields=["voltage", "soc", "bogus"])
    assert h["fields"] == ["voltage", "soc"]
    assert h["bucket"] == 900 and 7 <= len(h["rows"]) <= 10  # 2 h of data in 15-minute buckets
    r = h["rows"][0]
    # an average of equal readings can be off by a rounding error
    assert r["voltage_min"] - 1e-9 <= r["voltage"] <= r["voltage_max"] + 1e-9
    hc = await db.history("d1", time.time() - 3 * 3600, time.time(), points=12, with_cells=True)
    assert len(hc["rows"][0]["cells"]) == 16


async def test_events_counters_config(db):
    await db.add_event(Event("d1", "protection", "on", Severity.CRITICAL, ts=100))
    await db.add_event(Event("d1", "link", "x", Severity.INFO, ts=200))
    await db.add_event(Event("d2", "alarm", "y", Severity.WARNING, ts=300))
    assert len(await db.events()) == 3
    assert [e["kind"] for e in await db.events(min_severity="warning")] == ["alarm", "protection"]
    assert len(await db.events("d1", kinds=["link"])) == 1
    await db.add_counters("d1", 10, ProtectionCounters({"a": 1}))
    await db.add_counters("d1", 20, ProtectionCounters({"a": 2}))
    rows = await db.counters("d1")
    assert rows[0]["counts"] == {"a": 2} and rows[-1]["counts"] == {"a": 1}
    assert await db.add_config("d1", "settings", {"x": 1}) is True
    assert await db.add_config("d1", "settings", {"x": 1}) is False  # unchanged: not stored
    assert await db.add_config("d1", "settings", {"x": 2}) is True
    latest = await db.latest_config("d1")
    assert latest["settings"]["data"] == {"x": 2}


async def test_device_upsert_and_stats(db):
    await db.upsert_device("d1", "One", "ble", "AA", "up", DeviceInfo(model="M", serial="S"))
    await db.upsert_device("d1", "One", "ble", "AA", "", None)  # keeps model and protocol
    d = (await db.devices())[0]
    assert d["model"] == "M" and d["protocol"] == "up" and d["info"]["serial"] == "S"
    st = await db.stats()
    assert st["devices"] == 1 and st["schema"] == 1


async def test_prune_backup_kv(db, tmp_path):
    old = Snapshot("d1", ts=time.time() - 10 * 86400, voltage=50)
    new = Snapshot("d1", voltage=51)
    db.add_sample(old)
    db.add_sample(new)
    db.add_raw("d1", time.time() - 5 * 86400, "rx", b"\x01")
    await db.flush()
    out = await db.prune(samples_days=7, raw_days=3)
    assert out == {"samples": 1, "raw_frames": 1}
    await db.set_kv("cloud:d1", "readonly")
    assert await db.get_kv("cloud:d1") == "readonly"
    await db.backup(tmp_path / "copy.db")
    c = sqlite3.connect(tmp_path / "copy.db")
    assert c.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 1


def test_integrate_energy():
    pts = [(0, 50.0, 10.0), (1800, 50.0, 10.0), (3600, 50.0, -20.0), (3600 + 7200, 50.0, -20.0)]
    e = integrate(pts, max_gap=4000)
    # 500 W for 0.5 h in; then the average of +500 and -1000 W for 0.5 h out; the 2 h gap is not integrated
    assert e["energy_in_wh"] == pytest.approx(250)
    assert e["energy_out_wh"] == pytest.approx(125)
    flat = integrate([(0, 50.0, 10.0), (3600, 50.0, 10.0)], max_gap=4000)
    assert flat["energy_in_wh"] == pytest.approx(500) and flat["ah_in"] == pytest.approx(10)
    assert integrate([(0, 50.0, 10.0), (5000, 50.0, 10.0)], max_gap=600)["energy_in_wh"] == 0


async def test_rollup_and_daily(db):
    series = sim_series(480, 30.0)
    for s in series:
        db.add_sample(s)
    await db.flush()
    n = await rollup(db, "d1", series[0].ts)
    assert n >= 4
    rows = await db.query("SELECT * FROM rollup_hourly ORDER BY hour")
    assert all(r["v_min"] <= r["v_avg"] <= r["v_max"] for r in rows)
    daily = await db.daily("d1", 3)
    assert daily and daily[-1]["samples"] > 0
    total_in = sum(r["energy_in_wh"] or 0 for r in daily)
    total_out = sum(r["energy_out_wh"] or 0 for r in daily)
    assert total_in > 0 or total_out > 0


async def test_exports_and_import(db, tmp_path):
    series = sim_series(20)
    for s in series:
        db.add_sample(s)
    await db.flush()
    chunks = await ex.export(db, "csv", device_id="d1")
    text = "".join(chunks)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 20 and rows[0]["cell16"] and "temp4" in rows[0]
    jl = "".join(await ex.export(db, "jsonl", device_id="d1")).splitlines()
    assert len(jl) == 20 and json.loads(jl[0])["cells"]
    js = json.loads("".join(await ex.export(db, "json", device_id="d1")))
    assert len(js) == 20
    lp = "".join(await ex.export(db, "influx", device_id="d1")).splitlines()
    assert lp[0].startswith("battery,device=d1 ") and " cell1=" in lp[0].replace(",cell1=", " cell1=")
    path = tmp_path / "out.csv"
    n = await ex.export(db, "csv", device_id="d1", path=path)
    assert n == 20
    n = await ex.import_file(db, path, device_id="copy")
    assert n == 20
    back = await db.samples("copy", 0)
    assert len(back) == 20 and back[0].cells == series[0].cells
    assert back[0].status == series[0].status
    with pytest.raises(ValueError):
        await ex.export(db, "xml")


async def test_event_export(db):
    await db.add_event(Event("d1", "link", "hello, world", ts=1000))
    text = "".join(await ex.export(db, "csv", table="events", start=0))
    assert "hello, world" in text and text.splitlines()[0].startswith("time,")


def test_status_enum_roundtrip():
    s = Snapshot.from_dict({"device_id": "x", "status": "bogus"})
    assert s.status == Status.UNKNOWN
