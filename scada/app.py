"""FastAPI application: REST API, WebSocket live feed, static single-page UI."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .auth import COOKIE, Sessions, hash_password, verify_password
from .config import AppConfig, load_config
from .db import Database
from .monitor import Monitor
from .poller import ClientFactory, pymodbus_factory
from .simulator import FAULT_KINDS, Simulator, backfill_history

log = logging.getLogger("scada.app")
STATIC = Path(__file__).parent / "static"


class LoginBody(BaseModel):
    username: str
    password: str


class LimitBody(BaseModel):
    low: float | None = None
    high: float | None = None


class InjectBody(BaseModel):
    device: str
    fault: str
    duration_s: float | None = None


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds") if ts else None


def _parse_time(value: str | None, default: float) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)  # epoch seconds
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"bad time value {value!r}")
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive = server local time
    return dt.timestamp()


def create_app(cfg: AppConfig | None = None, client_factory: ClientFactory | None = None) -> FastAPI:
    cfg = cfg or load_config()
    sessions = Sessions()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(cfg.db_path)
        if db.count_users() == 0:
            for u in cfg.demo_users:
                db.upsert_user(u["username"], u["role"], hash_password(u["password"]))
        sim: Simulator | None = None
        if cfg.sim.get("enabled", True):
            sim = Simulator(cfg)
            if cfg.sim.get("backfill_minutes", 40) and not db.query("SELECT 1 FROM readings LIMIT 1"):
                backfill_history(cfg, db, float(cfg.sim.get("backfill_minutes", 40)))
            await sim.start()
        mon = Monitor(cfg, db, client_factory or pymodbus_factory(cfg.request_timeout_s))
        mon.start()
        app.state.db, app.state.sim, app.state.mon = db, sim, mon
        try:
            yield
        finally:
            await mon.stop()
            if sim:
                await sim.stop()
            db.close()

    app = FastAPI(title="Web SCADA demo", version="1.0.0", lifespan=lifespan)
    app.state.cfg = cfg

    # -- auth helpers ----------------------------------------------------
    def current_user(request: Request) -> dict | None:
        return sessions.read(request.cookies.get(COOKIE))

    def need(role: str):
        def dep(user: dict | None = Depends(current_user)) -> dict:
            if user is None:
                raise HTTPException(401, "login required")
            if role == "admin" and user["role"] != "admin":
                raise HTTPException(403, "admin role required")
            return user
        return dep

    def mon() -> Monitor:
        return app.state.mon

    def device_or_404(device_id: str):
        try:
            return cfg.device(device_id)
        except KeyError:
            raise HTTPException(404, f"unknown device {device_id!r}")

    # -- auth ------------------------------------------------------------
    @app.post("/api/login")
    async def login(body: LoginBody, response: Response):
        row = app.state.db.get_user(body.username)
        if row is None or not verify_password(body.password, row["pw_hash"]):
            await asyncio.sleep(0.4)  # slow down guessing
            raise HTTPException(401, "wrong username or password")
        token = sessions.issue(row["username"], row["role"])
        response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=sessions.ttl)
        return {"user": row["username"], "role": row["role"]}

    @app.post("/api/logout")
    async def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    async def me(user: dict | None = Depends(current_user)):
        return user or {"user": None, "role": None}

    # -- config / state --------------------------------------------------
    @app.get("/api/health")
    async def health():
        return {"status": "ok", "devices": len(cfg.devices), "time": time.time()}

    @app.get("/api/config")
    async def get_config():
        m = mon()
        return {
            "poll_interval_s": cfg.poll_interval_s,
            "simulator": app.state.sim is not None,
            "fault_kinds": list(FAULT_KINDS),
            "devices": [
                {
                    "id": d.id, "name": d.name, "kind": d.kind,
                    "registers": [
                        {"name": r.name, "label": r.title, "unit": r.unit, "decimals": r.decimals,
                         "enum": r.enum, "address": r.address}
                        for r in d.registers
                    ],
                    "limits": {t: {"low": l.low, "high": l.high} for t, l in m.limits[d.id].items()},
                }
                for d in cfg.devices
            ],
        }

    @app.get("/api/state")
    async def get_state():
        return mon().snapshot()

    # -- history / export ------------------------------------------------
    @app.get("/api/machines/{device_id}/history")
    async def history(device_id: str, tag: str, start: str | None = None, end: str | None = None,
                      minutes: float | None = None, max_points: int = 600):
        dev = device_or_404(device_id)
        try:
            rd = dev.reg(tag)
        except KeyError:
            raise HTTPException(404, f"unknown tag {tag!r}")
        now = time.time()
        if minutes is not None:
            t1, t0 = now, now - minutes * 60
        else:
            t1 = _parse_time(end, now)
            t0 = _parse_time(start, t1 - 900)
        if t0 >= t1:
            raise HTTPException(422, "start must be before end")
        max_points = max(10, min(max_points, 3000))
        pts, bucket = app.state.db.history(device_id, tag, t0, t1, max_points)
        gaps = [[g["start_ts"], g["end_ts"] or now] for g in app.state.db.gaps(device_id, t0, t1)]
        return {"device": device_id, "tag": tag, "label": rd.title, "unit": rd.unit,
                "decimals": rd.decimals, "start": t0, "end": t1, "bucket_s": bucket,
                "points": [[round(p[0], 2), round(p[1], rd.decimals + 1), p[2], p[3]] for p in pts],
                "gaps": gaps}

    @app.get("/api/machines/{device_id}/export.csv")
    async def export_csv(device_id: str, start: str | None = None, end: str | None = None):
        dev = device_or_404(device_id)
        now = time.time()
        t1 = _parse_time(end, now)
        t0 = _parse_time(start, t1 - 900)
        tags = [r.name for r in dev.registers]
        decimals = {r.name: r.decimals for r in dev.registers}
        rows: dict[float, dict[str, float]] = {}
        for r in app.state.db.export_rows(device_id, t0, t1):
            rows.setdefault(r["ts"], {})[r["tag"]] = r["value"]

        def gen():
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["timestamp_utc", "epoch_s", *tags])
            yield buf.getvalue()
            for ts in sorted(rows):
                buf.seek(0), buf.truncate()
                w.writerow([_iso(ts), f"{ts:.2f}", *[f"{rows[ts][t]:.{decimals[t]}f}" if t in rows[ts] else "" for t in tags]])
                yield buf.getvalue()

        stamp = datetime.fromtimestamp(t1, tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
        return StreamingResponse(
            gen(), media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{device_id}-{stamp}.csv"'},
        )

    @app.get("/api/machines/{device_id}/gaps")
    async def gaps(device_id: str, hours: float = 24):
        device_or_404(device_id)
        now = time.time()
        return [{"start": g["start_ts"], "end": g["end_ts"], "reason": g["reason"]}
                for g in app.state.db.gaps(device_id, now - hours * 3600, now)]

    # -- alarms ----------------------------------------------------------
    @app.get("/api/alarms")
    async def alarms(status: str = "active", device: str | None = None, limit: int = 200):
        rows = app.state.db.alarms(active=(status == "active"), device=device, limit=min(limit, 1000))
        return [dict(r) for r in rows]

    @app.post("/api/alarms/{alarm_id}/ack")
    async def ack(alarm_id: int, user: dict = Depends(need("operator"))):
        if not mon().acknowledge(alarm_id, user["user"]):
            raise HTTPException(409, "alarm not found or already acknowledged")
        return {"ok": True}

    # -- limits ----------------------------------------------------------
    @app.put("/api/limits/{device_id}/{tag}")
    async def put_limit(device_id: str, tag: str, body: LimitBody, user: dict = Depends(need("admin"))):
        dev = device_or_404(device_id)
        if tag not in dev.limits:
            raise HTTPException(404, f"{tag!r} has no alarm limits")
        if body.low is not None and body.high is not None and body.low >= body.high:
            raise HTTPException(422, "low limit must be below high limit")
        mon().set_limit(device_id, tag, body.low, body.high, user["user"])
        return {"device": device_id, "tag": tag, "low": body.low, "high": body.high}

    # -- simulator controls (demo only) ------------------------------------
    @app.post("/api/sim/inject")
    async def inject(body: InjectBody, user: dict = Depends(need("admin"))):
        sim: Simulator | None = app.state.sim
        if sim is None:
            raise HTTPException(404, "simulator is disabled")
        try:
            return await sim.inject(body.device, body.fault, body.duration_s)
        except KeyError:
            raise HTTPException(404, f"unknown device {body.device!r}")
        except ValueError as e:
            raise HTTPException(422, str(e))

    # -- live feed -------------------------------------------------------
    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        m = mon()
        q = m.hub.subscribe()
        try:
            await sock.send_text(json.dumps(m.snapshot()))
            while True:
                try:
                    text = await asyncio.wait_for(q.get(), timeout=10)
                except asyncio.TimeoutError:
                    text = json.dumps(m.snapshot())  # keep-alive + resync
                await sock.send_text(text)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            m.hub.unsubscribe(q)

    # -- static UI -------------------------------------------------------
    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        resp = await call_next(request)
        if not request.url.path.startswith("/api"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
