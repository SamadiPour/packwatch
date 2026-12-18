"""Exports and imports.

Formats: csv (one column per cell and sensor), jsonl, json, parquet (needs pyarrow), influx (InfluxDB
line protocol, for backfilling), sqlite (a consistent copy of the whole database).
Tables: samples, events, counters, daily.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sqlite3
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ..model import Snapshot, Status
from .db import Database

FORMATS = ("csv", "jsonl", "json", "parquet", "influx", "sqlite")
TABLES = ("samples", "events", "counters", "daily")

BASE_COLUMNS = [
    "time", "ts", "device_id", "source", "voltage", "current", "power", "soc", "soh", "remaining_ah", "full_ah",
    "rated_ah", "remaining_wh", "cycles", "status", "cell_min", "cell_min_index", "cell_max", "cell_max_index",
    "cell_avg", "cell_spread",
]
TAIL_COLUMNS = [
    "temp_min", "temp_max", "temp_mos", "temp_ambient", "charge_fet", "discharge_fet", "balancing", "faults",
    "alarms", "fault_bits", "alarm_bits", "protection_bits", "charge_voltage_limit", "charge_current_limit",
    "discharge_voltage_limit", "discharge_current_limit", "total_charge_ah", "total_discharge_ah", "packs",
]


def iso(ts: float, utc: bool = False) -> str:
    d = dt.datetime.fromtimestamp(ts, dt.UTC if utc else None)
    return d.isoformat(timespec="seconds")


def csv_columns(cells: int, temps: int) -> list[str]:
    return (BASE_COLUMNS + [f"cell{i}" for i in range(1, cells + 1)] + [f"temp{i}" for i in range(1, temps + 1)]
            + TAIL_COLUMNS)


def flat(s: Snapshot, cells: int, temps: int, utc: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "time": iso(s.ts, utc), "ts": round(s.ts, 3), "device_id": s.device_id, "source": s.source,
        "voltage": s.voltage, "current": s.current, "power": s.power, "soc": s.soc, "soh": s.soh,
        "remaining_ah": s.remaining_ah, "full_ah": s.full_ah, "rated_ah": s.rated_ah, "remaining_wh": s.remaining_wh,
        "cycles": s.cycles, "status": str(s.status), "cell_min": s.cell_min, "cell_min_index": s.cell_min_index,
        "cell_max": s.cell_max, "cell_max_index": s.cell_max_index, "cell_avg": s.cell_avg,
        "cell_spread": s.cell_spread, "temp_min": s.temp_min, "temp_max": s.temp_max, "temp_mos": s.temp_mos,
        "temp_ambient": s.temp_ambient,
        "charge_fet": None if s.charge_fet is None else int(s.charge_fet),
        "discharge_fet": None if s.discharge_fet is None else int(s.discharge_fet),
        "balancing": ",".join(map(str, s.balancing)), "faults": "; ".join(s.faults), "alarms": "; ".join(s.alarms),
        "fault_bits": None if s.fault_bits is None else f"0x{s.fault_bits:08x}",
        "alarm_bits": None if s.alarm_bits is None else f"0x{s.alarm_bits:08x}",
        "protection_bits": None if s.protection_bits is None else f"0x{s.protection_bits:04x}",
        "charge_voltage_limit": s.charge_voltage_limit, "charge_current_limit": s.charge_current_limit,
        "discharge_voltage_limit": s.discharge_voltage_limit, "discharge_current_limit": s.discharge_current_limit,
        "total_charge_ah": s.total_charge_ah, "total_discharge_ah": s.total_discharge_ah, "packs": s.packs,
    }
    for i in range(cells):
        d[f"cell{i + 1}"] = s.cells[i] if i < len(s.cells) else None
    for i in range(temps):
        d[f"temp{i + 1}"] = s.temps[i] if i < len(s.temps) else None
    return d


def _csv_line(values: list[Any]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(["" if v is None else v for v in values])
    return buf.getvalue()


def samples_csv(rows: Iterable[Snapshot], cells: int, temps: int, utc: bool = False) -> Iterator[str]:
    cols = csv_columns(cells, temps)
    yield _csv_line(cols)
    for s in rows:
        d = flat(s, cells, temps, utc)
        yield _csv_line([d.get(c) for c in cols])


def samples_jsonl(rows: Iterable[Snapshot]) -> Iterator[str]:
    for s in rows:
        yield json.dumps(s.to_dict(), separators=(",", ":"), default=str) + "\n"


def samples_json(rows: Iterable[Snapshot]) -> Iterator[str]:
    yield "["
    first = True
    for s in rows:
        yield ("" if first else ",") + "\n" + json.dumps(s.to_dict(), separators=(",", ":"), default=str)
        first = False
    yield "\n]\n"


def _lp_escape(v: str) -> str:
    return v.replace(",", r"\,").replace(" ", r"\ ").replace("=", r"\=")


def influx_line(s: Snapshot, measurement: str = "battery", cells: bool = True) -> str:
    fields: dict[str, Any] = {}
    for k in ("voltage", "current", "power", "soc", "soh", "remaining_ah", "full_ah", "cell_min", "cell_max",
              "cell_avg", "cell_spread", "temp_min", "temp_max", "temp_mos", "temp_ambient",
              "charge_voltage_limit", "charge_current_limit", "discharge_voltage_limit", "discharge_current_limit",
              "total_charge_ah", "total_discharge_ah"):
        v = s.metric(k)
        if v is not None:
            fields[k] = float(v)
    if s.cycles is not None:
        fields["cycles"] = f"{s.cycles}i"
    for name, v in (("charge_fet", s.charge_fet), ("discharge_fet", s.discharge_fet)):
        if v is not None:
            fields[name] = "true" if v else "false"
    if s.fault_bits is not None:
        fields["fault_bits"] = f"{s.fault_bits}i"
    if s.alarm_bits is not None:
        fields["alarm_bits"] = f"{s.alarm_bits}i"
    if cells:
        for i, mv in enumerate(s.cells, 1):
            fields[f"cell{i}"] = f"{mv}i"
        for i, t in enumerate(s.temps, 1):
            fields[f"temp{i}"] = float(t)
    if not fields:
        return ""
    body = ",".join(f"{k}={v}" for k, v in fields.items())
    return f"{_lp_escape(measurement)},device={_lp_escape(s.device_id)} {body} {int(s.ts * 1e9)}\n"


def samples_influx(rows: Iterable[Snapshot], measurement: str = "battery") -> Iterator[str]:
    for s in rows:
        if line := influx_line(s, measurement):
            yield line


def write_parquet(rows: Iterable[Snapshot], path: str | Path, cells: int, temps: int) -> int:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as e:
        raise RuntimeError("Parquet export needs pyarrow: pip install 'packwatch[parquet]'") from e
    cols = csv_columns(cells, temps)
    writer = None
    n = 0
    batch: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal writer
        if not batch:
            return
        table = pa.Table.from_pylist(batch)
        if writer is None:
            writer = pq.ParquetWriter(str(path), table.schema, compression="zstd")
        writer.write_table(table.cast(writer.schema))
        batch.clear()

    for s in rows:
        d = flat(s, cells, temps, utc=True)
        d["time"] = dt.datetime.fromtimestamp(s.ts, dt.UTC)
        batch.append({c: d.get(c) for c in cols})
        n += 1
        if len(batch) >= 50000:
            flush()
    flush()
    if writer:
        writer.close()
    return n


async def dimensions(db: Database, device_id: str | None, start: float, end: float) -> tuple[int, int]:
    where = "ts>=? AND ts<=?" + (" AND device_id=?" if device_id else "")
    params: tuple = (start, end, device_id) if device_id else (start, end)
    r = await db.query(
        f"SELECT MAX(json_array_length(cells)) AS c, MAX(json_array_length(temps)) AS t FROM samples WHERE {where}",  # noqa: S608
        params)
    return int(r[0]["c"] or 0), int(r[0]["t"] or 0)


def table_rows_csv(rows: list[dict[str, Any]], utc: bool = False) -> Iterator[str]:
    if not rows:
        return
    cols = list(rows[0].keys())
    if "ts" in cols:
        cols = ["time", *cols]
    yield _csv_line(cols)
    for r in rows:
        r = dict(r)
        if "ts" in r:
            r["time"] = iso(r["ts"], utc)
        yield _csv_line([json.dumps(r[c]) if isinstance(r.get(c), dict | list) else r.get(c) for c in cols])


async def export(db: Database, fmt: str, table: str = "samples", device_id: str | None = None,
                 start: float = 0, end: float | None = None, path: str | Path | None = None,
                 utc: bool = False, measurement: str = "battery") -> Iterator[str] | int:
    """For text formats without a path: an iterator of text chunks. With a path: the row count written."""
    import asyncio
    import time

    end = end or time.time() + 1
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}")
    if table not in TABLES:
        raise ValueError(f"table must be one of {', '.join(TABLES)}")
    if fmt == "sqlite":
        if not path:
            raise ValueError("sqlite export needs an output path")
        await db.flush()
        await db.backup(path)
        return (await db.stats())["samples"]
    await db.flush()
    if table == "samples":
        cells, temps = await dimensions(db, device_id, start, end)
        rows: Iterable[Snapshot] = db.iter_samples_sync(device_id, start, end)
        if fmt == "parquet":
            if not path:
                raise ValueError("parquet export needs an output path")
            return await asyncio.to_thread(write_parquet, rows, path, cells, temps)
        chunks = {"csv": lambda: samples_csv(rows, cells, temps, utc), "jsonl": lambda: samples_jsonl(rows),
                  "json": lambda: samples_json(rows), "influx": lambda: samples_influx(rows, measurement)}[fmt]()
    else:
        if table == "events":
            data = list(reversed(await db.events(device_id, start, end, limit=10_000_000)))
        elif table == "counters":
            if not device_id:
                raise ValueError("counters export needs a device")
            data = list(reversed(await db.counters(device_id, limit=10_000_000)))
        else:
            if not device_id:
                raise ValueError("daily export needs a device")
            data = await db.daily(device_id, days=int((end - start) / 86400) + 1)
        if fmt == "csv":
            chunks = table_rows_csv(data, utc)
        elif fmt == "jsonl":
            chunks = (json.dumps(r, default=str) + "\n" for r in data)
        elif fmt == "json":
            chunks = iter([json.dumps(data, default=str, indent=1)])
        else:
            raise ValueError(f"{fmt} export is for samples only")
    if path is None:
        return chunks

    def write() -> int:
        n = 0
        with open(path, "w", newline="", encoding="utf-8") as f:
            for c in chunks:
                f.write(c)
                n += 1
        return n - (1 if fmt == "csv" else 0)

    return await asyncio.to_thread(write)


# ----- import -----

def _num(v: str) -> float | None:
    if v in ("", None):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def snapshot_from_flat(d: dict[str, str]) -> Snapshot:
    cells = [int(float(d[k])) for k in sorted((k for k in d if k.startswith("cell") and k[4:].isdigit()),
                                              key=lambda k: int(k[4:])) if d[k] not in ("", None)]
    temps = [float(d[k]) for k in sorted((k for k in d if k.startswith("temp") and k[4:].isdigit()),
                                         key=lambda k: int(k[4:])) if d[k] not in ("", None)]
    ts = _num(d.get("ts", ""))
    if ts is None and d.get("time"):
        ts = dt.datetime.fromisoformat(d["time"]).timestamp()
    bits = lambda k: int(d[k], 16) if d.get(k) else None  # noqa: E731
    fet = lambda k: None if d.get(k) in ("", None) else d[k] in ("1", "true", "True", "on")  # noqa: E731
    try:
        status = Status(d.get("status") or "unknown")
    except ValueError:
        status = Status.UNKNOWN
    cyc = _num(d.get("cycles", ""))
    return Snapshot(
        device_id=d.get("device_id") or "imported", ts=ts or 0.0, source=d.get("source") or "import",
        voltage=_num(d.get("voltage", "")), current=_num(d.get("current", "")), soc=_num(d.get("soc", "")),
        soh=_num(d.get("soh", "")), remaining_ah=_num(d.get("remaining_ah", "")), full_ah=_num(d.get("full_ah", "")),
        rated_ah=_num(d.get("rated_ah", "")), cycles=int(cyc) if cyc is not None else None, status=status,
        cells=cells, temps=temps, temp_mos=_num(d.get("temp_mos", "")), temp_ambient=_num(d.get("temp_ambient", "")),
        charge_fet=fet("charge_fet"), discharge_fet=fet("discharge_fet"),
        balancing=[int(x) for x in (d.get("balancing") or "").split(",") if x.strip().isdigit()],
        faults=[x.strip() for x in (d.get("faults") or "").split(";") if x.strip()],
        alarms=[x.strip() for x in (d.get("alarms") or "").split(";") if x.strip()],
        fault_bits=bits("fault_bits"), alarm_bits=bits("alarm_bits"), protection_bits=bits("protection_bits"),
        charge_voltage_limit=_num(d.get("charge_voltage_limit", "")),
        charge_current_limit=_num(d.get("charge_current_limit", "")),
        discharge_voltage_limit=_num(d.get("discharge_voltage_limit", "")),
        discharge_current_limit=_num(d.get("discharge_current_limit", "")),
        total_charge_ah=_num(d.get("total_charge_ah", "")), total_discharge_ah=_num(d.get("total_discharge_ah", "")),
    )


async def import_file(db: Database, path: str | Path, device_id: str | None = None) -> int:
    """Import samples from a packwatch CSV or JSONL export (or a JSON array)."""
    import asyncio

    def read() -> list[Snapshot]:
        p = Path(path)
        out = []
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".csv":
            for d in csv.DictReader(io.StringIO(text)):
                out.append(snapshot_from_flat(d))
        elif p.suffix == ".json":
            out = [Snapshot.from_dict(d) for d in json.loads(text)]
        else:
            out = [Snapshot.from_dict(json.loads(line)) for line in text.splitlines() if line.strip()]
        return out

    snaps = await asyncio.to_thread(read)
    for s in snaps:
        if device_id:
            s.device_id = device_id
        db.add_sample(s)
    await db.flush()
    return len(snaps)


def open_readonly(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
