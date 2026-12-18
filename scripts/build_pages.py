#!/usr/bin/env python3
"""Build the static demo of the packwatch dashboard (GitHub Pages) into site/.

It runs packwatch in-process with two simulated batteries, as `packwatch demo` does: a simulated
Bluetooth pack with weeks of backfilled history and a simulated Wi-Fi module. Then it captures the API
responses the dashboard needs into data/*.json next to a copy of the dashboard, plus a few hundred
consecutive readings per battery that the page replays as its live stream. A
<meta name="packwatch-static"> tag in the copied index.html switches app.js into static mode.

Nothing here contacts the network: the Wi-Fi module server listens on 127.0.0.1, the cloud relay is
off and points at a closed local port, the web server and all outputs (MQTT, InfluxDB, notifiers) stay
off. All data is simulator output.

    python scripts/build_pages.py [--out site] [--days 30] [--wifi-days 7]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))  # run from a checkout without installing

import packwatch  # noqa: E402
from packwatch.config import Wifi, from_dict  # noqa: E402
from packwatch.core import app as app_module  # noqa: E402
from packwatch.core.app import App  # noqa: E402
from packwatch.model import BENIGN_FLAGS, DERIVED, Snapshot  # noqa: E402
from packwatch.protocol import up  # noqa: E402
from packwatch.simulator import SimBattery, SimBms, SimLink, SimModule  # noqa: E402
from packwatch.storage.rollup import rollup  # noqa: E402
from packwatch.web import api  # noqa: E402
from packwatch.web.server import STATIC, Request, Router  # noqa: E402

STEP = 60  # seconds between backfilled readings
LIVE = {"garage": 450, "shed": 180}  # readings to replay: 15 minutes at each device's interval
ANALYTICS_HOURS = (24, 168, 720)  # the Health page's periods
SITE_FILES = ("index.html", "app.js", "app.css", "favicon.svg")
log = logging.getLogger("build_pages")


# ----------------------------------------------------------------- column encoding

def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _rle(values: list[Any]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for i, v in enumerate(values):
        if i == 0 or v != values[i - 1]:
            out.append([i, v])
    return out


def _changes(values: list[Any]) -> int:
    return sum(1 for a, b in zip(values, values[1:], strict=False) if a != b)


def _decimals(values: list[Any]) -> int:
    nums = [v for v in values if v is not None]
    for d in range(5):
        if all(abs(v * 10 ** d - round(v * 10 ** d)) < 1e-6 for v in nums):
            return d
    return 4


def encode_column(values: list[Any]) -> dict[str, Any]:
    """One column of readings, compact: {"r": [[index, value], ...]} for values that seldom change;
    {"d": decimals, "dv": [delta, ...]} (or "dr": run-length deltas) for numbers; {"l": [column, ...]}
    for lists of numbers, one column per position. app.js decodes the same shapes."""
    n = len(values)
    if n < 8 or _changes(values) * 8 < n:
        return {"r": _rle(values)}
    if all(v is None or _num(v) for v in values):
        dec = _decimals(values)
        deltas: list[int | None] = []
        prev = 0
        for v in values:
            if v is None:
                deltas.append(None)
                continue
            x = round(v * 10 ** dec)
            deltas.append(x - prev)
            prev = x
        if _changes(deltas) * 8 < n:
            return {"d": dec, "dr": _rle(deltas)}
        return {"d": dec, "dv": deltas}
    if all(v is None or (isinstance(v, list) and all(_num(x) for x in v)) for v in values):
        width = max(len(v or []) for v in values)
        return {"l": [encode_column([v[j] if v and j < len(v) else None for v in values]) for j in range(width)]}
    return {"r": _rle(values)}


def encode_readings(device_id: str, snaps: list[Snapshot]) -> dict[str, Any]:
    """Readings without their derived values (app.js computes those as the Snapshot class does)."""
    rows = []
    for s in snaps:
        d = s.to_dict()
        for k in (*DERIVED, "device_id"):
            d.pop(k, None)
        extra = d.pop("extra") or {}
        d.update({f"extra.{k}": v for k, v in extra.items()})
        rows.append(d)
    order = [*Snapshot.__dataclass_fields__]
    keys = list(dict.fromkeys(k for r in rows for k in r))
    return {"device": device_id, "n": len(rows), "order": order,
            "cols": {k: encode_column([r.get(k) for r in rows]) for k in keys}}


# ------------------------------------------------------------------ simulation

def morning_timezone(hour: float = 8.5) -> None:
    """The simulated batteries follow the local clock: solar charging by day, a load at night. Pick the
    build's time zone so that the end of the history, which the page replays live, is a sunny morning
    with the battery charging. The page moves all times to the visitor's clock anyway."""
    if not hasattr(time, "tzset"):  # Windows: keep the local zone
        return
    utc = time.gmtime()
    minutes = round(((hour - utc.tm_hour - utc.tm_min / 60 + 12) % 24 - 12) * 60)
    sign = "-" if minutes >= 0 else "+"  # POSIX TZ: zones east of UTC have a negative offset
    os.environ["TZ"] = f"DEMO{sign}{abs(minutes) // 60}:{abs(minutes) % 60:02d}"
    time.tzset()


def reading(bms: SimBms, device_id: str) -> Snapshot:
    """A status reading as the driver makes it, timed by the simulated clock."""
    bat = bms.b
    s = up.decode_status(bms.status_block(), device_id)
    s.ts = bat.now()
    s.total_charge_ah = round(bat.total_in_ah, 1)  # the driver adds the lifetime totals it read
    s.total_discharge_ah = round(bat.total_out_ah, 1)
    return s


async def backfill(app: App, device_id: str, bms: SimBms, until: float) -> int:
    """History through the App itself, so events, alerts and energy totals come out as in real use."""
    n = 0
    while bms.b.now() < until:
        bms.b.step(STEP)
        app.on_snapshot(reading(bms, device_id))
        n += 1
        if n % 2000 == 0:
            await app.db.flush()
            await asyncio.sleep(0)
    await app.db.flush()
    return n


async def settle() -> None:
    """Wait for the tasks the App spawned (event writes), except the database flusher."""
    me = asyncio.current_task()
    while pending := [t for t in asyncio.all_tasks() if t is not me and t.get_name() != "db-flush"]:
        await asyncio.gather(*pending, return_exceptions=True)


async def wait_for_reads(app: App, ids: list[str], timeout: float) -> None:
    """Settings, totals and the clock are first read 5 to 30 s after a device comes online."""
    deadline = time.monotonic() + timeout
    want = {"settings", "totals", "clock", "info"}
    while time.monotonic() < deadline:
        configs = [await app.db.latest_config(i) for i in ids]
        counters = [await app.db.counters(i, 1) for i in ids]
        if all(want <= set(c) for c in configs) and all(counters):
            return
        await asyncio.sleep(0.5)
    log.warning("not every device reported settings, totals, clock and counters within %.0f s", timeout)


# --------------------------------------------------------------------- capture

def ts_keys(data: Any, ref: float, found: set[str] | None = None, key: str = "") -> set[str]:
    """Names of the fields that hold timestamps (epoch seconds near the build time)."""
    found = set() if found is None else found
    if isinstance(data, dict):
        for k, v in data.items():
            ts_keys(v, ref, found, k)
    elif isinstance(data, list):
        for v in data:
            ts_keys(v, ref, found, key)
    elif _num(data) and key and abs(data - ref) < 400 * 86400:
        found.add(key)
    return found


async def build(out: Path, days: int, wifi_days: int) -> dict[str, Any]:
    data_dir = Path(tempfile.mkdtemp(prefix="packwatch-pages-"))
    cfg = from_dict({
        "general": {"data_dir": str(data_dir)},
        "web": {"enabled": False},  # the API is called in-process below
        # The relay is off and targets a closed local port: nothing ever reaches the vendor cloud.
        "wifi": {"enabled": True, "listen": "127.0.0.1:0", "settle_seconds": 0.5, "cloud": "off",
                 "cloud_host": "127.0.0.1", "cloud_port": 9},
        "devices": [
            {"id": "garage", "name": "Garage pack (simulated, Bluetooth)", "transport": "simulator",
             "address": "1", "interval": 2},
            {"id": "shed", "name": "Shed pack (simulated Wi-Fi module)", "transport": "wifi",
             "address": "000001SIMULATED", "interval": 5},
        ],
    })
    t0 = float(int(time.time()))  # whole seconds: backfilled readings sit exactly STEP apart
    garage = SimBms(SimBattery(seed=4, t0=t0 - days * 86400))
    shed = SimBms(SimBattery(seed=9, t0=t0 - wifi_days * 86400, capacity_ah=280, sensors=2, ambient_c=19))

    # The simulated Bluetooth pack carries on from its backfilled history: same battery, same state.
    make_link = app_module.make_link
    app_module.make_link = lambda d: (SimLink(garage, name=d.name) if d.id == "garage"
                                      else make_link(d))
    app = App(cfg)
    clock = time.monotonic()
    try:
        await app.db.open()
        n = await backfill(app, "garage", garage, t0)
        n += await backfill(app, "shed", shed, t0)
        await settle()
        await app.db.set_kv("energy", app.energy)
        await app.db.close()
        print(f"  backfilled {n} readings ({time.monotonic() - clock:.0f} s)", flush=True)

        await app.start()
        assert app.module_server is not None
        module = SimModule("127.0.0.1", app.module_server.port, shed, summary_seconds=20)
        await module.start()
        await wait_for_reads(app, list(app.runners), 90)
        print(f"  devices online, first reads done ({time.monotonic() - clock:.0f} s)", flush=True)
        await asyncio.sleep(2)
        await app.db.flush()
        for device_id in app.runners:
            await rollup(app.db, device_id, t0 - days * 86400)

        router = Router()
        api.register(router, app)

        async def get(path: str, **query: Any) -> Any:
            handler, params, _ = router.match("GET", path)
            resp = await handler(Request("GET", path, {k: str(v) for k, v in query.items()}, {}, b"", params))
            assert isinstance(resp.body, bytes)
            return json.loads(resp.body)

        overview = await get("/api/v1/overview")
        overview["wifi"]["listen"] = Wifi().listen  # the default, not the build's throwaway port
        views = await get("/api/v1/devices")
        for view in (*overview["devices"], *views):
            if view.get("cloud"):
                view["cloud"].pop("host", None)  # the build's closed local port; says nothing about the demo
        ref = max(s.ts for r in app.runners.values() if (s := r.last_snapshot))
        index: dict[str, Any] = {
            "format": 1, "built": ref, "version": packwatch.__version__, "benign_flags": sorted(BENIGN_FLAGS),
            "auth": await get("/api/v1/auth"), "overview": overview, "devices_view": views,
            "stats": await get("/api/v1/stats"), "events": await get("/api/v1/events", limit=100000),
            "devices": {},
        }
        samples: dict[str, Any] = {}
        for device_id, runner in app.runners.items():
            base = f"/api/v1/devices/{device_id}"
            cloud = await get(base + "/cloud") if runner.cfg.transport == "wifi" else None
            if cloud:
                cloud.pop("host", None)
            index["devices"][device_id] = {
                "interval": runner.cfg.status_interval(), "now": await get(base + "/now"),
                "counters": await get(base + "/counters", limit=1000), "config": await get(base + "/config", limit=50),
                "analytics": {str(h): await get(base + "/analytics", hours=h) for h in ANALYTICS_HOURS},
                "cloud": cloud, "samples": f"samples-{device_id}.json", "live": f"live-{device_id}.json",
            }
            samples[device_id] = encode_readings(device_id, await app.db.samples(device_id, 0, None, 10_000_000))
        index["ts_keys"] = sorted(ts_keys(index, ref))

        # Readings to replay as the live stream: the same batteries, a little further on.
        for runner in app.runners.values():
            await runner.stop()
        await module.stop()
        live: dict[str, Any] = {}
        for device_id, bms in (("garage", garage), ("shed", shed)):
            interval = app.runners[device_id].cfg.status_interval()
            snaps = []
            for _ in range(LIVE[device_id]):
                bms.b.step(interval)
                s = reading(bms, device_id)
                app.on_snapshot(s)  # adds the energy counters the server adds
                snaps.append(s)
            live[device_id] = {**encode_readings(device_id, snaps), "interval": interval}
    finally:
        app_module.make_link = make_link
        with contextlib.suppress(Exception):
            await app.stop()
        shutil.rmtree(data_dir, ignore_errors=True)

    write_site(out, index, samples, live)
    return index


# ------------------------------------------------------------------------ site

def repo_url() -> str:
    with (ROOT / "pyproject.toml").open("rb") as f:
        return str(tomllib.load(f)["project"]["urls"]["Homepage"])


def write_site(out: Path, index: dict[str, Any], samples: dict[str, Any], live: dict[str, Any]) -> None:
    if out.exists():
        if any(out.iterdir()) and not (out / "data" / "index.json").exists():
            raise SystemExit(f"{out} is not empty and holds no earlier demo build: not replacing it")
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    for name in SITE_FILES:
        shutil.copy2(STATIC / name, out / name)
    html = (out / "index.html").read_text()
    anchor = '<meta charset="utf-8">'
    for needed in (anchor, 'href="app.css"', 'src="app.js"'):
        if needed not in html:
            raise SystemExit(f"index.html changed: {needed} not found")
    marker = f'<meta name="packwatch-static" content="data/" data-repo="{repo_url()}">'
    html = html.replace(anchor, f"{anchor}\n  {marker}", 1)
    version = int(index["built"])  # Pages caches files for minutes: a new build must not mix with old scripts
    html = html.replace('href="app.css"', f'href="app.css?v={version}"')
    html = html.replace('src="app.js"', f'src="app.js?v={version}"')
    html = html.replace("packwatch: local battery logger dashboard",
                        "packwatch demo: the local battery logger dashboard with simulated batteries")
    (out / "index.html").write_text(html)
    (out / ".nojekyll").write_text("")  # serve the files as they are

    def dump(name: str, data: Any) -> None:
        (out / "data" / name).write_text(json.dumps(data, separators=(",", ":"), default=str))

    dump("index.json", index)
    for device_id, data in samples.items():
        dump(index["devices"][device_id]["samples"], data)
    for device_id, data in live.items():
        dump(index["devices"][device_id]["live"], data)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", type=Path, default=ROOT / "site", help="output directory (default: site/)")
    p.add_argument("--days", type=int, default=30, help="history of the simulated Bluetooth pack (default 30)")
    p.add_argument("--wifi-days", type=int, default=7, help="history of the simulated Wi-Fi pack (default 7)")
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("packwatch.core.app").setLevel(logging.CRITICAL)  # the simulated events, one per line
    morning_timezone()
    started = time.monotonic()
    print(f"building the demo into {args.out} ...", flush=True)
    index = asyncio.run(build(args.out, args.days, args.wifi_days))
    size = sum(f.stat().st_size for f in args.out.rglob("*") if f.is_file())
    print(f"  {len(index['events'])} events, timestamp fields: {', '.join(index['ts_keys'])}")
    print(f"done in {time.monotonic() - started:.0f} s: {size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
