# Live Cursor Tracking Backend

Real-time, multi-user cursor sharing for a collaborative workspace. Built with
**Flask** + **Flask-SocketIO** (WebSocket transport via **eventlet**), with a
path to horizontal scaling through a **Redis** message queue.

> Status: **Phase 0** (scaffolding), **Phase 1** (core real-time cursor
> tracking), **Phase 2** (workspaces/rooms + join snapshot) and **Phase 3**
> (reconnection, grace window, stale-cursor TTL, hardened validation) are
> implemented. See [`iterative_plan.md`](iterative_plan.md) for the full roadmap.

## Project structure

```
app/
  __init__.py     # package marker
  config.py       # env-driven configuration
  identity.py     # userId + color/label assignment
  state.py        # RoomRegistry: per-workspace members + cursor state (Phase 2/3)
  events.py       # Socket.IO event handlers (cursor tracking)
  server.py       # Flask + Socket.IO application factory
client/
  index.html      # demo page
  styles.css
  client.js       # connects, streams cursor moves, renders remote cursors
tests/
  test_phase1_events.py
  test_phase2_rooms.py
  test_phase3_reconnect.py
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

```powershell
pip install pytest
pytest
```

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
| `REDIS_URL`            | _(empty)_      | Redis message queue for multi-server (Phase 4)     |
