"""packwatch command line."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import logging
import re
import signal
import sys
import time
from importlib import resources
from pathlib import Path
from typing import Any

from .. import __version__
from ..config import Config, ConfigError, Device, find_default, load
from ..model import Snapshot
from . import render as R

log = logging.getLogger("packwatch")


# ---------- helpers ----------

def parse_time(text: str | None, default: float | None = None) -> float | None:
    """ISO date/time, epoch seconds, or relative ('6h', '2d', '30m' ago)."""
    if text is None:
        return default
    t = text.strip()
    if re.fullmatch(r"\d+(\.\d+)?", t) and float(t) > 1e8:
        return float(t)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhdw])", t)
    if m:
        return time.time() - float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)]
    if t in ("now", ""):
        return time.time()
    try:
        return dt.datetime.fromisoformat(t).timestamp()
    except ValueError as e:
        raise SystemExit(f"cannot read time {text!r}: use ISO (2026-01-31 or 2026-01-31T12:00), epoch or 6h/2d") from e


def get_config(path: str | None) -> Config:
    try:
        return load(path or find_default())
    except ConfigError as e:
        raise SystemExit(f"config error: {e}") from e


def setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")


def target_device(args: argparse.Namespace) -> Device:
    if args.ble:
        return Device(id=args.id or "ble", transport="ble", address=args.ble, protocol=args.protocol,
                      min_rssi=args.min_rssi or 0)
    if args.serial:
        return Device(id=args.id or "serial", transport="serial", address=args.serial, protocol=args.protocol,
                      baudrate=args.baud)
    if args.tcp:
        return Device(id=args.id or "tcp", transport="tcp", address=args.tcp, protocol=args.protocol)
    if args.simulator:
        return Device(id=args.id or "simulator", transport="simulator", address="1", protocol=args.protocol)
    raise SystemExit("give a target: --ble ADDRESS, --serial PORT, --tcp HOST:PORT or --simulator")


def add_target(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("target (one of)")
    g.add_argument("--ble", metavar="ADDRESS", help="Bluetooth address (see `packwatch scan`)")
    g.add_argument("--serial", metavar="PORT", help="serial port, e.g. /dev/ttyUSB0")
    g.add_argument("--tcp", metavar="HOST:PORT", help="serial-to-network bridge")
    g.add_argument("--simulator", action="store_true", help="a simulated BMS")
    p.add_argument("--protocol", default="auto", choices=["auto", "up", "classic"])
    p.add_argument("--baud", type=int, default=9600)
    p.add_argument("--min-rssi", type=int, default=0, help="Bluetooth: send nothing below this signal (dBm)")
    p.add_argument("--id", help="name to show")


def emit_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


# ---------- commands ----------

async def cmd_run(args: argparse.Namespace) -> int:
    from ..core.app import App
    cfg = get_config(args.config)
    setup_logging(args.log_level or cfg.general.log_level)
    if not cfg.devices and not cfg.wifi.enabled:
        log.warning("no devices configured and the Wi-Fi server is off: nothing to log (see `packwatch config init`)")
    app = App(cfg)
    await _serve(app)
    return 0


async def _serve(app: Any) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    await app.start()
    if app.web:
        log.info("dashboard: http://%s:%s", app.web.host if app.web.host not in ("0.0.0.0", "") else "localhost",
                 app.web.port)
    try:
        await stop.wait()
    finally:
        log.info("stopping")
        await app.stop()


async def cmd_demo(args: argparse.Namespace) -> int:
    import tempfile

    from ..config import from_dict
    from ..core.app import App
    from ..protocol import up
    from ..simulator import SimBattery, SimBms, SimModule
    from ..storage.rollup import rollup
    setup_logging(args.log_level or "warning")
    data_dir = args.data_dir or tempfile.mkdtemp(prefix="packwatch-demo-")
    cfg = from_dict({
        "general": {"data_dir": data_dir},
        "web": {"listen": f"127.0.0.1:{args.port}"},
        # The relay targets a closed local port: the demo never contacts the vendor cloud.
        "wifi": {"enabled": True, "listen": "127.0.0.1:0", "settle_seconds": 0.5,
                 "cloud_host": "127.0.0.1", "cloud_port": 9},
        "devices": [
            {"id": "garage", "name": "Garage pack (simulated, Bluetooth)", "transport": "simulator",
             "address": str(args.speed), "interval": 2},
            {"id": "shed", "name": "Shed pack (simulated Wi-Fi module)", "transport": "wifi",
             "address": "000001SIMULATED", "interval": 5},
        ],
    })
    app = App(cfg)
    await app.start()
    print(f"backfilling {args.days} day(s) of simulated history ...", flush=True)
    bat = SimBattery(seed=4, t0=time.time() - args.days * 86400)
    bms = SimBms(bat)
    while bat.now() < time.time() - 30:
        bat.step(30)
        s = up.decode_status(bms.status_block(), "garage")
        s.ts = bat.now()
        app.db.add_sample(s)
    await app.db.flush()
    await rollup(app.db, "garage", time.time() - args.days * 86400)
    assert app.module_server is not None
    module = SimModule("127.0.0.1", app.module_server.port, SimBms(SimBattery(seed=9, speed=args.speed)),
                       summary_seconds=20)
    await module.start()
    url = f"http://127.0.0.1:{app.web.port}"
    print(f"packwatch demo: {url}  (data in {data_dir}; Ctrl-C to stop)", flush=True)
    if not args.no_browser:
        import webbrowser
        with contextlib.suppress(Exception):
            webbrowser.open(url)
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):
        asyncio.get_running_loop().add_signal_handler(signal.SIGINT, stop.set)
    try:
        await stop.wait()
    finally:
        await module.stop()
        await app.stop()
    return 0


async def cmd_scan(args: argparse.Namespace) -> int:
    from ..transports.base import LinkError
    from ..transports.ble import scan
    try:
        found = await scan(args.timeout, args.all)
    except LinkError as e:
        print(e, file=sys.stderr)
        return 2
    if args.json:
        emit_json(found)
        return 0
    if not found:
        print("no JBD boards seen" + ("" if args.all else " (try --all)"))
        return 1
    for d in found:
        rssi = d["rssi"]
        sig = R.green(f"{rssi} dBm") if rssi and rssi >= -75 else R.yellow(f"{rssi} dBm")
        print(f"{d['address']:40} {sig:>10}  {d['name'] or R.dim('(no name)')}{'' if d['jbd'] else R.dim('  not JBD')}")
    return 0


async def _open(args: argparse.Namespace):
    from ..core.app import make_link
    from ..drivers import JbdDriver
    from ..transports.base import LinkError
    d = target_device(args)
    link = make_link(d)
    try:
        await link.connect()
    except LinkError as e:
        raise SystemExit(str(e)) from e
    return d, link, JbdDriver(link, d.id, protocol=d.protocol)


async def cmd_read(args: argparse.Namespace) -> int:
    _, link, drv = await _open(args)
    what = {"status", "counters", "info"} if not args.what else set(args.what.split(","))
    if "all" in what:
        what = {"status", "counters", "info", "settings", "totals", "clock"}
    out: dict[str, Any] = {}
    try:
        info = await drv.probe()
        if not drv.capabilities:
            print("the BMS did not answer", file=sys.stderr)
            return 3
        out["protocol"] = drv.protocol
        if "info" in what:
            out["info"] = info.to_dict()
        if "totals" in what or "status" in what:
            await drv.read_totals()
        if "status" in what:
            s = await drv.read_status()
            out["status"] = s.to_dict() if s else None
        if "counters" in what:
            c = await drv.read_counters()
            out["counters"] = c.to_dict() if c else None
        if "settings" in what:
            out["settings"] = await drv.read_settings()
        if "totals" in what:
            out["totals"] = drv.totals or None
        if "clock" in what:
            out["clock"] = await drv.read_clock()
    finally:
        await link.close()
    if args.json:
        emit_json(out)
        return 0
    if "info" in out:
        print("\n".join(R.info_lines(info)))
    if out.get("status"):
        print("\n".join(R.snapshot_lines(Snapshot.from_dict(out["status"]))))
    if out.get("counters"):
        from ..model import ProtectionCounters
        print("\n".join(R.counters_lines(ProtectionCounters(out["counters"]))))
    for key in ("settings", "totals", "clock"):
        if out.get(key):
            print("\n".join(R.dict_lines(key, out[key])))
    return 0


async def cmd_monitor(args: argparse.Namespace) -> int:
    _, link, drv = await _open(args)
    try:
        info = await drv.probe()
        if not drv.capabilities:
            print("the BMS did not answer", file=sys.stderr)
            return 3
        while True:
            s = await drv.read_status()
            if sys.stdout.isatty():
                print("\033[2J\033[H", end="")
            if s:
                print("\n".join(R.snapshot_lines(s, info)))
            else:
                print(R.yellow("no answer"))
            print(R.dim(f"\nevery {args.interval:g} s, Ctrl-C to stop"))
            await asyncio.sleep(args.interval)
    finally:
        await link.close()


async def cmd_wifi(args: argparse.Namespace) -> int:
    """Run the embedded module server without storage: prints logins and readings."""
    from ..core.app import split_hostport
    from ..drivers import JbdDriver
    from ..transports.wifi import CloudMode, CloudSettings, ModuleServer, WifiModuleLink
    setup_logging(args.log_level or "info")
    links: dict[str, tuple[WifiModuleLink, JbdDriver]] = {}

    def show(dev: str, decoded: Any) -> None:
        if isinstance(decoded, Snapshot):
            if args.json:
                print(json.dumps(decoded.to_dict(), default=str), flush=True)
            else:
                print("\n".join(R.snapshot_lines(decoded)), flush=True)

    def resolve(client_id: str, peer: str) -> WifiModuleLink:
        if client_id not in links:
            link = WifiModuleLink(client_id, settle_seconds=5, cloud_mode=CloudMode(args.cloud))
            drv = JbdDriver(link, client_id)
            link.on_unsolicited = lambda f, _d=drv, _c=client_id: show(_c, _d.decode_unsolicited(f))
            link.on_login = lambda login, _p=peer: print(R.green(
                f"module logged in from {_p}: firmware {login.module_firmware}, BMS {login.bms_name}"), flush=True)
            link.on_cloud_event = lambda kind, msg, data: print(R.yellow(f"cloud: {msg} {data}"), flush=True)
            links[client_id] = (link, drv)
        return links[client_id][0]

    def traffic(direction: str, client: str, topic: str, payload: bytes) -> None:
        if args.discover:
            print(R.dim(f"{direction:4} {topic} {payload[:120].decode(errors='replace')}"), flush=True)

    host, port = split_hostport(args.listen, 1883)
    server = ModuleServer(host, port, resolve, cloud=CloudSettings(args.cloud_host, 1883, args.resolver),
                          on_traffic=traffic)
    await server.start()
    print(f"waiting for a JBD Wi-Fi module on {host}:{server.port} (cloud relay: {args.cloud}) ...", flush=True)
    try:
        while True:
            await asyncio.sleep(args.interval)
            for client_id, (link, drv) in links.items():
                if not link.connected:
                    continue
                if not drv.capabilities:
                    info = await drv.probe()
                    print("\n".join(R.info_lines(info)), flush=True)
                s = await drv.read_status()
                show(client_id, s)
    finally:
        await server.close()


def cmd_decode(args: argparse.Namespace) -> int:
    from ..protocol import decode_any, wifi_frames
    items = args.hex or [line for line in sys.stdin.read().split() if line]
    for h in items:
        h = re.sub(r"[^0-9a-fA-F]", "", h)
        try:
            frame = bytes.fromhex(h)
        except ValueError:
            print(f"not hex: {h[:20]}", file=sys.stderr)
            continue
        if frame[:1] in (b"7", b"3", b"0", b"D") and len(frame) % 2 == 0:  # hex text inside hex
            inner = wifi_frames.to_bytes(frame)
            if inner != frame and inner[:2] in (b"\x79\x79", b"\x78\x78"):
                frame = inner
        emit_json(decode_any(frame))
    return 0


async def cmd_export(args: argparse.Namespace) -> int:
    from ..storage import Database
    from ..storage.export import export
    cfg = get_config(args.config)
    db = Database(args.db or cfg.db_path)
    await db.open()
    try:
        start = parse_time(args.since, 0.0) or 0.0
        if args.hours:
            start = time.time() - args.hours * 3600
        end = parse_time(args.until, None)
        result = await export(db, args.format, args.table, args.device, start, end, args.output, utc=args.utc)
        if args.output:
            print(f"wrote {result} row(s) to {args.output}", file=sys.stderr)
        else:
            for chunk in result:  # type: ignore[union-attr]
                sys.stdout.write(chunk)
    except (ValueError, RuntimeError) as e:
        raise SystemExit(str(e)) from e
    finally:
        await db.close()
    return 0


async def cmd_import(args: argparse.Namespace) -> int:
    from ..storage import Database
    from ..storage.export import import_file
    from ..storage.rollup import rollup_all
    cfg = get_config(args.config)
    db = Database(args.db or cfg.db_path)
    await db.open()
    try:
        n = await import_file(db, args.file, args.device)
        await rollup_all(db)
        print(f"imported {n} reading(s)")
    finally:
        await db.close()
    return 0


async def cmd_db(args: argparse.Namespace) -> int:
    from ..storage import Database
    from ..storage.rollup import rollup_all
    cfg = get_config(args.config)
    db = Database(args.db or cfg.db_path)
    await db.open()
    try:
        if args.action == "info":
            st = await db.stats()
            for k in ("first_sample", "last_sample"):
                if st.get(k):
                    st[k] = dt.datetime.fromtimestamp(st[k]).isoformat(timespec="seconds")
            st["size"] = f"{st.pop('size_bytes') / 1e6:.1f} MB"
            for k, v in st.items():
                print(f"{k:16} {v}")
        elif args.action == "prune":
            s = cfg.storage
            print(await db.prune(args.days or s.retention_days, s.raw_retention_days, s.event_retention_days))
        elif args.action == "vacuum":
            await db.vacuum()
            print("done")
        elif args.action == "rollup":
            print(f"{await rollup_all(db)} hour(s) computed")
        elif args.action == "backup":
            if not args.path:
                raise SystemExit("give a destination file")
            await db.backup(args.path)
            print(f"copied to {args.path}")
    finally:
        await db.close()
    return 0


async def cmd_last(args: argparse.Namespace) -> int:
    from ..storage import Database
    cfg = get_config(args.config)
    db = Database(args.db or cfg.db_path)
    await db.open()
    try:
        ids = [args.device] if args.device else [d["id"] for d in await db.devices()]
        for device_id in ids:
            s = await db.latest(device_id)
            if s is None:
                print(f"{device_id}: no readings")
            elif args.json:
                emit_json(s.to_dict())
            else:
                print("\n".join(R.snapshot_lines(s)))
    finally:
        await db.close()
    return 0


async def cmd_events(args: argparse.Namespace) -> int:
    from ..storage import Database
    cfg = get_config(args.config)
    db = Database(args.db or cfg.db_path)
    await db.open()
    try:
        seen = 0
        while True:
            rows = list(reversed(await db.events(args.device, parse_time(args.since, 0.0) or 0.0, None, args.limit,
                                                 min_severity=args.severity)))
            for e in rows:
                if e["id"] <= seen:
                    continue
                seen = e["id"]
                colour = {"critical": R.red, "warning": R.yellow}.get(e["severity"], lambda x: x)
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["ts"]))
                print(f"{stamp} {e['device_id']:12} {colour(e['kind']):10} {e['message']}", flush=True)
            if not args.follow:
                return 0
            await asyncio.sleep(2)
    finally:
        await db.close()


def cmd_config(args: argparse.Namespace) -> int:
    template = resources.files("packwatch.cli").joinpath("example.toml").read_text(encoding="utf-8")
    if args.action == "init":
        dest = Path(args.path or "packwatch.toml")
        if dest.exists() and not args.force:
            raise SystemExit(f"{dest} exists (use --force to overwrite)")
        dest.write_text(template, encoding="utf-8")
        print(f"wrote {dest}")
    elif args.action == "check":
        cfg = get_config(args.path or args.config)
        print(f"ok: {cfg.source or 'defaults'}: {len(cfg.devices)} device(s), database {cfg.db_path}")
    elif args.action == "show":
        cfg = get_config(args.path or args.config)
        import dataclasses
        d = dataclasses.asdict(cfg)
        for k in ("password", "token"):
            _redact(d, k)
        emit_json(d)
    elif args.action == "example":
        print(template)
    return 0


def _redact(d: Any, key: str) -> None:
    if isinstance(d, dict):
        for k, v in d.items():
            if k == key and v:
                d[k] = "***"
            else:
                _redact(v, key)
    elif isinstance(d, list):
        for v in d:
            _redact(v, key)


async def cmd_simulate(args: argparse.Namespace) -> int:
    from ..core.app import split_hostport
    from ..simulator import SimBattery, SimBms, SimModule, SimTcpServer
    bms = SimBms(SimBattery(speed=args.speed), family=args.family)
    if args.kind == "tcp":
        host, port = split_hostport(args.listen, 8899)
        srv = SimTcpServer(host, port, bms)
        await srv.start()
        print(f"simulated {args.family} BMS on tcp://{host}:{srv.port} (try: packwatch read --tcp {host}:{srv.port})",
              flush=True)
        await asyncio.Event().wait()
    host, port = split_hostport(args.server, 1883)
    mod = SimModule(host, port, bms)
    await mod.start()
    print(f"simulated Wi-Fi module connected to {host}:{port}", flush=True)
    await asyncio.Event().wait()
    return 0


# ---------- parser ----------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="packwatch", description="Local, read-only logger for JBD battery BMS boards.")
    p.add_argument("--version", action="version", version=f"packwatch {__version__}")
    p.add_argument("-c", "--config",
                   help="config file (default: ./packwatch.toml, ~/.config/packwatch/, /etc/packwatch/)")
    p.add_argument("--log-level", help="debug, info, warning, error")
    sub = p.add_subparsers(dest="command", metavar="command")

    sub.add_parser("run", help="run the logger (devices, storage, web, MQTT ...)")

    s = sub.add_parser("demo", help="try packwatch with simulated batteries and the dashboard")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--days", type=float, default=2.0, help="days of history to simulate first")
    s.add_argument("--speed", type=float, default=30.0, help="simulated time per real second")
    s.add_argument("--data-dir")
    s.add_argument("--no-browser", action="store_true")

    s = sub.add_parser("scan", help="find JBD boards over Bluetooth")
    s.add_argument("--timeout", type=float, default=10.0)
    s.add_argument("--all", action="store_true", help="list every Bluetooth device")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("read", help="read a BMS once and print it")
    add_target(s)
    s.add_argument("--what", help="comma list: status,counters,info,settings,totals,clock or all")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("monitor", help="live view of one BMS in the terminal")
    add_target(s)
    s.add_argument("--interval", type=float, default=5.0)

    s = sub.add_parser("wifi", help="wait for a JBD Wi-Fi module and print its readings (no storage)")
    s.add_argument("--listen", default="0.0.0.0:1883")
    s.add_argument("--cloud", default="off", choices=["off", "readonly", "mirror"])
    s.add_argument("--cloud-host", default="mqtt.jiabaida.com")
    s.add_argument("--resolver", help="DNS server for the cloud host (when local DNS points it here)")
    s.add_argument("--interval", type=float, default=30.0)
    s.add_argument("--discover", action="store_true", help="print every MQTT message")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("decode", help="decode frames given as hex (arguments or stdin)")
    s.add_argument("hex", nargs="*")

    s = sub.add_parser("export", help="export stored data")
    s.add_argument("--format", default="csv", choices=["csv", "jsonl", "json", "parquet", "influx", "sqlite"])
    s.add_argument("--table", default="samples", choices=["samples", "events", "counters", "daily"])
    s.add_argument("--device")
    s.add_argument("--since", "--from", dest="since", help="start: ISO time, epoch or relative (7d)")
    s.add_argument("--until", "--to", dest="until")
    s.add_argument("--hours", type=float)
    s.add_argument("-o", "--output", help="file (default: stdout; required for parquet and sqlite)")
    s.add_argument("--utc", action="store_true", help="times in UTC instead of local time")
    s.add_argument("--db", help="database file (default: from the config)")

    s = sub.add_parser("import", help="import readings from a packwatch CSV/JSONL export")
    s.add_argument("file")
    s.add_argument("--device", help="store under this device id")
    s.add_argument("--db")

    s = sub.add_parser("db", help="database: info, prune, vacuum, rollup, backup")
    s.add_argument("action", choices=["info", "prune", "vacuum", "rollup", "backup"])
    s.add_argument("path", nargs="?", help="backup destination")
    s.add_argument("--days", type=int, help="prune: keep this many days of readings")
    s.add_argument("--db")

    s = sub.add_parser("last", help="print the last stored reading")
    s.add_argument("--device")
    s.add_argument("--json", action="store_true")
    s.add_argument("--db")

    s = sub.add_parser("events", help="print stored events")
    s.add_argument("--device")
    s.add_argument("--since", help="ISO time, epoch or relative (1d)")
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--severity", default="info", choices=["info", "warning", "critical"])
    s.add_argument("-f", "--follow", action="store_true")
    s.add_argument("--db")

    s = sub.add_parser("config", help="init, check, show or print the example config")
    s.add_argument("action", choices=["init", "check", "show", "example"])
    s.add_argument("path", nargs="?")
    s.add_argument("--force", action="store_true")

    s = sub.add_parser("simulate", help="run a simulated BMS on TCP or a simulated Wi-Fi module")
    s.add_argument("kind", choices=["tcp", "module"])
    s.add_argument("--listen", default="127.0.0.1:8899", help="tcp: address to listen on")
    s.add_argument("--server", default="127.0.0.1:1883", help="module: MQTT server to connect to")
    s.add_argument("--family", default="up", choices=["up", "classic"])
    s.add_argument("--speed", type=float, default=1.0)
    return p


COMMANDS = {
    "run": cmd_run, "demo": cmd_demo, "scan": cmd_scan, "read": cmd_read, "monitor": cmd_monitor,
    "wifi": cmd_wifi, "decode": cmd_decode, "export": cmd_export, "import": cmd_import, "db": cmd_db,
    "last": cmd_last, "events": cmd_events, "config": cmd_config, "simulate": cmd_simulate,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    if args.command not in ("run", "demo", "wifi"):
        setup_logging(args.log_level or "warning")
    fn = COMMANDS[args.command]
    try:
        result = fn(args)
        if asyncio.iscoroutine(result):
            result = asyncio.run(result)
        return result if isinstance(result, int) else 0
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
