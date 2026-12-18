"""API smoke test: boots the whole app (simulator + pollers + SQLite) in-process."""
import time

import pytest
from fastapi.testclient import TestClient

from scada.app import create_app


def wait_for(predicate, timeout=8.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        got = predicate()
        if got:
            return got
        time.sleep(step)
    raise AssertionError("condition not met in time")


@pytest.fixture
def client(cfg):
    with TestClient(create_app(cfg)) as c:
        wait_for(lambda: all(d["ts"] for d in c.get("/api/state").json()["devices"]))
        yield c


def login(client, user, pw):
    return client.post("/api/login", json={"username": user, "password": pw})


def test_health_config_and_state(client):
    assert client.get("/api/health").json()["devices"] == 3
    cfgj = client.get("/api/config").json()
    assert [d["name"] for d in cfgj["devices"]] == ["Line 1 Press", "Line 1 Oven", "Line 2 Chiller"]
    st = client.get("/api/state").json()
    press = st["devices"][0]
    assert press["status"] == "running"
    assert 40 < press["values"]["temperature"]["value"] < 70


def test_index_and_static_served(client):
    assert "Plant Monitor" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200


def test_login_roles_and_bad_password(client):
    assert login(client, "admin", "wrong").status_code == 401
    r = login(client, "operator", "operator-demo")
    assert r.json() == {"user": "operator", "role": "operator"}
    assert client.get("/api/me").json()["role"] == "operator"
    client.post("/api/logout")
    assert client.get("/api/me").json()["user"] is None


def test_operator_cannot_change_limits_admin_can(client):
    body = {"low": 20, "high": 75}
    assert client.put("/api/limits/press1/temperature", json=body).status_code == 401
    login(client, "operator", "operator-demo")
    assert client.put("/api/limits/press1/temperature", json=body).status_code == 403
    login(client, "admin", "admin-demo")
    assert client.put("/api/limits/press1/temperature", json=body).status_code == 200
    assert client.put("/api/limits/press1/temperature", json={"low": 90, "high": 10}).status_code == 422
    lim = client.get("/api/config").json()["devices"][0]["limits"]["temperature"]
    assert lim == {"low": 20, "high": 75}


def test_limit_breach_raises_alarm_ack_and_clears(client):
    login(client, "admin", "admin-demo")
    # drop the high limit below the live temperature -> must alarm
    client.put("/api/limits/press1/temperature", json={"low": 0, "high": 10})
    alarm = wait_for(lambda: next((a for a in client.get("/api/alarms?status=active").json()
                                   if a["kind"] == "high" and a["device"] == "press1"), None))
    assert "HIGH" in alarm["message"]
    assert client.get("/api/state").json()["devices"][0]["status"] == "alarm"
    # acknowledge needs login (a fresh client has none) and works only once
    assert client.post(f"/api/alarms/{alarm['id']}/ack").status_code == 200
    assert client.post(f"/api/alarms/{alarm['id']}/ack").status_code == 409
    # restore sane limits: alarm leaves "active", shows up in history
    client.put("/api/limits/press1/temperature", json={"low": 30, "high": 70})
    wait_for(lambda: not [a for a in client.get("/api/alarms?status=active").json() if a["kind"] == "high"])
    hist = client.get("/api/alarms?status=history").json()
    assert any(a["id"] == alarm["id"] and a["acked"] == 1 and a["acked_by"] == "admin" for a in hist)


def test_ack_requires_login(client):
    assert client.post("/api/alarms/1/ack").status_code == 401


def test_history_and_csv_export(client):
    wait_for(lambda: len(client.get("/api/machines/press1/history?tag=temperature&minutes=5").json()["points"]) >= 3)
    h = client.get("/api/machines/press1/history?tag=temperature&minutes=5").json()
    assert h["unit"] == "°C" and len(h["points"]) >= 2
    assert client.get("/api/machines/nope/history?tag=temperature").status_code == 404
    assert client.get("/api/machines/press1/history?tag=bogus").status_code == 404
    r = client.get("/api/machines/press1/export.csv")
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    lines = r.text.strip().splitlines()
    assert lines[0] == "timestamp_utc,epoch_s,temperature,pressure,motor_current,state,production_count"
    assert len(lines) >= 3 and lines[1].count(",") == 6
    assert lines[1].split(",")[-2] == "1"  # state column is a clean integer


def test_comm_drop_is_detected_logged_and_recovers(client):
    login(client, "admin", "admin-demo")
    r = client.post("/api/sim/inject", json={"device": "oven1", "fault": "comm_drop", "duration_s": 2.5})
    assert r.status_code == 200

    def oven():
        return next(d for d in client.get("/api/state").json()["devices"] if d["id"] == "oven1")

    wait_for(lambda: oven()["status"] == "comm_lost", timeout=10)
    active = client.get("/api/alarms?status=active&device=oven1").json()
    assert any(a["kind"] == "comm_lost" for a in active)
    wait_for(lambda: oven()["status"] in ("running", "alarm"), timeout=15)
    gaps = client.get("/api/machines/oven1/gaps").json()
    assert gaps and gaps[-1]["end"] is not None  # the outage was logged and closed
    # other machines were never affected
    others = [d for d in client.get("/api/state").json()["devices"] if d["id"] != "oven1"]
    assert all(d["status"] != "comm_lost" for d in others)


def test_websocket_pushes_snapshots(client):
    with client.websocket_connect("/ws") as ws:
        first = ws.receive_json()
        assert first["type"] == "snapshot" and len(first["devices"]) == 3
        second = ws.receive_json()  # live updates keep coming
        assert second["type"] in ("snapshot", "alarm")
