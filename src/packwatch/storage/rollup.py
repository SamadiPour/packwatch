"""Hourly rollups: min/avg/max per hour plus energy in and out.

Energy is integrated from voltage x current between consecutive samples (trapezoid rule); gaps
longer than `max_gap` seconds are not integrated. Rollups stay after raw samples are pruned, so
long-term charts and daily energy survive any sample retention.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time

from .db import Database

MAX_GAP = 600.0


def integrate(points: list[tuple[float, float | None, float | None]], max_gap: float = MAX_GAP) -> dict[str, float]:
    """points: (ts, voltage, current). Returns Wh and Ah in (charging) and out (discharging)."""
    e_in = e_out = ah_in = ah_out = 0.0
    for (t0, v0, i0), (t1, v1, i1) in zip(points, points[1:], strict=False):
        dt = t1 - t0
        if dt <= 0 or dt > max_gap or None in (v0, i0, v1, i1):
            continue
        p = ((v0 * i0) + (v1 * i1)) / 2  # type: ignore[operator]
        a = (i0 + i1) / 2  # type: ignore[operator]
        h = dt / 3600
        if p >= 0:
            e_in += p * h
        else:
            e_out -= p * h
        if a >= 0:
            ah_in += a * h
        else:
            ah_out -= a * h
    return {"energy_in_wh": e_in, "energy_out_wh": e_out, "ah_in": ah_in, "ah_out": ah_out}


def _rollup_sync(db: Database, device_id: str, since: float, until: float) -> int:
    conn: sqlite3.Connection = db.conn
    start_hour = int(since // 3600 * 3600)
    end_hour = int(until // 3600 * 3600)
    done = 0
    for hour in range(start_hour, end_hour + 1, 3600):
        with db._lock:
            rows = conn.execute(
                "SELECT ts, voltage, current, power, soc, cell_min, cell_max, cell_spread, temp_min, temp_max, "
                "temp_mos, cycles FROM samples WHERE device_id=? AND ts>=? AND ts<? ORDER BY ts",
                (device_id, hour - MAX_GAP, hour + 3600)).fetchall()
        inside = [r for r in rows if r[0] >= hour]
        if not inside:
            continue
        prev = [r for r in rows if r[0] < hour][-1:]
        # clip the integration at the hour start: the step from the last earlier sample counts from `hour`
        pts = [(max(r[0], hour), r[1], r[2]) for r in prev + inside]
        energy = integrate(pts)

        def col(i: int, inside: list = inside) -> list[float]:
            return [r[i] for r in inside if r[i] is not None]

        def stats(i: int) -> tuple[float | None, float | None, float | None]:
            v = col(i)
            return (sum(v) / len(v), min(v), max(v)) if v else (None, None, None)

        v, cur, p, soc = stats(1), stats(2), stats(3), stats(4)
        spread = col(7)
        with db._lock:
            conn.execute("""
                INSERT OR REPLACE INTO rollup_hourly (device_id, hour, n, v_avg, v_min, v_max, i_avg, i_min, i_max,
                    p_avg, p_min, p_max, soc_avg, soc_min, soc_max, cell_min, cell_max, spread_avg, spread_max,
                    temp_min, temp_max, temp_mos_max, energy_in_wh, energy_out_wh, ah_in, ah_out, cycles)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                device_id, hour, len(inside), *v, *cur, *p, *soc,
                min(col(5), default=None), max(col(6), default=None),
                sum(spread) / len(spread) if spread else None, max(spread, default=None),
                min(col(8), default=None), max(col(9), default=None), max(col(10), default=None),
                round(energy["energy_in_wh"], 3), round(energy["energy_out_wh"], 3),
                round(energy["ah_in"], 4), round(energy["ah_out"], 4), max(col(11), default=None)))
            conn.commit()
        done += 1
    return done


async def rollup(db: Database, device_id: str, since: float | None = None, until: float | None = None) -> int:
    """(Re)compute hourly rollups from `since` (default: 2 hours ago) to `until` (now)."""
    await db.flush()
    now = time.time()
    return await asyncio.to_thread(_rollup_sync, db, device_id, since if since is not None else now - 7200,
                                   until or now)


async def rollup_all(db: Database, since: float | None = None) -> int:
    devices = await db.query("SELECT DISTINCT device_id FROM samples")
    total = 0
    for d in devices:
        start = since
        if start is None:
            r = await db.query("SELECT MIN(ts) AS t FROM samples WHERE device_id=?", (d["device_id"],))
            start = r[0]["t"] or time.time()
        total += await rollup(db, d["device_id"], start)
    return total
