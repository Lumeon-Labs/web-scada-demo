"""Monitor: glues pollers, alarm engine, database and the live-update hub."""
from __future__ import annotations

import asyncio
import json
import logging
import time

from .alarms import Alarm, AlarmEngine, Event, TagSpec
from .config import AppConfig, DeviceConfig, Limit
from .db import Database
from .poller import ClientFactory, DevicePoller

log = logging.getLogger("scada.monitor")


class Hub:
    """Fan-out of JSON messages to connected WebSocket clients."""

    def __init__(self) -> None:
        self.clients: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.clients.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.clients.discard(q)

    def publish(self, msg: dict) -> None:
        text = json.dumps(msg)
        for q in list(self.clients):
            try:
                q.put_nowait(text)
            except asyncio.QueueFull:  # slow client: drop it, it will reconnect
                self.clients.discard(q)


class Monitor:
    def __init__(self, cfg: AppConfig, db: Database, client_factory: ClientFactory):
        self.cfg, self.db = cfg, db
        self.hub = Hub()
        self.engine = AlarmEngine(startup_inhibit_s=cfg.startup_inhibit_s)
        self.limits: dict[str, dict[str, Limit]] = {}
        self.latest: dict[str, dict] = {}
        self._gaps: dict[str, int] = {}
        self.specs: dict[str, dict[str, TagSpec]] = {}
        for d in cfg.devices:
            self.specs[d.id] = {
                r.name: TagSpec(r.title, r.unit, r.deadband, r.decimals) for r in d.registers
            }
            self.latest[d.id] = {
                "ts": None, "values": {}, "comm": "init", "state": None,
            }
        self.reload_limits()
        self.pollers = [
            DevicePoller(d, client_factory, self.on_reading, self.on_lost, self.on_restored,
                         interval=cfg.poll_interval_s, fail_threshold=cfg.fail_threshold,
                         backoff=cfg.reconnect_backoff_s)
            for d in cfg.devices
        ]
        self._prune_task: asyncio.Task | None = None

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        now = time.time()
        self.db.close_open_alarms(now)
        self.db.prune(now - self.cfg.retention_days * 86400)
        for p in self.pollers:
            p.start()
        self._prune_task = asyncio.create_task(self._prune_loop())

    async def stop(self) -> None:
        if self._prune_task:
            self._prune_task.cancel()
        await asyncio.gather(*(p.stop() for p in self.pollers), return_exceptions=True)

    async def _prune_loop(self) -> None:
        while True:
            await asyncio.sleep(3600)
            self.db.prune(time.time() - self.cfg.retention_days * 86400)

    # -- limits ----------------------------------------------------------
    def reload_limits(self) -> None:
        over = self.db.limit_overrides()
        for d in self.cfg.devices:
            self.limits[d.id] = {}
            for tag, lim in d.limits.items():
                low, high = over.get((d.id, tag), (lim.low, lim.high))
                self.limits[d.id][tag] = Limit(low, high)

    def set_limit(self, device_id: str, tag: str, low, high, user: str) -> None:
        self.db.set_limit(device_id, tag, low, high, user)
        self.reload_limits()
        for ev in self.engine.reset_device(device_id, time.time()):
            self._persist(ev, time.time())  # re-evaluated on the next reading
        self.publish_state()

    # -- poller callbacks ------------------------------------------------
    def _device(self, device_id: str) -> DeviceConfig:
        return self.cfg.device(device_id)

    def on_reading(self, device_id: str, ts: float, values: dict) -> None:
        dev = self._device(device_id)
        state_rd = dev.reg("state") if any(r.name == "state" for r in dev.registers) else None
        state_code = values.get("state")
        state = state_rd.enum.get(int(state_code), str(state_code)) if state_rd and state_code is not None else None
        self.latest[device_id] = {"ts": ts, "values": values, "comm": "ok", "state": state}
        # numeric tags only; `state` is stored too so history shows run/stop
        self.db.add_readings(ts, device_id, values)
        events = self.engine.evaluate(
            device_id, values, self.limits[device_id], self.specs[device_id], ts,
            running=(state == "running"), faulted=(state == "fault"), device_name=dev.name,
        )
        for ev in events:
            self._persist(ev, ts)
        self.publish_state()

    def on_lost(self, device_id: str, ts: float, reason: str) -> None:
        dev = self._device(device_id)
        self.latest[device_id]["comm"] = "lost"
        self._gaps[device_id] = self.db.open_gap(device_id, ts, reason)
        for ev in self.engine.comm_lost(device_id, ts, dev.name):
            self._persist(ev, ts)
        log.warning("%s: communication lost (%s)", dev.name, reason)
        self.publish_state()

    def on_restored(self, device_id: str, ts: float) -> None:
        dev = self._device(device_id)
        gap = self._gaps.pop(device_id, None)
        if gap:
            self.db.close_gap(gap, ts)
        for ev in self.engine.comm_restored(device_id, ts):
            self._persist(ev, ts)
        log.info("%s: communication restored", dev.name)

    # -- alarm persistence -----------------------------------------------
    def _persist(self, ev: Event, ts: float) -> None:
        a = ev.alarm
        if ev.action == "raise":
            a.id = self.db.insert_alarm(a.device, a.tag, a.kind, a.message, a.value, a.threshold, a.raised_at)
            self.hub.publish({"type": "alarm", "action": "raise", "alarm": self.alarm_dict(a)})
        elif a.id is not None:
            self.db.clear_alarm(a.id, ts)
            self.hub.publish({"type": "alarm", "action": "clear", "alarm": self.alarm_dict(a)})

    @staticmethod
    def alarm_dict(a: Alarm) -> dict:
        return {"id": a.id, "device": a.device, "tag": a.tag, "kind": a.kind,
                "message": a.message, "value": a.value, "threshold": a.threshold,
                "raised_at": a.raised_at}

    def acknowledge(self, alarm_id: int, user: str) -> bool:
        ok = self.db.ack_alarm(alarm_id, user, time.time())
        if ok:
            for a in self.engine.active.values():
                if a.id == alarm_id:
                    a.acked = True
            self.hub.publish({"type": "alarm", "action": "ack", "alarm": {"id": alarm_id}})
            self.publish_state()
        return ok

    # -- state snapshot --------------------------------------------------
    def snapshot(self) -> dict:
        now = time.time()
        devices = []
        for d in self.cfg.devices:
            lat = self.latest[d.id]
            active = [a for a in self.engine.active.values() if a.device == d.id]
            vals = {}
            for r in d.registers:
                if r.name in lat["values"]:
                    v = lat["values"][r.name]
                    flag = None
                    for a in active:
                        if a.tag == r.name and a.kind in ("high", "low"):
                            flag = a.kind
                    vals[r.name] = {"value": v, "flag": flag}
            if lat["comm"] == "lost":
                status = "comm_lost"
            elif lat["comm"] == "init":
                status = "connecting"
            elif any(a.kind in ("high", "low", "fault") for a in active):
                status = "alarm"
            else:
                status = lat["state"] or "unknown"
            devices.append({
                "id": d.id, "name": d.name, "kind": d.kind, "status": status,
                "machine_state": lat["state"], "comm": lat["comm"], "ts": lat["ts"],
                "values": vals,
                "alarms": len(active),
                "unacked": sum(1 for a in active if not a.acked),
            })
        return {"type": "snapshot", "now": now, "devices": devices,
                "active_alarms": len(self.engine.active),
                "unacked_alarms": sum(1 for a in self.engine.active.values() if not a.acked)}

    def publish_state(self) -> None:
        self.hub.publish(self.snapshot())
