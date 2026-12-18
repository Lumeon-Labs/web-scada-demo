"""Link-loss and reconnect behaviour, first with a scripted fake client, then
against a real pymodbus server that is stopped and restarted."""
import asyncio
import random

from scada.poller import DevicePoller, pymodbus_factory
from scada.simulator import SimDeviceServer, SimMachine


class Resp:
    def __init__(self, regs=None):
        self.registers = regs or []

    def isError(self):
        return self.registers == []


class FakeClient:
    """Answers from a shared script: list of 'ok' / 'fail' / 'noconnect'."""

    def __init__(self, script, regs):
        self.script, self.regs, self.connected = script, regs, False

    async def connect(self):
        if self.script and self.script[0] == "noconnect":
            self.script.pop(0)
            return False
        self.connected = True
        return True

    def close(self):
        self.connected = False

    async def read_holding_registers(self, address, *, count, device_id):
        step = self.script.pop(0) if self.script else "ok"
        if step == "fail":
            raise ConnectionError("timeout")
        return Resp(self.regs[:count])


def make_poller(cfg, script, events):
    dev = cfg.devices[0]
    regs = [550, 13000, 266, 1, 0, 100]  # temp 55.0, 130.00 bar, 26.6 A, running, count 100
    counter = {"clients": 0}

    def factory(_cfg):
        counter["clients"] += 1
        return FakeClient(script, regs)

    p = DevicePoller(
        dev, factory,
        on_reading=lambda d, ts, v: events.append(("reading", v)),
        on_lost=lambda d, ts, why: events.append(("lost", why)),
        on_restored=lambda d, ts: events.append(("restored",)),
        interval=0.01, fail_threshold=2, backoff=[0.01],
    )
    return p, counter


def test_successful_poll_decodes_and_scales(cfg):
    events = []
    p, _ = make_poller(cfg, ["ok"], events)
    assert asyncio.run(p.poll_step()) is True
    (_, values), = events
    assert values["temperature"] == 55.0 and values["pressure"] == 130.0
    assert values["motor_current"] == 26.6 and values["production_count"] == 100


def test_comm_lost_only_after_threshold_then_restored_once(cfg):
    events = []
    p, counter = make_poller(cfg, ["ok", "fail", "fail", "fail", "ok", "ok"], events)

    async def go():
        results = [await p.poll_step() for _ in range(6)]
        return results

    results = asyncio.run(go())
    assert results == [True, False, False, False, True, True]
    kinds = [e[0] for e in events]
    assert kinds.count("lost") == 1  # declared once, on the 2nd consecutive failure
    assert kinds.count("restored") == 1
    assert kinds.index("lost") < kinds.index("restored")
    assert counter["clients"] >= 3  # a fresh connection was built after each failure


def test_single_glitch_does_not_declare_loss(cfg):
    events = []
    p, _ = make_poller(cfg, ["ok", "fail", "ok", "ok"], events)

    async def go():
        for _ in range(4):
            await p.poll_step()

    asyncio.run(go())
    assert "lost" not in [e[0] for e in events]


def test_refused_connection_counts_as_failure(cfg):
    events = []
    p, _ = make_poller(cfg, ["noconnect", "noconnect", "ok"], events)

    async def go():
        return [await p.poll_step() for _ in range(3)]

    assert asyncio.run(go()) == [False, False, True]
    assert [e[0] for e in events] == ["lost", "restored", "reading"]


def test_real_modbus_server_stop_and_restart(cfg):
    """End to end over a real TCP socket: server dies, poller notices, server returns."""
    dev = cfg.devices[0]
    events = []

    async def go():
        srv = SimDeviceServer(SimMachine(dev, random.Random(1)), "127.0.0.1")
        await srv.start()
        p = DevicePoller(
            dev, pymodbus_factory(0.3),
            on_reading=lambda d, ts, v: events.append("reading"),
            on_lost=lambda d, ts, why: events.append("lost"),
            on_restored=lambda d, ts: events.append("restored"),
            interval=0.05, fail_threshold=2, backoff=[0.1],
        )
        p.start()
        try:
            await asyncio.sleep(1.0)
            assert "reading" in events and "lost" not in events
            await srv.stop()
            for _ in range(60):
                if "lost" in events:
                    break
                await asyncio.sleep(0.1)
            assert "lost" in events, "link loss was not detected"
            await srv.start()
            for _ in range(80):
                if "restored" in events:
                    break
                await asyncio.sleep(0.1)
            assert "restored" in events, "poller did not reconnect"
            n = events.count("reading")
            await asyncio.sleep(0.5)
            assert events.count("reading") > n  # data flows again
        finally:
            await p.stop()
            await srv.stop()

    asyncio.run(go())
