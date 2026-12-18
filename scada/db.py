"""SQLite storage: readings, alarms, comm gaps, limit overrides, users."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    ts REAL NOT NULL, device TEXT NOT NULL, tag TEXT NOT NULL, value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_readings ON readings (device, tag, ts);
CREATE TABLE IF NOT EXISTS alarms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL, tag TEXT, kind TEXT NOT NULL,
    message TEXT NOT NULL, value REAL, threshold REAL,
    raised_at REAL NOT NULL, cleared_at REAL,
    acked INTEGER NOT NULL DEFAULT 0, acked_by TEXT, acked_at REAL
);
CREATE INDEX IF NOT EXISTS ix_alarms ON alarms (cleared_at, raised_at);
CREATE TABLE IF NOT EXISTS comm_gaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL, start_ts REAL NOT NULL, end_ts REAL, reason TEXT
);
CREATE TABLE IF NOT EXISTS limits (
    device TEXT NOT NULL, tag TEXT NOT NULL, low REAL, high REAL,
    updated_by TEXT, updated_at REAL, PRIMARY KEY (device, tag)
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, role TEXT NOT NULL, pw_hash TEXT NOT NULL
);
"""


class Database:
    """Thin synchronous wrapper. Writes are tiny, so the event loop calls it directly."""

    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    # -- generic helpers -------------------------------------------------
    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    # -- readings --------------------------------------------------------
    def add_readings(self, ts: float, device: str, values: dict[str, float]) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT INTO readings (ts, device, tag, value) VALUES (?,?,?,?)",
                [(ts, device, tag, float(v)) for tag, v in values.items()],
            )
            self.conn.commit()

    def history(self, device: str, tag: str, start: float, end: float, max_points: int = 600):
        """Return [(ts, avg, min, max)], bucket-averaged to at most ~max_points rows."""
        span = max(end - start, 1.0)
        bucket = max(span / max_points, 0)
        if bucket < 1.5:  # raw resolution
            rows = self.query(
                "SELECT ts, value, value, value FROM readings "
                "WHERE device=? AND tag=? AND ts BETWEEN ? AND ? ORDER BY ts",
                (device, tag, start, end),
            )
            return [(r[0], r[1], r[2], r[3]) for r in rows], 0.0
        rows = self.query(
            "SELECT AVG(ts), AVG(value), MIN(value), MAX(value) FROM readings "
            "WHERE device=? AND tag=? AND ts BETWEEN ? AND ? "
            "GROUP BY CAST((ts - ?) / ? AS INTEGER) ORDER BY 1",
            (device, tag, start, end, start, bucket),
        )
        return [(r[0], r[1], r[2], r[3]) for r in rows], bucket

    def export_rows(self, device: str, start: float, end: float):
        return self.query(
            "SELECT ts, tag, value FROM readings WHERE device=? AND ts BETWEEN ? AND ? ORDER BY ts",
            (device, start, end),
        )

    def prune(self, older_than_ts: float) -> int:
        cur = self.execute("DELETE FROM readings WHERE ts < ?", (older_than_ts,))
        return cur.rowcount

    # -- alarms ----------------------------------------------------------
    def insert_alarm(self, device, tag, kind, message, value, threshold, raised_at) -> int:
        cur = self.execute(
            "INSERT INTO alarms (device, tag, kind, message, value, threshold, raised_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (device, tag, kind, message, value, threshold, raised_at),
        )
        return int(cur.lastrowid)

    def clear_alarm(self, alarm_id: int, ts: float) -> None:
        self.execute("UPDATE alarms SET cleared_at=? WHERE id=?", (ts, alarm_id))

    def ack_alarm(self, alarm_id: int, user: str, ts: float) -> bool:
        cur = self.execute(
            "UPDATE alarms SET acked=1, acked_by=?, acked_at=? WHERE id=? AND acked=0",
            (user, ts, alarm_id),
        )
        return cur.rowcount > 0

    def alarms(self, active: bool, device: str | None = None, limit: int = 200):
        where = "cleared_at IS NULL" if active else "cleared_at IS NOT NULL"
        params: list = []
        if device:
            where += " AND device=?"
            params.append(device)
        params.append(limit)
        return self.query(
            f"SELECT * FROM alarms WHERE {where} ORDER BY raised_at DESC LIMIT ?", tuple(params)
        )

    def close_open_alarms(self, ts: float) -> None:
        """After a restart nothing is trustworthy: close whatever was left open."""
        self.execute("UPDATE alarms SET cleared_at=? WHERE cleared_at IS NULL", (ts,))
        self.execute("UPDATE comm_gaps SET end_ts=? WHERE end_ts IS NULL", (ts,))

    # -- comm gaps -------------------------------------------------------
    def open_gap(self, device: str, ts: float, reason: str) -> int:
        cur = self.execute(
            "INSERT INTO comm_gaps (device, start_ts, reason) VALUES (?,?,?)", (device, ts, reason)
        )
        return int(cur.lastrowid)

    def close_gap(self, gap_id: int, ts: float) -> None:
        self.execute("UPDATE comm_gaps SET end_ts=? WHERE id=?", (ts, gap_id))

    def gaps(self, device: str, start: float, end: float):
        return self.query(
            "SELECT * FROM comm_gaps WHERE device=? AND start_ts<=? AND COALESCE(end_ts, ?)>=? "
            "ORDER BY start_ts",
            (device, end, end, start),
        )

    # -- limits ----------------------------------------------------------
    def limit_overrides(self) -> dict[tuple[str, str], tuple[float | None, float | None]]:
        return {(r["device"], r["tag"]): (r["low"], r["high"]) for r in self.query("SELECT * FROM limits")}

    def set_limit(self, device: str, tag: str, low, high, user: str) -> None:
        self.execute(
            "INSERT INTO limits (device, tag, low, high, updated_by, updated_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(device, tag) DO UPDATE SET low=excluded.low, high=excluded.high, "
            "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (device, tag, low, high, user, time.time()),
        )

    # -- users -----------------------------------------------------------
    def get_user(self, username: str):
        rows = self.query("SELECT * FROM users WHERE username=?", (username,))
        return rows[0] if rows else None

    def upsert_user(self, username: str, role: str, pw_hash: str) -> None:
        self.execute(
            "INSERT INTO users (username, role, pw_hash) VALUES (?,?,?) "
            "ON CONFLICT(username) DO UPDATE SET role=excluded.role, pw_hash=excluded.pw_hash",
            (username, role, pw_hash),
        )

    def count_users(self) -> int:
        return int(self.query("SELECT COUNT(*) FROM users")[0][0])
