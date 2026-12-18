"""Load and validate the YAML configuration."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .registers import RegisterDef

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "devices.yaml"


@dataclass
class Limit:
    low: float | None = None
    high: float | None = None


@dataclass
class DeviceConfig:
    id: str
    name: str
    host: str
    port: int
    unit_id: int
    registers: list[RegisterDef]
    kind: str = ""
    limits: dict[str, Limit] = field(default_factory=dict)
    sim: dict = field(default_factory=dict)

    def reg(self, name: str) -> RegisterDef:
        for r in self.registers:
            if r.name == name:
                return r
        raise KeyError(name)


@dataclass
class AppConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    db_path: Path = ROOT / "data" / "scada.db"
    poll_interval_s: float = 1.0
    request_timeout_s: float = 1.0
    fail_threshold: int = 2
    reconnect_backoff_s: list[float] = field(default_factory=lambda: [0.5, 1, 2, 4])
    retention_days: int = 7
    startup_inhibit_s: float = 20.0
    sim: dict = field(default_factory=dict)
    devices: list[DeviceConfig] = field(default_factory=list)
    demo_users: list[dict] = field(default_factory=list)

    def device(self, device_id: str) -> DeviceConfig:
        for d in self.devices:
            if d.id == device_id:
                return d
        raise KeyError(device_id)


def load_config(path: str | Path | None = None) -> AppConfig:
    path = Path(path) if path else DEFAULT_CONFIG
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    app = raw.get("app", {})
    maps = {
        name: [RegisterDef.from_dict(r) for r in regs]
        for name, regs in (raw.get("register_maps") or {}).items()
    }
    devices: list[DeviceConfig] = []
    seen: set[str] = set()
    for d in raw.get("devices", []):
        if d["id"] in seen:
            raise ValueError(f"duplicate device id {d['id']!r}")
        seen.add(d["id"])
        if d["register_map"] not in maps:
            raise ValueError(f"device {d['id']!r}: unknown register_map {d['register_map']!r}")
        regs = maps[d["register_map"]]
        names = {r.name for r in regs}
        limits: dict[str, Limit] = {}
        for tag, lim in (d.get("limits") or {}).items():
            if tag not in names:
                raise ValueError(f"device {d['id']!r}: limit for unknown tag {tag!r}")
            limits[tag] = Limit(lim.get("low"), lim.get("high"))
        devices.append(
            DeviceConfig(
                id=d["id"], name=d["name"], kind=d.get("kind", ""),
                host=d.get("host", "127.0.0.1"), port=int(d["port"]),
                unit_id=int(d.get("unit_id", 1)), registers=regs,
                limits=limits, sim=d.get("sim") or {},
            )
        )
    db_path = Path(app.get("db_path", "data/scada.db"))
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    return AppConfig(
        host=app.get("host", "127.0.0.1"),
        port=int(app.get("port", 8000)),
        db_path=db_path,
        poll_interval_s=float(app.get("poll_interval_s", 1.0)),
        request_timeout_s=float(app.get("request_timeout_s", 1.0)),
        fail_threshold=int(app.get("fail_threshold", 2)),
        reconnect_backoff_s=list(app.get("reconnect_backoff_s", [0.5, 1, 2, 4])),
        retention_days=int(app.get("retention_days", 7)),
        startup_inhibit_s=float(app.get("startup_inhibit_s", 20)),
        sim=raw.get("simulator") or {},
        devices=devices,
        demo_users=raw.get("demo_users") or [],
    )
