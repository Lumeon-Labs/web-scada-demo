import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scada.config import load_config  # noqa: E402


def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


@pytest.fixture
def cfg(tmp_path):
    """Default config, but on free ports, a temp DB and a fast poll rate."""
    c = load_config()
    for dev, port in zip(c.devices, free_ports(len(c.devices))):
        dev.port = port
    c.db_path = tmp_path / "test.db"
    c.poll_interval_s = 0.2
    c.request_timeout_s = 0.5
    c.reconnect_backoff_s = [0.1, 0.2]
    c.sim = {**c.sim, "first_fault_after_s": 9999, "backfill_minutes": 0, "seed": 1}
    return c
