"""SQLite storage (WAL). All blocking work runs in threads; the async API never blocks the loop.

Why SQLite: one file, no server, safe against power cuts (WAL + journal), fast range queries by
device and time, and every language and tool can read it. Exports (CSV, JSON, Parquet, InfluxDB
line protocol) come from here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from ..model import DeviceInfo, Event, ProtectionCounters, Snapshot
from .schema import HISTORY_FIELDS, MIGRATIONS, SAMPLE_COLUMNS

log = logging.getLogger(__name__)


def _json(v: Any) -> str | None:
    if v is None or v == [] or v == {}:
        return None
    return json.dumps(v, separators=(",", ":"), sort_keys=True, default=str)


def snapshot_row(s: Snapshot) -> tuple:
    b = lambda v: None if v is None else int(bool(v))  # noqa: E731
    return (
        s.device_id, s.ts, s.source, s.voltage, s.current, s.power, s.soc, s.soh, s.remaining_ah, s.full_ah,
        s.cycles, str(s.status), s.cell_min, s.cell_min_index, s.cell_max, s.cell_max_index, s.cell_avg,
        s.cell_spread, s.temp_min, s.temp_max, s.temp_mos, s.temp_ambient, b(s.charge_fet), b(s.discharge_fet),
        s.fault_bits, s.alarm_bits, s.protection_bits, s.charge_voltage_limit, s.charge_current_limit,
        s.discharge_voltage_limit, s.discharge_current_limit, s.total_charge_ah, s.total_discharge_ah,
        _json(s.cells), _json(s.temps), _json(s.balancing),
        _json({**s.extra, **({"faults": s.faults} if s.faults else {}), **({"alarms": s.alarms} if s.alarms else {})}),
    )


def row_snapshot(row: sqlite3.Row) -> Snapshot:
    extra = json.loads(row["extra"]) if row["extra"] else {}
    faults, alarms = extra.pop("faults", []), extra.pop("alarms", [])
    if row["cells"] is None:  # summary rows: keep the BMS's own min/max
        for k, col in (("cell_min", "cell_min"), ("cell_max", "cell_max"), ("cell_min_index", "cell_min_idx"),
                       ("cell_max_index", "cell_max_idx"), ("temp_min", "temp_min"), ("temp_max", "temp_max")):
            if row[col] is not None:
                extra.setdefault(k, row[col])
    fet = lambda v: None if v is None else bool(v)  # noqa: E731
    return Snapshot.from_dict({
        "device_id": row["device_id"], "ts": row["ts"], "source": row["source"] or "",
        "voltage": row["voltage"], "current": row["current"], "soc": row["soc"], "soh": row["soh"],
        "remaining_ah": row["remaining_ah"], "full_ah": row["full_ah"], "cycles": row["cycles"],
        "status": row["status"] or "unknown",
        "cells": json.loads(row["cells"]) if row["cells"] else [],
        "temps": json.loads(row["temps"]) if row["temps"] else [],
        "balancing": json.loads(row["balancing"]) if row["balancing"] else [],
        "temp_mos": row["temp_mos"], "temp_ambient": row["temp_ambient"],
        "charge_fet": fet(row["charge_fet"]), "discharge_fet": fet(row["discharge_fet"]),
        "fault_bits": row["fault_bits"], "alarm_bits": row["alarm_bits"], "protection_bits": row["protection_bits"],
        "faults": faults, "alarms": alarms,
        "charge_voltage_limit": row["charge_v_limit"], "charge_current_limit": row["charge_a_limit"],
        "discharge_voltage_limit": row["discharge_v_limit"], "discharge_current_limit": row["discharge_a_limit"],
        "total_charge_ah": row["total_charge_ah"], "total_discharge_ah": row["total_discharge_ah"],
        "extra": extra,
    })


class Database:
    """Async facade over one SQLite file."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        self._pending: list[tuple] = []
        self._pending_raw: list[tuple] = []
        self._flush_task: asyncio.Task | None = None
        self.flush_seconds = 2.0

    # ----- lifecycle -----

    def open_sync(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA temp_store=MEMORY")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"database schema {version} is newer than this packwatch ({len(MIGRATIONS)})")
        for i in range(version, len(MIGRATIONS)):
            log.info("migrating database to schema %d", i + 1)
            conn.executescript("BEGIN;" + MIGRATIONS[i] + f"; PRAGMA user_version={i + 1}; COMMIT;")
        self._conn = conn

    async def open(self) -> None:
        await asyncio.to_thread(self.open_sync)
        self._flush_task = asyncio.create_task(self._flusher(), name="db-flush")

    async def close(self) -> None:
        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
        await self.flush()
        await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        # Under the lock: closing while another thread runs a statement on the connection crashes sqlite3.
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("database not open")
        return self._conn

    def _run(self, sql: str, params: Sequence | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def _write(self, sql: str, params: Sequence | dict = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur.lastrowid or 0

    async def query(self, sql: str, params: Sequence | dict = ()) -> list[dict[str, Any]]:
        rows = await asyncio.to_thread(self._run, sql, params)
        return [dict(r) for r in rows]

    # ----- samples (batched) -----

    def add_sample(self, s: Snapshot) -> None:
        self._pending.append(snapshot_row(s))

    def add_raw(self, device_id: str, ts: float, direction: str, data: bytes) -> None:
        self._pending_raw.append((device_id, ts, direction, data))

    def _flush_sync(self, rows: list[tuple], raw: list[tuple]) -> None:
        cols = ",".join(SAMPLE_COLUMNS)
        marks = ",".join("?" * len(SAMPLE_COLUMNS))
        with self._lock:
            if rows:
                self.conn.executemany(f"INSERT INTO samples ({cols}) VALUES ({marks})", rows)  # noqa: S608
            if raw:
                self.conn.executemany("INSERT INTO raw_frames (device_id, ts, direction, data) VALUES (?,?,?,?)", raw)
            self.conn.commit()

    async def flush(self) -> None:
        if (not self._pending and not self._pending_raw) or self._conn is None:
            return
        rows, self._pending = self._pending, []
        raw, self._pending_raw = self._pending_raw, []
        await asyncio.to_thread(self._flush_sync, rows, raw)

    async def _flusher(self) -> None:
        while True:
            await asyncio.sleep(self.flush_seconds)
            try:
                await self.flush()
            except Exception:
                log.exception("writing samples failed")

    # ----- other writes -----

    async def upsert_device(self, device_id: str, name: str, transport: str = "", address: str = "",
                            protocol: str = "", info: DeviceInfo | None = None) -> None:
        now = time.time()
        i = info or DeviceInfo()
        await asyncio.to_thread(self._write, """
            INSERT INTO devices (id, name, transport, address, protocol, model, firmware, hardware, serial,
                                 cell_count, temp_count, info, first_seen, last_seen)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name, transport=excluded.transport,
                address=excluded.address,
                protocol=COALESCE(NULLIF(excluded.protocol,''), devices.protocol),
                model=COALESCE(excluded.model, devices.model),
                firmware=COALESCE(excluded.firmware, devices.firmware),
                hardware=COALESCE(excluded.hardware, devices.hardware),
                serial=COALESCE(excluded.serial, devices.serial),
                cell_count=COALESCE(excluded.cell_count, devices.cell_count),
                temp_count=COALESCE(excluded.temp_count, devices.temp_count),
                info=COALESCE(excluded.info, devices.info), last_seen=excluded.last_seen
        """, (device_id, name, transport, address, protocol, i.model, i.firmware, i.hardware, i.serial,
              i.cell_count, i.temp_count, _json(i.to_dict()) if info else None, now, now))

    async def touch_device(self, device_id: str, ts: float) -> None:
        await asyncio.to_thread(self._write, "UPDATE devices SET last_seen=? WHERE id=?", (ts, device_id))

    async def add_event(self, e: Event) -> int:
        return await asyncio.to_thread(
            self._write, "INSERT INTO events (device_id, ts, kind, severity, message, data) VALUES (?,?,?,?,?,?)",
            (e.device_id, e.ts, e.kind, str(e.severity), e.message, _json(e.data)))

    async def add_counters(self, device_id: str, ts: float, c: ProtectionCounters) -> None:
        await asyncio.to_thread(self._write, "INSERT INTO counters (device_id, ts, data) VALUES (?,?,?)",
                                (device_id, ts, _json(c.counts) or "{}"))

    async def add_config(self, device_id: str, kind: str, data: dict[str, Any], ts: float | None = None) -> bool:
        """Store a configuration snapshot only when it differs from the last one. True if stored."""
        text = _json(data) or "{}"
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]

        def work() -> bool:
            with self._lock:
                last = self.conn.execute(
                    "SELECT hash FROM config_history WHERE device_id=? AND kind=? ORDER BY ts DESC LIMIT 1",
                    (device_id, kind)).fetchone()
                if last and last[0] == digest:
                    return False
                self.conn.execute("INSERT INTO config_history (device_id, ts, kind, data, hash) VALUES (?,?,?,?,?)",
                                  (device_id, ts or time.time(), kind, text, digest))
                self.conn.commit()
                return True

        return await asyncio.to_thread(work)

    async def set_kv(self, key: str, value: Any) -> None:
        await asyncio.to_thread(self._write, "INSERT OR REPLACE INTO kv (key, value, ts) VALUES (?,?,?)",
                                (key, json.dumps(value), time.time()))

    async def get_kv(self, key: str, default: Any = None) -> Any:
        rows = await asyncio.to_thread(self._run, "SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0][0]) if rows else default

    async def all_kv(self, prefix: str = "") -> dict[str, Any]:
        rows = await asyncio.to_thread(self._run, "SELECT key, value FROM kv WHERE key LIKE ?", (prefix + "%",))
        return {r[0]: json.loads(r[1]) for r in rows}

    # ----- reads -----

    async def devices(self) -> list[dict[str, Any]]:
        rows = await self.query("SELECT * FROM devices ORDER BY id")
        for r in rows:
            r["info"] = json.loads(r["info"]) if r["info"] else {}
        return rows

    async def latest(self, device_id: str) -> Snapshot | None:
        rows = await asyncio.to_thread(
            self._run, "SELECT * FROM samples WHERE device_id=? ORDER BY ts DESC LIMIT 1", (device_id,))
        return row_snapshot(rows[0]) if rows else None

    async def samples(self, device_id: str, start: float = 0, end: float | None = None,
                      limit: int = 10000) -> list[Snapshot]:
        rows = await asyncio.to_thread(
            self._run, "SELECT * FROM samples WHERE device_id=? AND ts>=? AND ts<=? ORDER BY ts LIMIT ?",
            (device_id, start, end or time.time() + 1, limit))
        return [row_snapshot(r) for r in rows]

    async def history(self, device_id: str, start: float, end: float, points: int = 600,
                      fields: Sequence[str] = ("voltage", "current", "soc", "cell_min", "cell_max"),
                      with_cells: bool = False) -> dict[str, Any]:
        """Bucketed history: avg/min/max per bucket, chosen so there are about `points` buckets.
        Uses hourly rollups for buckets of an hour or more when samples are gone."""
        fields = [f for f in fields if f in HISTORY_FIELDS]
        span = max(end - start, 1)
        bucket = max(1.0, span / max(points, 1))
        for nice in (1, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400):
            if bucket <= nice * 1.01:  # a hair over (clock skew between the caller's from/to) stays in this size
                bucket = float(nice)
                break
        else:
            bucket = float(int(bucket / 86400 + 1) * 86400)
        agg = ", ".join(f"AVG({f}) AS {f}, MIN({f}) AS {f}_min, MAX({f}) AS {f}_max" for f in fields)
        params = {"b": bucket, "d": device_id, "s": start, "e": end}
        sql = (f"SELECT CAST(ts / :b AS INTEGER) * :b AS t, COUNT(*) AS n, MAX(ts) AS last_ts"  # noqa: S608
               f"{', ' + agg if agg else ''} "
               "FROM samples WHERE device_id=:d AND ts>=:s AND ts<=:e GROUP BY 1 ORDER BY 1")
        rows = await self.query(sql, params)
        source = "samples"
        if bucket >= 3600:  # readings pruned by retention: fill the start of the range from hourly rollups
            first = rows[0]["t"] if rows else end
            if first - start > bucket:
                older = await self._history_rollup(device_id, start, first - 1, bucket, fields)
                if older:
                    rows = older + rows
                    source = "hourly+samples" if len(rows) > len(older) else "hourly"
        if with_cells:
            # With a single MAX() aggregate SQLite returns the other columns from that row: the bucket's last reading.
            cells = await self.query(
                "SELECT CAST(ts / :b AS INTEGER) * :b AS t, MAX(ts) AS last_ts, cells, balancing FROM samples "
                "WHERE device_id=:d AND ts>=:s AND ts<=:e AND cells IS NOT NULL GROUP BY 1", params)
            by_t = {c["t"]: c for c in cells}
            for r in rows:
                c = by_t.get(r["t"])
                r["cells"] = json.loads(c["cells"]) if c and c["cells"] else None
                r["balancing"] = json.loads(c["balancing"]) if c and c["balancing"] else None
        return {"bucket": bucket, "source": source, "fields": fields, "rows": rows}

    async def _history_rollup(self, device_id: str, start: float, end: float, bucket: float,
                              fields: Sequence[str]) -> list[dict[str, Any]]:
        mapping = {"voltage": ("v_avg", "v_min", "v_max"), "current": ("i_avg", "i_min", "i_max"),
                   "power": ("p_avg", "p_min", "p_max"), "soc": ("soc_avg", "soc_min", "soc_max"),
                   "cell_min": ("cell_min", "cell_min", "cell_min"), "cell_max": ("cell_max", "cell_max", "cell_max"),
                   "cell_spread": ("spread_avg", "spread_avg", "spread_max"),
                   "temp_max": ("temp_max", "temp_max", "temp_max"), "temp_min": ("temp_min", "temp_min", "temp_min")}
        parts = []
        for f in fields:
            if f in mapping:
                a, lo, hi = mapping[f]
                parts.append(f"AVG({a}) AS {f}, MIN({lo}) AS {f}_min, MAX({hi}) AS {f}_max")
        if not parts:
            return []
        sql = (f"SELECT CAST(hour / :b AS INTEGER) * :b AS t, SUM(n) AS n, MAX(hour) AS last_ts, "  # noqa: S608
               f"{', '.join(parts)} FROM rollup_hourly WHERE device_id=:d AND hour>=:s AND hour<=:e "
               "GROUP BY 1 ORDER BY 1")
        return await self.query(sql, {"b": bucket, "d": device_id, "s": start, "e": end})

    async def events(self, device_id: str | None = None, start: float = 0, end: float | None = None,
                     limit: int = 500, kinds: Sequence[str] = (), min_severity: str = "info") -> list[dict[str, Any]]:
        sev = {"info": 0, "warning": 1, "critical": 2}
        allowed = [s for s, v in sev.items() if v >= sev.get(min_severity, 0)]
        where = ["ts>=?", "ts<=?", f"severity IN ({','.join('?' * len(allowed))})"]
        params: list[Any] = [start, end or time.time() + 1, *allowed]
        if device_id:
            where.append("device_id=?")
            params.append(device_id)
        if kinds:
            where.append(f"kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        rows = await self.query(
            f"SELECT * FROM events WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT ?",  # noqa: S608
            (*params, limit))
        for r in rows:
            r["data"] = json.loads(r["data"]) if r["data"] else {}
        return rows

    async def counters(self, device_id: str, limit: int = 1000) -> list[dict[str, Any]]:
        rows = await self.query("SELECT ts, data FROM counters WHERE device_id=? ORDER BY ts DESC LIMIT ?",
                                (device_id, limit))
        return [{"ts": r["ts"], "counts": json.loads(r["data"])} for r in rows]

    async def config(self, device_id: str, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if kind:
            rows = await self.query("SELECT ts, kind, data FROM config_history WHERE device_id=? AND kind=? "
                                    "ORDER BY ts DESC LIMIT ?", (device_id, kind, limit))
        else:
            rows = await self.query("SELECT ts, kind, data FROM config_history WHERE device_id=? "
                                    "ORDER BY ts DESC LIMIT ?", (device_id, limit))
        return [{"ts": r["ts"], "kind": r["kind"], "data": json.loads(r["data"])} for r in rows]

    async def latest_config(self, device_id: str) -> dict[str, Any]:
        rows = await self.query("""
            SELECT kind, ts, data FROM config_history c WHERE device_id=? AND ts=(
                SELECT MAX(ts) FROM config_history WHERE device_id=c.device_id AND kind=c.kind)""", (device_id,))
        return {r["kind"]: {"ts": r["ts"], "data": json.loads(r["data"])} for r in rows}

    async def raw(self, device_id: str, start: float = 0, limit: int = 1000) -> list[dict[str, Any]]:
        rows = await self.query("SELECT ts, direction, data FROM raw_frames WHERE device_id=? AND ts>=? "
                                "ORDER BY ts DESC LIMIT ?", (device_id, start, limit))
        return [{"ts": r["ts"], "direction": r["direction"], "hex": bytes(r["data"]).hex()} for r in rows]

    async def daily(self, device_id: str, days: int = 30) -> list[dict[str, Any]]:
        since = time.time() - days * 86400
        return await self.query("""
            SELECT date(hour, 'unixepoch', 'localtime') AS day, SUM(n) AS samples,
                   ROUND(SUM(energy_in_wh), 1) AS energy_in_wh, ROUND(SUM(energy_out_wh), 1) AS energy_out_wh,
                   ROUND(SUM(ah_in), 2) AS ah_in, ROUND(SUM(ah_out), 2) AS ah_out,
                   MIN(soc_min) AS soc_min, MAX(soc_max) AS soc_max, MIN(v_min) AS v_min, MAX(v_max) AS v_max,
                   MIN(i_min) AS i_min, MAX(i_max) AS i_max, MIN(cell_min) AS cell_min, MAX(cell_max) AS cell_max,
                   MAX(spread_max) AS spread_max, MIN(temp_min) AS temp_min, MAX(temp_max) AS temp_max,
                   MAX(cycles) AS cycles
            FROM rollup_hourly WHERE device_id=? AND hour>=? GROUP BY day ORDER BY day""", (device_id, since))

    async def stats(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            out: dict[str, Any] = {"path": self.path}
            with self._lock:
                for t in ("devices", "samples", "events", "counters", "config_history", "raw_frames", "rollup_hourly"):
                    out[t] = self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
                r = self.conn.execute("SELECT MIN(ts), MAX(ts) FROM samples").fetchone()
                out["first_sample"], out["last_sample"] = r[0], r[1]
                out["schema"] = self.conn.execute("PRAGMA user_version").fetchone()[0]
                pages = self.conn.execute("PRAGMA page_count").fetchone()[0]
                size = self.conn.execute("PRAGMA page_size").fetchone()[0]
                out["size_bytes"] = pages * size
            return out

        return await asyncio.to_thread(work)

    # ----- maintenance -----

    async def prune(self, samples_days: int = 0, raw_days: int = 0, events_days: int = 0) -> dict[str, int]:
        now = time.time()

        def work() -> dict[str, int]:
            out = {}
            with self._lock:
                for table, days in (("samples", samples_days), ("raw_frames", raw_days), ("events", events_days)):
                    if days > 0:
                        cur = self.conn.execute(f"DELETE FROM {table} WHERE ts < ?",  # noqa: S608
                                                (now - days * 86400,))
                        out[table] = cur.rowcount
                self.conn.commit()
            return out

        return await asyncio.to_thread(work)

    async def vacuum(self) -> None:
        def work() -> None:
            with self._lock:
                self.conn.execute("VACUUM")

        await asyncio.to_thread(work)

    async def backup(self, dest: str | Path) -> None:
        def work() -> None:
            target = sqlite3.connect(str(dest))
            with self._lock:
                self.conn.backup(target)
            target.close()

        await asyncio.to_thread(work)

    def iter_samples_sync(self, device_id: str | None, start: float, end: float,
                          chunk: int = 2000) -> Iterator[Snapshot]:
        """All samples in a range, oldest first, read with a separate connection (for exports)."""
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True) if self.path != ":memory:" else self.conn
        conn.row_factory = sqlite3.Row
        try:
            last_id = 0
            while True:
                if device_id:
                    rows = conn.execute("SELECT * FROM samples WHERE id>? AND device_id=? AND ts>=? AND ts<=? "
                                        "ORDER BY id LIMIT ?", (last_id, device_id, start, end, chunk)).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM samples WHERE id>? AND ts>=? AND ts<=? ORDER BY id LIMIT ?",
                                        (last_id, start, end, chunk)).fetchall()
                if not rows:
                    return
                for r in rows:
                    yield row_snapshot(r)
                last_id = rows[-1]["id"]
        finally:
            if conn is not self._conn:
                conn.close()
