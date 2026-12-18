"""Built-in plant simulator.

Each fictional machine is exposed as a real Modbus TCP server (pymodbus), so the
monitoring app talks to it exactly as it would talk to a PLC. Values drift with a
mean-reverting random walk; faults are injected now and then.
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from dataclasses import dataclass

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from .config import AppConfig, DeviceConfig
from .registers import decode_one, encode_one

log = logging.getLogger("scada.sim")

STOPPED, RUNNING, FAULT = 0, 1, 2

FAULT_KINDS = ("overtemp", "overcurrent", "pressure_loss", "estop", "comm_drop", "stop")
FAULT_TEXT = {
    "overtemp": "Cooling failure - temperature climbing",
    "overcurrent": "Mechanical jam - motor current spike",
    "pressure_loss": "Leak - pressure collapsing",
    "estop": "Emergency stop pressed",
    "comm_drop": "Network cable pulled (device stops answering)",
    "stop": "Planned stop (no alarm)",
}


@dataclass
class _Axis:
    value: float
    setpoint: float
    idle: float
    tau: float
    noise: float


class SimMachine:
    """Physical model of one machine. Pure Python, no networking."""

    def __init__(self, cfg: DeviceConfig, rng: random.Random):
        self.cfg = cfg
        self.rng = rng
        s = cfg.sim
        self.axes = {
            tag: _Axis(value=p["idle"], setpoint=p["setpoint"], idle=p["idle"],
                       tau=p["tau"], noise=p["noise"])
            for tag, p in s.items() if isinstance(p, dict)
        }
        self.parts_per_s = float(s.get("parts_per_s", 0.0))
        self.count = rng.randint(1000, 5000)
        self._count_frac = 0.0
        self.state = RUNNING
        self.fault: str | None = None
        self.fault_until = 0.0
        self.phase = rng.random() * math.tau
        # let a fresh machine start already warm so the demo looks alive at once
        for ax in self.axes.values():
            ax.value = ax.setpoint

    def inject(self, kind: str, duration: float, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.fault = kind
        self.fault_until = now + duration
        if kind == "estop":
            self.state = FAULT
        elif kind == "stop":
            self.state = STOPPED

    def clear_fault(self) -> None:
        self.fault = None
        self.state = RUNNING

    def step(self, dt: float, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if self.fault and now >= self.fault_until:
            self.clear_fault()
        running = self.state == RUNNING
        for tag, ax in self.axes.items():
            target = ax.setpoint if running else ax.idle
            tau = ax.tau
            wander = 0.0
            if running:
                wander = 0.015 * ax.setpoint * math.sin(now / 37.0 + self.phase)
                if self.fault == "overtemp" and tag == "temperature":
                    target = float(self.cfg.sim.get("overtemp_target", ax.setpoint * 1.5))
                    tau = 18.0
                elif self.fault == "overcurrent" and tag == "motor_current":
                    target = float(self.cfg.sim.get("overcurrent_target", ax.setpoint * 1.7))
                    tau = 1.5
                elif self.fault == "pressure_loss" and tag == "pressure":
                    target, tau = ax.setpoint * 0.45, 4.0
            elif self.state == FAULT and tag == "motor_current":
                target, tau = ax.idle, 0.8
            ax.value += (target + wander - ax.value) * min(1.0, dt / tau)
            ax.value += self.rng.gauss(0, ax.noise) * math.sqrt(dt)
            ax.value = max(0.0, ax.value) if tag != "temperature" else ax.value
        if running:
            self._count_frac += self.parts_per_s * dt
            whole = int(self._count_frac)
            if whole:
                self.count = (self.count + whole) & 0xFFFFFFFF
                self._count_frac -= whole

    def physical(self) -> dict[str, float]:
        vals = {tag: ax.value for tag, ax in self.axes.items()}
        vals["state"] = self.state
        vals["production_count"] = self.count
        return vals


class SimDeviceServer:
    """One Modbus TCP server backed by a SimMachine."""

    def __init__(self, machine: SimMachine, host: str):
        self.machine = machine
        self.host = host
        self.cfg = machine.cfg
        self.size = max(r.address + r.count for r in self.cfg.registers) + 4
        self.device = SimDevice(
            self.cfg.unit_id,
            simdata=SimData(0, count=self.size, datatype=DataType.REGISTERS),
        )
        self.server: ModbusTcpServer | None = None
        self._task: asyncio.Task | None = None

    async def write_registers(self) -> None:
        """Push the machine's current values into the server's register table."""
        if self.server is None or not self.is_up:
            return
        phys = self.machine.physical()
        for rd in self.cfg.registers:
            if rd.name in phys:
                await self.server.async_setValues(
                    self.cfg.unit_id, 3, rd.address, encode_one(rd, phys[rd.name])
                )

    @property
    def is_up(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_up:
            return
        self.server = ModbusTcpServer(self.device, address=(self.host, self.cfg.port))
        self._task = asyncio.create_task(self.server.serve_forever())
        for _ in range(50):  # wait until the socket is really listening
            await asyncio.sleep(0.05)
            if self._task.done():
                self._task.result()
            if self.server.is_active():
                break
        await self.write_registers()
        log.info("%s listening on %s:%s", self.cfg.name, self.host, self.cfg.port)

    async def stop(self) -> None:
        if self.server is not None:
            try:
                await self.server.shutdown()
            except Exception:  # noqa: BLE001 - shutdown must never break the demo
                log.exception("shutdown of %s failed", self.cfg.name)
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.server = self._task = None


class Simulator:
    """Runs all machines, their Modbus servers and the random fault scheduler."""

    def __init__(self, app_cfg: AppConfig):
        self.app_cfg = app_cfg
        sim = app_cfg.sim
        self.rng = random.Random(sim.get("seed"))
        self.host = sim.get("host", "127.0.0.1")
        self.first_fault = float(sim.get("first_fault_after_s", 40))
        self.interval = tuple(sim.get("fault_interval_s", [60, 110]))
        self.duration = tuple(sim.get("fault_duration_s", [20, 35]))
        self.servers: dict[str, SimDeviceServer] = {
            d.id: SimDeviceServer(SimMachine(d, self.rng), self.host) for d in app_cfg.devices
        }
        self._tasks: list[asyncio.Task] = []
        self._restart: dict[str, asyncio.Task] = {}
        self.events: list[dict] = []

    async def start(self) -> None:
        for s in self.servers.values():
            await s.start()
        self._tasks = [asyncio.create_task(self._physics()), asyncio.create_task(self._scheduler())]

    async def stop(self) -> None:
        for t in [*self._tasks, *self._restart.values()]:
            t.cancel()
        await asyncio.gather(*self._tasks, *self._restart.values(), return_exceptions=True)
        for s in self.servers.values():
            await s.stop()

    async def _physics(self, dt: float = 0.25) -> None:
        while True:
            for s in self.servers.values():
                s.machine.step(dt)
                await s.write_registers()
            await asyncio.sleep(dt)

    async def _scheduler(self) -> None:
        await asyncio.sleep(self.first_fault)
        while True:
            device_id = self.rng.choice(list(self.servers))
            kind = self.rng.choices(FAULT_KINDS, weights=[3, 3, 2, 2, 2, 1])[0]
            await self.inject(device_id, kind)
            await asyncio.sleep(self.rng.uniform(*self.interval))

    async def inject(self, device_id: str, kind: str, duration: float | None = None) -> dict:
        if device_id not in self.servers:
            raise KeyError(device_id)
        if kind not in FAULT_KINDS:
            raise ValueError(f"unknown fault {kind!r}")
        duration = duration or self.rng.uniform(*self.duration)
        srv = self.servers[device_id]
        log.info("inject %s on %s for %.0fs", kind, device_id, duration)
        if kind == "comm_drop":
            await srv.stop()
            old = self._restart.pop(device_id, None)
            if old:
                old.cancel()
            self._restart[device_id] = asyncio.create_task(self._restart_later(srv, duration))
        else:
            srv.machine.inject(kind, duration)
        ev = {"device": device_id, "fault": kind, "text": FAULT_TEXT[kind],
              "duration_s": round(duration, 1), "at": time.time()}
        self.events.append(ev)
        self.events = self.events[-50:]
        return ev

    async def _restart_later(self, srv: SimDeviceServer, delay: float) -> None:
        await asyncio.sleep(delay)
        await srv.start()


def backfill_history(app_cfg: AppConfig, db, minutes: float = 40, step_s: float = 1.0) -> int:
    """Pre-fill an empty database with plausible history so a fresh demo is not blank.

    Runs the same physical model as the live simulator, without faults, and passes
    every value through the register encoding so it is quantised like real data.
    """
    rng = random.Random(app_cfg.sim.get("seed"))
    steps = int(minutes * 60 / step_s)
    end = time.time()
    fake_mono = time.monotonic() - steps * step_s
    total = 0
    for dev in app_cfg.devices:
        m = SimMachine(dev, rng)
        batch = []
        for i in range(steps):
            fake_mono += step_s
            m.step(step_s, now=fake_mono)
            ts = end - (steps - i) * step_s
            phys = m.physical()
            vals = {rd.name: decode_one(rd, encode_one(rd, phys[rd.name]))
                    for rd in dev.registers if rd.name in phys}
            batch.append((ts, dev.id, vals))
        with db.lock:
            db.conn.executemany(
                "INSERT INTO readings (ts, device, tag, value) VALUES (?,?,?,?)",
                [(ts, d, tag, float(v)) for ts, d, vals in batch for tag, v in vals.items()],
            )
            db.conn.commit()
        total += len(batch)
    return total
