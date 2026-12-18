"""Modbus TCP polling with link-loss detection and automatic reconnect."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from .config import DeviceConfig
from .registers import decode_blocks, plan_reads

log = logging.getLogger("scada.poller")


class ModbusClientLike(Protocol):  # what we need from pymodbus (and from test fakes)
    connected: bool

    async def connect(self) -> Any: ...
    def close(self) -> Any: ...
    async def read_holding_registers(self, address: int, *, count: int, device_id: int) -> Any: ...


ClientFactory = Callable[[DeviceConfig], ModbusClientLike]


def pymodbus_factory(timeout: float) -> ClientFactory:
    from pymodbus.client import AsyncModbusTcpClient

    def make(cfg: DeviceConfig) -> ModbusClientLike:
        # retries=0 / reconnect_delay=0: the poller owns all retry policy
        return AsyncModbusTcpClient(
            cfg.host, port=cfg.port, timeout=timeout, retries=0, reconnect_delay=0
        )

    return make


class DevicePoller:
    """Polls one device forever.

    Callbacks:
      on_reading(device_id, ts, values)  after every successful poll
      on_lost(device_id, ts, reason)     once, when the link is declared lost
      on_restored(device_id, ts)         once, when readings resume
    """

    def __init__(
        self,
        cfg: DeviceConfig,
        client_factory: ClientFactory,
        on_reading: Callable[[str, float, dict], Awaitable[None] | None],
        on_lost: Callable[[str, float, str], Awaitable[None] | None],
        on_restored: Callable[[str, float], Awaitable[None] | None],
        interval: float = 1.0,
        fail_threshold: int = 2,
        backoff: list[float] | None = None,
    ):
        self.cfg = cfg
        self.factory = client_factory
        self.on_reading, self.on_lost, self.on_restored = on_reading, on_lost, on_restored
        self.interval = interval
        self.fail_threshold = max(1, fail_threshold)
        self.backoff = backoff or [0.5, 1, 2, 4]
        self.plan = plan_reads(cfg.registers)
        self.client: ModbusClientLike | None = None
        self.failures = 0
        self.lost = False
        self.reconnects = 0
        self._task: asyncio.Task | None = None

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self.run(), name=f"poll-{self.cfg.id}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._drop_client()

    # -- internals -------------------------------------------------------
    def _drop_client(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            except Exception:  # noqa: BLE001
                pass
        self.client = None

    async def _emit(self, fn, *args) -> None:
        res = fn(*args)
        if asyncio.iscoroutine(res):
            await res

    async def _ensure_connected(self) -> None:
        if self.client is not None and getattr(self.client, "connected", False):
            return
        self._drop_client()
        client = self.factory(self.cfg)
        await client.connect()
        if not getattr(client, "connected", False):
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            raise ConnectionError(f"cannot connect to {self.cfg.host}:{self.cfg.port}")
        self.client = client
        self.reconnects += 1

    async def read_once(self) -> dict[str, float]:
        """One full read of the register map. Raises on any failure."""
        await self._ensure_connected()
        assert self.client is not None
        blocks = []
        for start, count in self.plan:
            rr = await self.client.read_holding_registers(
                start, count=count, device_id=self.cfg.unit_id
            )
            if rr.isError():
                raise IOError(f"modbus error response: {rr}")
            blocks.append((start, list(rr.registers)))
        return decode_blocks(self.cfg.registers, blocks)

    async def poll_step(self) -> bool:
        """Poll once and update link state. Returns True on success."""
        ts = time.time()
        try:
            values = await self.read_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure means "no data"
            self.failures += 1
            self._drop_client()
            log.debug("%s poll failed (%d): %s", self.cfg.id, self.failures, exc)
            if self.failures >= self.fail_threshold and not self.lost:
                self.lost = True
                await self._emit(self.on_lost, self.cfg.id, ts, str(exc) or type(exc).__name__)
            return False
        self.failures = 0
        if self.lost:
            self.lost = False
            await self._emit(self.on_restored, self.cfg.id, ts)
        await self._emit(self.on_reading, self.cfg.id, ts, values)
        return True

    async def run(self) -> None:
        attempt = 0
        while True:
            t0 = time.monotonic()
            ok = await self.poll_step()
            if ok:
                attempt = 0
                await asyncio.sleep(max(0.0, self.interval - (time.monotonic() - t0)))
            else:
                delay = self.backoff[min(attempt, len(self.backoff) - 1)]
                attempt += 1
                await asyncio.sleep(delay)
