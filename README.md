# Live Cursor Tracking Backend

Real-time, multi-user cursor sharing for a collaborative workspace. Built with
**Flask** + **Flask-SocketIO** (WebSocket transport), scaled horizontally across
multiple replicas through a **Redis** message queue + Redis-backed shared state.

> Status: Phases **0** (scaffolding), **1** (core real-time cursor tracking),
> **2** (workspaces/rooms + join snapshot), **3** (reconnection, grace window,
> stale-cursor TTL, hardened validation), **4** (horizontal scaling: Redis
> message queue + Redis-backed registry, Docker/Compose + Nginx) and **6**
> (demo client + load test) are implemented. See
> [`iterative_plan.md`](iterative_plan.md) for the full roadmap.

## Project structure

```
app/
  __init__.py     # package marker
  config.py       # env-driven configuration
  identity.py     # userId + color/label assignment
  state.py        # RoomRegistry (in-memory) + RedisRoomRegistry (Phase 4) + factory
  events.py       # Socket.IO event handlers (cursor tracking)
  server.py       # Flask + Socket.IO application factory (Redis message queue)
client/
  index.html      # demo page
  styles.css
  client.js       # connects, streams moves, renders cursors, auto-reconnect+backoff
tests/
  test_phase1_events.py
  test_phase2_rooms.py
  test_phase3_reconnect.py
  test_phase4_redis.py     # Redis-backed registry (via fakeredis)
scripts/
  load_test.py    # Phase 6: simulate 100+ concurrent cursor users
Dockerfile
docker-compose.yml         # redis + 2 app replicas + nginx (Phase 4)
deploy/
  nginx.conf      # sticky sessions + WebSocket upgrade
run.py            # development entry point
requirements.txt
.env.example
```

## Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

## Run

```powershell
python run.py
```

Then open <http://localhost:5000> in **two browser tabs** and move your mouse —
each tab sees the other's cursor move in real time. Add
`?workspace=<id>` to the URL (e.g. <http://localhost:5000/?workspace=team-b>) to
join an isolated workspace; only tabs in the same workspace see each other.

## Event contract

Connection handshake — the client passes these via the Socket.IO `auth` payload
(query-string fallback):

| Key           | Purpose                                                        |
| ------------- | ------------------------------------------------------------- |
| `workspaceId` | Room to join (defaults to `DEFAULT_WORKSPACE`, i.e. `lobby`)   |
| `clientId`    | Stable, browser-persisted id so reconnects resume identity    |

| Direction        | Event                | Payload                                                       |
| ---------------- | -------------------- | ------------------------------------------------------------ |
| Client → Server  | `cursor_move`        | `{ x, y }`                                                   |
| Client → Server  | `heartbeat`          | _(none)_ — refreshes server-side last-seen                  |
| Server → sender  | `session_welcome`    | `{ userId, clientId, color, label, workspaceId, reconnected }` |
| Server → sender  | `workspace_snapshot` | `{ workspaceId, cursors: [ { userId, color, label, x, y } ] }` |
| Server → room    | `user_join`          | `{ userId, color, label }`                                   |
| Server → room    | `cursor_update`      | `{ userId, x, y, color, label }`                             |
| Server → room    | `user_left`          | `{ userId }` (after the reconnection grace window / TTL)     |

Broadcasts are scoped to the sender's workspace room and exclude the originating
socket (`include_self=False`).

### Session & reconnection model (Phase 2/3)

- **Workspaces** are Socket.IO rooms keyed by `workspaceId`; cursor traffic is
  isolated per workspace. A joining client receives a `workspace_snapshot` of all
  existing cursors so they render immediately.
- **Reconnection** uses the persisted `clientId`. A disconnect starts a
  `RECONNECT_GRACE` window during which the member is preserved; reconnecting with
  the same `clientId` resumes the same identity/position **silently** (no ghost
  user, no join/leave flicker). Only after the window elapses does the server emit
  `user_left`.
- **Stale-cursor cleanup**: a background sweeper reaps members that exceeded the
  grace window or that went silent past `CURSOR_TTL` (zombie sockets). The client
  emits a `heartbeat` every 5 s so idle-but-alive users are never reaped.

## Testing

The full suite (47 tests) runs without a real network, eventlet loop, or Redis
server — the Redis-backed registry tests use an in-memory `fakeredis`:

```powershell
pip install -r requirements.txt   # includes pytest deps (fakeredis, lupa)
pytest
```

| File | Covers |
| ---- | ------ |
| `tests/test_phase1_events.py` | identity, broadcast-to-others, validation, leave |
| `tests/test_phase2_rooms.py`  | workspace isolation, join snapshot, room scoping |
| `tests/test_phase3_reconnect.py` | reconnect grace, stale/zombie reap, coord validation |
| `tests/test_phase4_redis.py`  | Redis-backed registry parity + atomic single-winner eviction |

## Horizontal scaling & multi-server deployment (Phase 4)

A single replica keeps room/cursor state in process. To run **N interchangeable
replicas behind a load balancer** — where replicas can be killed/restarted/
upgraded at any time — set `REDIS_URL`. Redis then serves **both**:

- the **Socket.IO message queue**, so a broadcast on one replica fans out to
  clients connected to every other replica; and
- the **shared cursor registry** (`RedisRoomRegistry`), so any replica can serve
  a join snapshot and resume a reconnecting user's identity.

Selecting the implementation is automatic: `REDIS_URL` empty ⇒ in-process
registry (single server); `REDIS_URL` set ⇒ Redis-backed registry. No code
changes, just configuration.

### One command (Docker Compose)

```powershell
docker compose up --build
```

This starts `redis` + **two** app replicas (`app1`, `app2`) + `nginx` on
<http://localhost:8080>. Open two browser tabs there: even though sticky sessions
may pin each tab to a *different* replica, their cursors sync through Redis.

### Load-balancer requirements

- **Sticky sessions (session affinity).** A Socket.IO connection handshakes over
  HTTP then upgrades to WebSocket; every request for one connection must reach
  the same replica. [`deploy/nginx.conf`](deploy/nginx.conf) uses `ip_hash` (the
  OSS-nginx way to do this). Cross-client delivery still flows through Redis, so
  affinity is not a scaling bottleneck.
- **WebSocket upgrade headers** must be forwarded (`Upgrade`/`Connection`,
  HTTP/1.1) with long read/send timeouts.
- **One eventlet worker per process** — scale *out* with more replicas, not more
  workers per replica. The image runs
  `gunicorn --worker-class eventlet --workers 1`.

### Replica kill / restart / upgrade — client behaviour

When a replica goes away, its sockets drop. The demo client
([`client/client.js`](client/client.js)) is configured for **auto-reconnect with
exponential backoff + jitter** and reconnects (likely to a survivor). Because the
stable `clientId` + identity + last position live in Redis, the user resumes with
no ghost cursor and no lost position — a replica failover looks like an ordinary
brief network drop. The vacated member is cleaned up by whichever replica's
sweeper wins the atomic eviction after the grace window.

## Load testing (Phase 6)

[`scripts/load_test.py`](scripts/load_test.py) spins up many async Socket.IO
clients that stream cursor moves and measure broadcast throughput + one-way
latency.

```powershell
# Self-contained smoke (starts an in-process server):
python scripts/load_test.py --serve --users 100 --duration 12

# Against the scaled stack for representative numbers:
python scripts/load_test.py --url http://localhost:8080 --users 200
```

Useful flags: `--rate` (moves/sec per user), `--workspaces N` (spread users
across rooms), `--transport`, `--ramp` (seconds between connects). The harness
reports connected users, moves sent, updates received, and latency percentiles,
and exits non-zero if the target isn't met.

> Note: under `--serve` the embedded **Werkzeug dev server** puts each WebSocket
> on its own OS thread and saturates around ~100 connections (latency climbs).
> That is a dev-server limit, not the protocol — point the load test at the
> Docker/Compose stack (eventlet workers + replicas) for real throughput.

## Configuration

All configuration is environment-driven (see [`.env.example`](.env.example)):

| Variable               | Default        | Purpose                                            |
| ---------------------- | -------------- | -------------------------------------------------- |
| `HOST` / `PORT`        | `0.0.0.0:5000` | Bind address                                       |
| `SECRET_KEY`           | dev value      | Flask session signing                              |
| `FLASK_DEBUG`          | `0`            | Enable debug/reloader                              |
| `CORS_ALLOWED_ORIGINS` | `*`            | Allowed front-end origins                          |
| `DEFAULT_WORKSPACE`    | `lobby`        | Workspace used when a client supplies none         |
| `RECONNECT_GRACE`      | `10`           | Seconds a disconnected member is held for resume   |
| `CURSOR_TTL`           | `60`           | Seconds before a silent/zombie cursor is reaped    |
| `SWEEP_INTERVAL`       | `5`            | Background sweeper period (seconds)                |
| `MAX_COORD`            | `100000`       | Max accepted `abs(x)`/`abs(y)` for a cursor move   |
| `SWEEPER_ENABLED`      | `true`         | Auto-start the cleanup sweeper (disabled in tests) |
| `REDIS_URL`            | _(empty)_      | Redis message queue **and** shared registry; set to enable multi-server (Phase 4) |
