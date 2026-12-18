"""REST API v1. All reads are GET; the few changes (manual read, cloud relay mode, sink on/off) are
POST/PUT and need the web token unless the server listens on loopback only. Nothing in this API
can write to a BMS."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from ..core.analytics import analyse
from ..model import Event, ProtectionCounters, Snapshot
from ..protocol.tables import CLASSIC_PROTECTION_BITS, UP_ALARM_BITS, UP_FAULT_BITS
from ..sinks import prometheus
from ..storage import export as ex
from ..storage.schema import HISTORY_FIELDS
from .server import HttpError, Request, Response, Router, json_response

if TYPE_CHECKING:
    from ..core.app import App


def _range(req: Request, default_hours: float = 24) -> tuple[float, float]:
    now = time.time()
    end = req.arg("to", now, float)
    start = req.arg("from", None, float)
    if start is None:
        start = end - req.arg("hours", default_hours, float) * 3600
    if start >= end:
        raise HttpError(400, "from must be before to")
    return start, end


def register(r: Router, app: App) -> None:
    def runner(req: Request):
        d = app.runners.get(req.params["id"])
        if d is None:
            raise HttpError(404, f"no device {req.params['id']!r}")
        return d

    async def healthz(req: Request) -> Response:
        return json_response({"ok": True, "devices": {k: v.state for k, v in app.runners.items()}})

    async def overview(req: Request) -> Response:
        return json_response(app.overview())

    async def auth(req: Request) -> Response:
        w = app.cfg.web
        srv = app.web
        return json_response({"auth": w.auth, "token_set": bool(w.token),
                              "changes_allowed": srv._authorized(req, True) if srv else False})

    async def devices(req: Request) -> Response:
        rows = {d["id"]: d for d in await app.db.devices()}
        out = []
        for device_id in app.runners:
            view = app.device_view(device_id)
            view["stored"] = rows.get(device_id)
            out.append(view)
        return json_response(out)

    async def device(req: Request) -> Response:
        d = runner(req)
        view = app.device_view(d.id)
        view["stored"] = next((x for x in await app.db.devices() if x["id"] == d.id), None)
        return json_response(view)

    async def now(req: Request) -> Response:
        d = runner(req)
        s = d.last_snapshot or await app.db.latest(d.id)
        if s is None:
            return json_response({"device": d.id, "snapshot": None, "state": d.state})
        return json_response({
            "device": d.id, "state": d.state, "snapshot": s.to_dict(),
            "age": round(time.time() - s.ts, 1),
            "tables": {"faults": UP_FAULT_BITS, "alarms": UP_ALARM_BITS, "protection": CLASSIC_PROTECTION_BITS},
        })

    async def history(req: Request) -> Response:
        d = runner(req)
        start, end = _range(req)
        fields = [f for f in req.arg("fields", "voltage,current,power,soc,cell_min,cell_max,cell_spread,temp_max,"
                                                "temp_mos").split(",") if f in HISTORY_FIELDS]
        points = max(10, min(req.arg("points", 600, int), 5000))
        data = await app.db.history(d.id, start, end, points, fields, with_cells=req.arg("cells", "0") == "1")
        return json_response({"device": d.id, "from": start, "to": end, **data})

    async def samples(req: Request) -> Response:
        d = runner(req)
        start, end = _range(req, 1)
        rows = await app.db.samples(d.id, start, end, min(req.arg("limit", 2000, int), 20000))
        return json_response([s.to_dict() for s in rows])

    async def events(req: Request) -> Response:
        device_id = req.params.get("id") or req.arg("device")
        if req.params.get("id"):
            runner(req)
        start = req.arg("from", 0, float)
        kinds = [k for k in req.arg("kinds", "").split(",") if k]
        rows = await app.db.events(device_id, start, req.arg("to", None, float), min(req.arg("limit", 300, int),
                                                                                      100000),
                                   kinds, req.arg("severity", "info"))
        return json_response(rows)

    async def counters(req: Request) -> Response:
        d = runner(req)
        rows = await app.db.counters(d.id, req.arg("limit", 1000, int))
        return json_response({"latest": rows[0] if rows else None, "first": rows[-1] if rows else None,
                              "history": rows})

    async def config(req: Request) -> Response:
        d = runner(req)
        kind = req.arg("kind")
        return json_response({"latest": await app.db.latest_config(d.id),
                              "history": await app.db.config(d.id, kind, req.arg("limit", 50, int))})

    async def daily(req: Request) -> Response:
        d = runner(req)
        return json_response(await app.db.daily(d.id, min(req.arg("days", 30, int), 3650)))

    async def analytics(req: Request) -> Response:
        d = runner(req)
        start, end = _range(req, 24 * 7)
        rows = await app.db.samples(d.id, start, end, limit=200000)
        return json_response({"device": d.id, **analyse(rows)})

    async def raw(req: Request) -> Response:
        d = runner(req)
        return json_response(await app.db.raw(d.id, req.arg("from", 0, float), min(req.arg("limit", 500, int), 10000)))

    async def read(req: Request) -> Response:
        d = runner(req)
        what = req.json().get("what", "status")
        try:
            result = await d.read_now(what)
        except ValueError as e:
            raise HttpError(400, str(e)) from e
        except TimeoutError as e:
            raise HttpError(503, "the device did not answer in time") from e
        if isinstance(result, Snapshot | ProtectionCounters) or hasattr(result, "to_dict"):
            result = result.to_dict()
        return json_response({"what": what, "result": result})

    async def cloud_get(req: Request) -> Response:
        d = runner(req)
        state = app.cloud_state(d.id)
        if state is None:
            raise HttpError(400, "cloud relay is for Wi-Fi module devices")
        return json_response(state)

    async def cloud_put(req: Request) -> Response:
        d = runner(req)
        mode = req.json().get("mode")
        if mode not in ("off", "readonly", "mirror"):
            raise HttpError(400, "mode: off, readonly or mirror")
        try:
            return json_response(await app.set_cloud_mode(d.id, mode))
        except ValueError as e:
            raise HttpError(400, str(e)) from e

    async def sink_put(req: Request) -> Response:
        enabled = req.json().get("enabled")
        if not isinstance(enabled, bool):
            raise HttpError(400, "enabled: true or false")
        try:
            await app.set_sink_enabled(req.params["name"], enabled)
        except ValueError as e:
            raise HttpError(404, str(e)) from e
        return json_response({"name": req.params["name"], "enabled": enabled})

    async def stats(req: Request) -> Response:
        st = await app.db.stats()
        st["path"] = st["path"].rsplit("/", 1)[-1]  # file name only
        return json_response(st)

    async def event_kinds(req: Request) -> Response:
        rows = await app.db.query("SELECT kind, COUNT(*) AS n FROM events GROUP BY kind ORDER BY kind")
        return json_response(rows)

    async def export(req: Request) -> Response:
        fmt = req.arg("format", "csv")
        table = req.arg("table", "samples")
        if fmt in ("parquet", "sqlite"):
            raise HttpError(400, f"{fmt} export is available from the command line (packwatch export)")
        device_id = req.arg("device")
        if device_id and device_id not in app.runners:
            raise HttpError(404, f"no device {device_id!r}")
        start, end = _range(req, 24)
        try:
            chunks = await ex.export(app.db, fmt, table, device_id, start, end, utc=req.arg("utc", "0") == "1")
        except ValueError as e:
            raise HttpError(400, str(e)) from e
        ext = {"csv": "csv", "jsonl": "jsonl", "json": "json", "influx": "lp"}[fmt]
        ctype = {"csv": "text/csv", "jsonl": "application/x-ndjson", "json": "application/json",
                 "influx": "text/plain"}[fmt]
        name = f"packwatch-{device_id or 'all'}-{table}-{time.strftime('%Y%m%d-%H%M', time.localtime(end))}.{ext}"
        return Response(200, chunks, f"{ctype}; charset=utf-8",  # type: ignore[arg-type]
                        {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    async def metrics(req: Request) -> Response:
        if not app.cfg.prometheus.enabled:
            raise HttpError(404, "prometheus disabled")
        latest: dict[str, Snapshot | None] = {k: v.last_snapshot for k, v in app.runners.items()}
        states = {k: {"state": v.state} for k, v in app.runners.items()}
        return Response(200, prometheus.render(latest, states).encode(), "text/plain; version=0.0.4")

    async def stream(req: Request) -> Response:
        device_id = req.arg("device")
        topics = set((req.arg("topics") or "snapshot,event,state,counters,config,info").split(","))
        q = app.bus.queue(topics)

        def encode(topic: str, payload: Any) -> dict[str, Any] | None:
            if isinstance(payload, Snapshot | Event):
                if device_id and payload.device_id != device_id:
                    return None
                return payload.to_dict()
            if isinstance(payload, tuple):
                if device_id and payload[0] != device_id:
                    return None
                dev, *rest = payload
                body = rest[0] if len(rest) == 1 else {"kind": rest[0], "data": rest[1]}
                return {"device_id": dev, "data": body.to_dict() if hasattr(body, "to_dict") else body}
            return None

        async def gen() -> AsyncIterator[bytes]:
            try:
                yield b"retry: 3000\n\n"
                for k, v in app.runners.items():
                    if v.last_snapshot and (not device_id or k == device_id):
                        first = json.dumps(v.last_snapshot.to_dict(), default=str)
                        yield f"event: snapshot\ndata: {first}\n\n".encode()
                while True:
                    try:
                        topic, payload = await asyncio.wait_for(q.get(), 15)
                    except TimeoutError:
                        yield f"event: ping\ndata: {time.time():.0f}\n\n".encode()  # visible to EventSource
                        continue
                    body = encode(topic, payload)
                    if body is not None:
                        yield f"event: {topic}\ndata: {json.dumps(body, default=str)}\n\n".encode()
            finally:
                app.bus.unqueue(q)

        return Response(200, gen(), "text/event-stream", {"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    r.add("GET", "/healthz", healthz)
    r.add("GET", "/metrics", metrics)
    r.add("GET", "/api/v1/overview", overview)
    r.add("GET", "/api/v1/auth", auth)
    r.add("GET", "/api/v1/stats", stats)
    r.add("GET", "/api/v1/events", events)
    r.add("GET", "/api/v1/events/kinds", event_kinds)
    r.add("GET", "/api/v1/export", export)
    r.add("GET", "/api/v1/stream", stream)
    r.add("GET", "/api/v1/devices", devices)
    r.add("GET", "/api/v1/devices/{id}", device)
    r.add("GET", "/api/v1/devices/{id}/now", now)
    r.add("GET", "/api/v1/devices/{id}/history", history)
    r.add("GET", "/api/v1/devices/{id}/samples", samples)
    r.add("GET", "/api/v1/devices/{id}/events", events)
    r.add("GET", "/api/v1/devices/{id}/counters", counters)
    r.add("GET", "/api/v1/devices/{id}/config", config)
    r.add("GET", "/api/v1/devices/{id}/daily", daily)
    r.add("GET", "/api/v1/devices/{id}/analytics", analytics)
    r.add("GET", "/api/v1/devices/{id}/raw", raw)
    r.add("GET", "/api/v1/devices/{id}/cloud", cloud_get)
    r.add("POST", "/api/v1/devices/{id}/read", read, change=True)
    r.add("PUT", "/api/v1/devices/{id}/cloud", cloud_put, change=True)
    r.add("PUT", "/api/v1/sinks/{name}", sink_put, change=True)
