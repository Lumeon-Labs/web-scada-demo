# Web SCADA demo - live machine monitoring in a browser

> A portfolio demo by Mars. Everything here is fictional: the machines, the numbers and the
> "Plant Monitor" branding are made up. Written from scratch, no customer data.

**The problem.** On many shop floors the only way to know what a machine is doing is to walk up
and read its panel. Nobody sees the oven drifting hot until a tray of scrap comes out, a cable
that fell out of a switch is discovered an hour later, and "what was the pressure at 3 a.m.?"
has no answer. **The after-picture:** every machine shows up as one card on any browser on the
plant network - green, stopped, red, or "comm lost". Limits you set raise an alarm the moment a
value crosses them, someone acknowledges it by name, and every reading is kept so a quality
engineer can pick a time range, look at the curve and download it as a CSV. If a device stops
answering, the screen says so, the gap is logged, and the system reconnects by itself.

![Overview](docs/overview.png)

## What it does

| Page | What you get |
|---|---|
| **Overview** | One card per machine: running / stopped / alarm / comm lost, temperature, pressure, motor current, production count, last-update time, active alarms. Updates every second over WebSocket. |
| **Machine detail** | Live 15-minute trends with the alarm limits drawn in, history query for any time range (raw or averaged), min/avg/max, communication gaps, **CSV export**. |
| **Alarms** | High / low limits, device fault, communication lost. Active list with **acknowledge** (who and when), full history with durations. Low limits are inhibited while a machine is deliberately stopped. |
| **Settings** | Edit alarm limits in the browser (stored in SQLite, effective immediately). Operator vs. Admin roles. Demo-only fault injector. |

Also: link-loss detection (a device that stops answering turns the card to "comm lost", the gap is
written to a log table and shaded on the charts, polling backs off and reconnects automatically),
hysteresis on alarms so values hovering around a limit do not chatter, and a register map that is
a YAML file rather than code.

![Machine detail](docs/machine-detail.png)

| Comm lost, gap logged | Active alarms |
|---|---|
| ![Comm lost](docs/comm-lost.png) | ![Alarms](docs/alarms-active.png) |

![Alarm history](docs/alarms-history.png)

![Settings](docs/settings.png)

## Run it (Windows, Python 3.12)

```bat
python -m pip install -r requirements.txt
python run.py
```

Open <http://127.0.0.1:8000>. That is all: the three fake machines start inside the same process
as real **Modbus TCP servers** on `127.0.0.1:15021-15023`, and the app polls them over the wire
exactly as it would poll a PLC. A fresh database is pre-filled with 40 minutes of history so the
charts are not empty. Use `python run.py --port 8080` if 8000 is taken.

**Demo logins (demo-only, shipped in this repo, never use them for anything real):**

| User | Password | Role |
|---|---|---|
| `operator` | `operator-demo` | view, acknowledge alarms |
| `admin` | `admin-demo` | everything above + edit limits, fault injector |

Without logging in the pages are read-only. Passwords are stored as salted scrypt hashes; sessions
are HMAC-signed, expiring, HTTP-only cookies.

**Things to try**
1. *Settings -> Simulator controls* (admin): "Cooling failure" on the oven. Within seconds its card
   goes red, a toast pops up, and the alarm shows under *Alarms*. Acknowledge it as operator.
2. "Pull network cable" on the chiller: card turns dark "comm lost", values are greyed out, the
   live chart shades the gap; about 30 s later the device is back and the gap is closed in the log.
3. Lower a high limit below the current value in *Settings* -> instant alarm. Raise it -> it clears.
4. Machine detail -> *History & export* -> pick "Last 6 hours" -> *Download CSV*.

The simulator also injects a random fault every 60-110 s on its own, so an unattended screen
keeps showing realistic behaviour.

## Architecture

```mermaid
flowchart LR
    subgraph Plant["Plant floor (here: simulator)"]
        M1["Line 1 Press<br/>Modbus TCP :15021"]
        M2["Line 1 Oven<br/>Modbus TCP :15022"]
        M3["Line 2 Chiller<br/>Modbus TCP :15023"]
    end
    subgraph App["FastAPI process"]
        P["Pollers (1 per device)<br/>decode, scale, reconnect"]
        MON["Monitor<br/>alarm engine, state"]
        DB[("SQLite<br/>readings, alarms,<br/>gaps, limits, users")]
        API["REST + WebSocket"]
    end
    UI["Browser<br/>vanilla JS + canvas charts"]
    M1 & M2 & M3 -- "holding registers" --> P
    P --> MON --> DB
    MON -- "snapshots / alarm events" --> API
    DB --> API
    API <-- "HTTP + WS" --> UI
```

```
 [Modbus TCP devices] --read--> [Poller x N] --> [Monitor + AlarmEngine] --> [SQLite]
                                    |                    |                     |
                          link lost? reconnect           +--> [Hub] --WS--> [Browser]
                                                                 REST <--------+
```

| Module | Job |
|---|---|
| `scada/registers.py` | Register map entries; decode/encode (int16/uint16/int32/uint32, scale, offset, word order); read planning. |
| `scada/poller.py` | One async task per device: Modbus read, failure counting, "comm lost" after N misses, stepped-backoff reconnect. |
| `scada/alarms.py` | Pure alarm logic: high/low with hysteresis, low-limit inhibit while stopped, device fault, comm lost. |
| `scada/monitor.py` | Glue: stores readings, persists alarm events, builds snapshots, pushes to WebSocket clients. |
| `scada/db.py` | SQLite (WAL): readings, alarms, comm gaps, limit overrides, users; bucket-averaged history queries; retention pruning. |
| `scada/simulator.py` | Fake plant: mean-reverting physical model per machine, real pymodbus servers, random fault scheduler. |
| `scada/app.py` | FastAPI app: REST API, WebSocket, static UI, auth. |
| `scada/static/` | Single-page UI: plain HTML/CSS/JS, hand-written canvas chart (no CDN, no framework). |

### Register map = configuration

`config/devices.yaml` describes each register once - address, type, scale, unit, alarm hysteresis -
and which devices use which map. Changing it needs no code change:

```yaml
register_maps:
  standard:
    - {name: temperature,   address: 0, type: int16,  scale: 0.1,  unit: "°C", deadband: 1.0}
    - {name: pressure,      address: 1, type: uint16, scale: 0.01, unit: bar}
    - {name: production_count, address: 4, type: uint32, word_order: big}
devices:
  - id: oven1
    name: Line 1 Oven
    host: 127.0.0.1
    port: 15022
    unit_id: 1
    register_map: standard
    limits:
      temperature: {low: 170, high: 195}
```

Set `simulator.enabled: false` and point `host`/`port` at real devices to monitor them instead.
(For convenience the simulator reuses the same map to encode its values; a real PLC obviously
does not care what is in the YAML.)

### REST API (all JSON unless noted)

`GET /api/state` - `GET /api/config` - `GET /api/machines/{id}/history?tag=&minutes=|start=&end=` -
`GET /api/machines/{id}/export.csv` (CSV) - `GET /api/machines/{id}/gaps` -
`GET /api/alarms?status=active|history` - `POST /api/alarms/{id}/ack` (operator) -
`PUT /api/limits/{id}/{tag}` (admin) - `POST /api/sim/inject` (admin, demo) -
`POST /api/login`, `/api/logout`, `GET /api/me` - `WS /ws` - interactive docs at `/docs`.

## Tests

```bat
python -m pytest
```

47 tests: register decoding / scaling / word order / round-trips, alarm logic (limits, hysteresis,
inhibit, fault, comm lost), poller reconnect behaviour (scripted fake client **and** a real Modbus
TCP server that is killed and restarted), auth, and an API smoke test that boots the whole stack
(simulator + pollers + SQLite + WebSocket), breaches a limit, acknowledges, exports CSV and drops a
device off the network.

To regenerate the screenshots (needs `python -m pip install playwright`; uses the installed Edge):

```bat
python run.py --port 8000
python scripts/capture_screenshots.py http://127.0.0.1:8000
```

## What a real deployment would change

This is a demo, deliberately small. For a real plant I would change:

- **Register map** - take it from the PLC vendor's documentation (addresses, data types, scaling,
  word order, bit-packed status words); add per-device maps, write/command registers if needed.
- **Physical layer** - Modbus RTU over RS-485 (serial gateway or direct COM port) in addition to
  Modbus TCP; pymodbus supports both, only the client factory in `poller.py` changes. Mixed
  fleets (OPC UA, Siemens S7, EtherNet/IP) slot in as further poller types.
- **Running it** - as a Windows service (NSSM / `pywin32`) or a Linux `systemd` unit with restart-on-
  failure and log rotation; the simulator switched off.
- **Security** - HTTPS behind a reverse proxy (nginx / Caddy / IIS), real user management
  (change password, lockout, audit log of limit changes and acknowledgements), network
  segmentation between OT and office LAN, secrets from the environment.
- **Data** - PostgreSQL or TimescaleDB instead of SQLite for many devices / long retention,
  downsampled long-term tables, backups, report export (PDF / Excel / OEE).
- **Alarms** - priorities, shelving, escalation by e-mail / SMS / Line / Teams, shift-based
  acknowledgement rules.
- **Scale and resilience** - several workers or a separate collector service, store-and-forward when
  the database is down, per-device poll rates, watchdog and health endpoint monitoring.

## Honest limits of this demo

Single process, SQLite, plain HTTP, one built-in chart type, no write-back to machines, no
user-management UI, English only. Pollers read one device at a time over one TCP connection each,
which is plenty for dozens of devices but would be re-thought for thousands of tags.

## Need this for your plant?

The real version reads your PLCs and meters (Modbus TCP/RTU, Mitsubishi MC Protocol),
stores the history in your database and sends a daily Excel report.
I take paid integration work (remote, hourly or per project).

Contact: <https://mars-industrial.pages.dev/#contact> (the site is in Traditional Chinese)

## License

MIT - see [LICENSE](LICENSE). Copyright (c) 2026 Mars.
