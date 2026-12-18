"""Alarm logic: high/low limits with hysteresis, device fault, comm lost.

Pure and synchronous so it is trivial to unit-test. The engine only decides
*what happened*; storing and broadcasting is the caller's job.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .config import Limit


@dataclass
class Alarm:
    device: str
    tag: str | None
    kind: str  # high | low | fault | comm_lost
    message: str
    value: float | None
    threshold: float | None
    raised_at: float
    id: int | None = None  # set by the caller once persisted
    acked: bool = False

    @property
    def key(self) -> tuple[str, str | None, str]:
        return (self.device, self.tag, self.kind)


@dataclass
class Event:
    action: str  # "raise" | "clear"
    alarm: Alarm


@dataclass
class TagSpec:
    label: str
    unit: str
    deadband: float = 0.0
    decimals: int = 1


@dataclass
class AlarmEngine:
    """Tracks active alarms per (device, tag, kind)."""

    active: dict[tuple, Alarm] = field(default_factory=dict)
    startup_inhibit_s: float = 0.0  # low limits are ignored this long after a machine (re)starts
    _running_since: dict[str, float] = field(default_factory=dict)

    def evaluate(
        self,
        device: str,
        values: dict[str, float],
        limits: dict[str, Limit],
        specs: dict[str, TagSpec],
        ts: float,
        running: bool = True,
        faulted: bool = False,
        device_name: str = "",
    ) -> list[Event]:
        events: list[Event] = []
        name = device_name or device
        if running:
            self._running_since.setdefault(device, ts)
        else:
            self._running_since.pop(device, None)
        starting_up = running and ts - self._running_since[device] < self.startup_inhibit_s

        # device-reported fault state
        events += self._set(
            (device, "state", "fault"), faulted,
            lambda: Alarm(device, "state", "fault", f"{name}: machine reports FAULT",
                          None, None, ts), ts)

        for tag, lim in limits.items():
            if tag not in values or tag not in specs:
                continue
            v, spec = values[tag], specs[tag]
            hyst = spec.deadband
            fmt = f"{{:.{spec.decimals}f}}"

            hi_key, lo_key = (device, tag, "high"), (device, tag, "low")
            if lim.high is not None:
                is_on = hi_key in self.active
                trip = v > lim.high or (is_on and v > lim.high - hyst)
                events += self._set(
                    hi_key, trip,
                    lambda lim=lim, v=v, spec=spec, fmt=fmt: Alarm(
                        device, tag, "high",
                        f"{name}: {spec.label} HIGH {fmt.format(v)} {spec.unit} "
                        f"(limit {fmt.format(lim.high)})", v, lim.high, ts), ts)
            if lim.low is not None:
                is_on = lo_key in self.active
                # a stopped (or still starting) machine is allowed to be low: inhibit
                inhibited = not running or starting_up
                trip = (not inhibited) and (v < lim.low or (is_on and v < lim.low + hyst))
                events += self._set(
                    lo_key, trip,
                    lambda lim=lim, v=v, spec=spec, fmt=fmt: Alarm(
                        device, tag, "low",
                        f"{name}: {spec.label} LOW {fmt.format(v)} {spec.unit} "
                        f"(limit {fmt.format(lim.low)})", v, lim.low, ts), ts)
        return events

    def comm_lost(self, device: str, ts: float, device_name: str = "") -> list[Event]:
        return self._set(
            (device, None, "comm_lost"), True,
            lambda: Alarm(device, None, "comm_lost",
                          f"{device_name or device}: communication lost", None, None, ts), ts)

    def comm_restored(self, device: str, ts: float) -> list[Event]:
        return self._set((device, None, "comm_lost"), False, lambda: None, ts)

    def reset_device(self, device: str, ts: float) -> list[Event]:
        """Drop every value-based alarm of a device (used when its limits change)."""
        events = []
        for key in [k for k in self.active if k[0] == device and k[2] in ("high", "low")]:
            events.append(Event("clear", self.active.pop(key)))
        return events

    def _set(self, key, condition: bool, make, ts: float) -> list[Event]:
        if condition and key not in self.active:
            alarm = make()
            self.active[key] = alarm
            return [Event("raise", alarm)]
        if not condition and key in self.active:
            return [Event("clear", self.active.pop(key))]
        return []
