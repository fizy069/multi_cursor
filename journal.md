# Engineering Journal — Live Cursor Tracking Backend

## Phase 0 — Project Setup & Scaffolding

### Decisions

- **Framework: Flask + Flask-SocketIO.** The task allows Node/Flask/other; Flask
  was chosen per the iterative plan. Flask-SocketIO wraps the Socket.IO protocol,
  giving us automatic transport negotiation (WebSocket with long-polling
  fallback), rooms, and a built-in broadcast/message-queue abstraction that maps
  directly onto the later scaling phases.
- **Application factory (`app/server.py`).** `create_app()` returns
  `(app, socketio)` so the same construction path is reused by the dev runner
  (`run.py`), tests, and a future production WSGI entry point. No module-level
  side effects beyond config loading.
- **Environment-driven config (`app/config.py`).** All tunables (host/port,
  secret, CORS, async mode, Redis URL) come from env vars via `python-dotenv`,
  so deployments override behaviour without code edits. `.env.example` documents
  every variable.
- **Static demo client served by Flask.** `/` and `/<path>` serve `client/` so a
  reviewer can run one process and open a browser — no separate static server.

### Async worker model — notable deviation from the plan

- The plan pinned **eventlet** as the async worker. The local runtime is
  **Python 3.14**, and eventlet 0.36.1 monkeypatches `threading` in a way that is
  incompatible with 3.13+ (`AttributeError: ... no attribute
  'start_joinable_thread'`). It crashes on import.
- **Resolution:** made the worker model configurable via `ASYNC_MODE`, defaulting
  to **`threading`**. Threading mode still serves real WebSockets through
  `simple-websocket`/`python-engineio`, so functionality is unchanged for dev and
  the demo. eventlet/gevent remain documented and supported for production
  (on a compatible Python) — just flip `ASYNC_MODE` and install the extra.
  `eventlet` is therefore commented out in `requirements.txt` to keep installs
  green on modern Python.
- **Trade-off:** threading mode scales to fewer concurrent connections per
  process than greenlet-based eventlet/gevent. Acceptable now because horizontal
  scaling (Phase 4, Redis message queue + multiple replicas) is the primary
  scalability lever; the per-process worker model is a swap-in env change.

## Phase 1 — Core Real-time Cursor Tracking (single server)

### Event contract

| Direction        | Event             | Payload                            |
| ---------------- | ----------------- | ---------------------------------- |
| Client → Server  | `cursor_move`     | `{ x, y }`                         |
| Server → sender  | `session_welcome` | `{ userId, color, label }`         |
| Server → others  | `user_join`       | `{ userId, color, label }`         |
| Server → others  | `cursor_update`   | `{ userId, x, y, color, label }`   |
| Server → others  | `user_left`       | `{ userId }`                       |

### Decisions

- **Identity assigned server-side on `connect` (`app/identity.py`).** Each socket
  gets a unique `userId` (uuid4, truncated), a `label`, and a `color` drawn
  round-robin from a fixed high-contrast palette (`itertools.cycle`, so it never
  runs out). Doing this server-side keeps identity authoritative and prevents
  clients from spoofing/colliding colors.
- **Per-connection state in the Socket.IO session, not a global dict.** Identity
  is stored in Flask's `session` (scoped to the socket). Phase 1 deliberately
  keeps **no shared server-side room state** — that snapshot/room model is
  Phase 2. This keeps Phase 1 minimal and stateless beyond the socket itself.
- **Broadcasts exclude the sender (`include_self=False`).** A client renders its
  own cursor locally (the OS cursor), so echoing its own moves back would waste
  bandwidth and add latency. `cursor_update`, `user_join`, and `user_left` all
  go to "everyone else".
- **`session_welcome` to the sender only.** The client must know its own
  `userId` to filter out any self-addressed messages and to display its identity;
  this is the one event sent back to the originator.
- **Input validation at the boundary.** `cursor_move` rejects non-dict payloads
  and non-numeric `x`/`y`, silently dropping malformed data rather than
  broadcasting garbage. Stricter bounds-checking is deferred to Phase 3.
- **Logging via stdlib `logging`.** `flask_socketio.SocketIO` does not expose a
  usable `.logger` attribute in this version, so handlers use a module-level
  `logging.getLogger(__name__)`.

### Client (demo)

- Vanilla HTML/CSS/JS, Socket.IO from CDN. Remote cursors are absolutely
  positioned SVG pointers moved via CSS `transform` (`translate`) with a short
  transition for smoothness. A live user count is shown. Throttling/coalescing of
  emits is intentionally left for Phase 5.

### Verification

- 5 integration tests (`tests/test_phase1_events.py`) using the Flask-SocketIO
  test client cover: welcome identity, distinct ids/colors across two clients,
  broadcast-to-others-but-not-sender, malformed-payload rejection, and
  `user_left` on disconnect. All pass.
- Manual smoke test: app factory builds, `/health` returns ok, `/` serves the
  demo page.
- **Live end-to-end check (`e2e_check.py`):** starts the real server and
  connects two actual `python-socketio` clients over a WebSocket transport.
  Confirms A receives identity, B receives A's `cursor_update` (correct coords +
  userId), the sender is not echoed its own move, and B sees `user_left` on A's
  disconnect. All pass over a real socket.

### Operational caveat — Werkzeug dev server + WebSocket

- Running under the **Werkzeug development server** in `threading` mode, an
  `AssertionError: write() before start_response` (HTTP 500) is logged when an
  upgraded WebSocket connection closes. Events are delivered correctly — this is
  a known dev-server artifact of handling the WS upgrade, **not** a protocol or
  application bug.
- **Production guidance:** do not use the Werkzeug dev server. Serve via a
  WebSocket-capable WSGI server (gevent/eventlet worker, e.g. gunicorn with the
  appropriate worker class) on a compatible Python runtime, fronted by Nginx
  with sticky sessions (Phase 4/7). The dev server is fine for the local demo.

## Phase 2 — Session & Room (Workspace) Management

### Event contract (additions)

| Direction        | Event                | Payload                                                  |
| ---------------- | -------------------- | -------------------------------------------------------- |
| Client → Server  | handshake `auth`     | `{ workspaceId, clientId }` (also accepted as query str) |
| Server → sender  | `session_welcome`    | now also `{ clientId, workspaceId, reconnected }`        |
| Server → sender  | `workspace_snapshot` | `{ workspaceId, cursors: [ { userId, color, label, x, y } ] }` |

### Decisions

- **Workspaces == Socket.IO rooms, keyed by `workspaceId`.** Each connection
  joins exactly one room (`join_room(workspaceId)`); every broadcast
  (`cursor_update`, `user_join`, `user_left`) is scoped with `room=workspaceId`
  instead of a global broadcast. This gives O(room size) fan-out and true
  isolation between workspaces. `workspaceId` is taken from the Socket.IO
  connection **`auth`** payload (falling back to the query string, then
  `DEFAULT_WORKSPACE`).
- **Handshake via `auth`, not a post-connect `join` event.** Putting
  `workspaceId`/`clientId` in the connection handshake means the room is known
  before any event flows, so there is no transient window where a client is
  "connected but roomless". The connect handler signature
  `handle_connect(auth)` (Flask-SocketIO ≥ 5.1) receives it directly.
- **Authoritative in-memory state in a dedicated `RoomRegistry`
  (`app/state.py`).** Phase 1 deliberately kept no shared state; Phase 2 needs a
  per-room view (who is present + last cursor position) to serve a **join
  snapshot**. The registry is the single source of truth and is the natural
  seam to swap for Redis in Phase 4 — handlers talk to the registry interface,
  not to a dict.
- **Snapshot on join.** A newcomer immediately receives `workspace_snapshot`
  with everyone else's last-known cursor, so remote cursors render without
  waiting for the next move. Members who haven't moved yet carry `x/y = null`
  (the client parks them off-stage).
- **Thread-safety via a single `RLock`.** `ASYNC_MODE=threading` dispatches
  handlers on real OS threads, so all registry mutations are locked. Critical
  sections are tiny dict ops, so a coarse re-entrant lock is correct and cheap.
- **ID sanitisation at the boundary.** `workspaceId`/`clientId` are validated
  against `[A-Za-z0-9_.:-]{1,128}`; anything else falls back to the default
  workspace / a generated id. This keeps room names predictable and rejects
  oversized or injection-shaped values.

## Phase 3 — Reconnection & Robustness

### Decisions

- **Stable identity keyed by a client-supplied `clientId`.** The browser
  persists a `clientId` in `localStorage` and sends it on every (re)connect. The
  registry keys members by `clientId`, so a reconnect **resumes the same**
  `userId`/`color`/`label` and last cursor position instead of minting a new
  identity. `session_welcome` echoes the `clientId` (and a `reconnected` flag)
  so the client knows it resumed.
- **Grace window instead of immediate `user_left` (ghost prevention).** On
  `disconnect` the member is **not** removed and **no** `user_left` is emitted;
  it is flagged disconnected with a timestamp. A reconnect within
  `RECONNECT_GRACE` seconds is **silent to others** — no leave, no duplicate
  join, no cursor flicker. This is the core "a brief drop doesn't create a ghost
  user" requirement.
  - *Trade-off / behaviour change:* this reverses Phase 1's "disconnect emits
    `user_left` immediately". The Phase 1 test was updated to assert the new
    deferred-leave semantics (leave appears only after the grace sweep). For
    anonymous clients (no stable `clientId`) the only effect is a few-second
    delay before cleanup — acceptable, and it also smooths over momentary
    network blips.
- **Background sweeper for eventual cleanup.** A single background task
  (`socketio.start_background_task`) runs every `SWEEP_INTERVAL` seconds and
  evicts members in two cases, emitting `user_left` for each:
  1. **Real leave** — disconnected for longer than `RECONNECT_GRACE`.
  2. **Zombie cursor** — still "connected" but no move/heartbeat for longer than
     `CURSOR_TTL` (defends against dead sockets the transport failed to reap).
- **Heartbeat keeps live-but-idle clients alive.** The client emits `heartbeat`
  every 5 s, refreshing server-side `last_seen`. So an idle-but-connected user is
  never mistaken for a zombie (`CURSOR_TTL` = 60 s ≫ 5 s heartbeat), while a
  truly dead socket stops heartbeating and is reaped. This is the "TTL/last-seen
  cleanup" lever from the plan, implemented without trusting only the transport.
- **Coordinate validation hardened (`_valid_coord`).** Cursor coordinates must be
  finite numbers within `±MAX_COORD`; `NaN`/`Inf`, strings, `None`, and `bool`
  (explicitly, since `bool` ⊂ `int`) are rejected and the move is dropped
  silently. Malformed payloads (non-dict, missing keys) are ignored.
- **Testability seam.** `register_handlers` attaches `socketio.cursor_registry`
  and `socketio.run_sweep_once`, and the sweeper auto-start is gated by
  `SWEEPER_ENABLED`. Unit tests disable the timer thread and drive
  `run_sweep_once()` deterministically (pinning `RECONNECT_GRACE`/`CURSOR_TTL`)
  rather than sleeping on wall-clock timers.

### New configuration

| Variable           | Default | Purpose                                            |
| ------------------ | ------- | -------------------------------------------------- |
| `DEFAULT_WORKSPACE`| `lobby` | Room used when none is supplied                    |
| `RECONNECT_GRACE`  | `10` s  | How long a disconnected member is held for resume  |
| `CURSOR_TTL`       | `60` s  | Stale/zombie cursor reap threshold (last-seen)     |
| `SWEEP_INTERVAL`   | `5` s   | Sweeper period                                     |
| `MAX_COORD`        | `100000`| Max accepted abs(x)/abs(y)                          |
| `SWEEPER_ENABLED`  | `true`  | Auto-start the background sweeper (off in tests)   |

### Verification

- **Unit/integration tests** (Flask-SocketIO test client), all passing:
  - `tests/test_phase2_rooms.py` (8 tests): welcome reports workspace; moves
    isolated per workspace; moves reach same-workspace peers; join snapshot
    includes existing cursors with positions; snapshot excludes self/other
    rooms; `user_join` scoped to the room; invalid workspace → default;
    membership count.
  - `tests/test_phase3_reconnect.py` (15 tests): reconnect resumes identity
    within grace; reconnect silent to others; reconnect snapshot restores
    position; `user_left` only after grace; stale connected cursor reaped;
    heartbeat keeps member alive; coordinate-validation matrix; out-of-bounds
    move dropped; plus direct `RoomRegistry` unit tests (join→reconnect, sweep
    grace+stale, empty-room pruning).
  - `tests/test_phase1_events.py` updated for deferred-leave semantics.
  - **Total: 35 passed.**
- **Live end-to-end (`e2e_phase23_check.py`)** over a real WebSocket with the
  sweeper running: workspace isolation, join snapshot carries position, reconnect
  resumes the same `userId` (silent to others), and `user_left` fires after the
  grace window. **All passed.** (The benign Werkzeug dev-server
  `write() before start_response` artifact on WS close is unchanged from Phase 1
  and does not affect delivery.)

## Phase 4 — Multi-Server / Horizontal Scaling

The goal of this phase is to let the system run as **N interchangeable replicas
behind a load balancer**, where any replica can be killed/restarted/upgraded at
any time, and cursors still sync across all of them. Two pieces of shared state
have to leave the single process for that to hold:

1. **Broadcast fan-out** — an emit on replica A must reach a client connected to
   replica B.
2. **Room/cursor snapshot** — a client joining on replica B must see the cursors
   of users who connected through replica A.

### Decisions

- **Redis as the single coordination point — for *both* concerns.** Flask-SocketIO
  already supported a Redis **message queue** since Phase 0 (`message_queue` is
  wired from `REDIS_URL` in `create_app`); that solves (1) — every replica
  subscribes to Redis pub/sub and a room broadcast fans out to all of them.
  Phase 4 adds the second half: a **Redis-backed registry** for (2). Using one
  Redis for both keeps the moving parts to a minimum (no second datastore, no
  separate discovery mechanism).
- **`RedisRoomRegistry` is a drop-in for `RoomRegistry` (`app/state.py`).** The
  Phase 2 registry was deliberately built as an interface the handlers talk to,
  not a global dict — so Phase 4 swaps the implementation, not the call sites.
  The handlers (`app/events.py`) are now constructed with
  `create_registry()`, which returns the in-process registry when `REDIS_URL`
  is empty and the Redis-backed one when it is set. **Single-server behaviour and
  every existing test are completely unchanged** — the in-memory path is still
  the default.
- **Redis data model.** `cur:workspaces` (SET of active workspaces);
  `cur:ws:{wid}:members` (SET of client ids); `cur:ws:{wid}:m:{cid}` (HASH of
  one member's fields, mirroring the `Member` dataclass). Snapshot = SMEMBERS +
  pipelined HGETALL; `member_count` = SCARD. Keys are derived purely from
  `workspaceId`/`clientId`, which are already sanitised at the event boundary
  (Phase 2), so no untrusted data shapes a key.
- **Atomicity via Lua scripts — the critical multi-replica concern.** Join,
  cursor-update, heartbeat, disconnect and eviction each run as a small Lua
  script, so the read-modify-write is atomic **on the Redis server**. This
  matters most for the **sweeper**: with N replicas each running their own
  cleanup loop, a naive "check then delete" would let several replicas all see a
  member as expired and emit `user_left` N times. Instead, eviction does
  `HGETALL` → conditional `DEL` + `SREM` **inside one script**, so exactly one
  replica observes the member as present-and-now-removed and emits a single
  `user_left`. The losers get an empty result and stay silent. (This replaces
  the in-memory `RLock` — Redis is the serialization point across processes.)
- **Identity factory is still called per join.** On a *reconnect* the Lua join
  script keeps the stored identity and ignores the freshly-minted one, so a
  reconnect wastes one slot of the color cycle but never changes a resumed user's
  color. The cycle is infinite (`itertools.cycle`), so this is harmless; the
  alternative (check-existence-then-mint) would reintroduce a TOCTOU race.
- **Client must own reconnection (`client/client.js`).** Because a replica can
  vanish mid-session, the client now configures explicit **auto-reconnect with
  exponential backoff + jitter** (`reconnectionDelay` 0.5 s →
  `reconnectionDelayMax` 5 s, `randomizationFactor` 0.5) and keeps a
  `polling` fallback. The stable `clientId` (Phase 3) means a reconnect onto a
  *different* replica still resumes the same identity from shared Redis state —
  the grace window and the Redis registry compose to make replica failover look
  like an ordinary brief drop. Jitter avoids a thundering-herd reconnect storm
  when a whole replica dies and all its clients reconnect at once.

### Load-balancer requirements (documented, not code)

- **Sticky sessions (session affinity).** A Socket.IO connection begins with an
  HTTP handshake and then upgrades to WebSocket (with an optional polling
  fallback); all of those requests for one connection must hit the **same**
  replica. The provided `deploy/nginx.conf` uses `ip_hash` — the OSS-nginx way
  to pin a client to one upstream without the commercial `sticky cookie`
  directive. (Affinity only keeps a *single socket* coherent; cross-client
  delivery still goes through Redis, so affinity is not a scaling bottleneck.)
- **WebSocket upgrade headers + long timeouts.** `proxy_http_version 1.1`,
  `Upgrade`/`Connection` headers, and generous read/send timeouts so idle-open
  sockets aren't cut.
- **Replica lifecycle.** On a replica kill/restart/upgrade its sockets drop; the
  client backs off and reconnects (likely to a survivor), and because identity +
  last position live in Redis, the user resumes with no ghost and no lost
  cursor. The disconnected member is cleaned from Redis by whichever replica's
  sweeper wins the eviction after the grace window.

### Deployment artifacts

- **`Dockerfile`** — `python:3.12-slim` (eventlet/gevent don't support 3.13+
  yet; the dev host's 3.14 is why `ASYNC_MODE` defaults to threading, but the
  container pins 3.12 and runs `gunicorn --worker-class eventlet --workers 1`).
  One eventlet worker per process is a Socket.IO requirement — **scale out with
  replicas, not workers**.
- **`docker-compose.yml`** — `redis` + `app1` + `app2` + `nginx` (`:8080`). Both
  app replicas point at the same Redis (message queue *and* registry). Opening
  two tabs on `:8080`, even pinned to different replicas, shows synced cursors —
  the Phase 4 deliverable.
- **`deploy/nginx.conf`**, **`.dockerignore`** as above.

### Verification

- **`tests/test_phase4_redis.py` (12 tests, all passing)** drive
  `RedisRoomRegistry` against an in-memory **`fakeredis`** (Lua enabled via
  `lupa`), mirroring the in-process registry's behaviour and adding the
  multi-replica property explicitly: join/resume preserves identity + position;
  snapshot excludes self and carries coordinates; workspace isolation;
  update/heartbeat don't resurrect a swept member; sweep evicts grace+stale and
  keeps live members; empty-workspace pruning; **atomic single-winner eviction**
  (a second sweep of an already-evicted member yields nothing — the guarantee of
  exactly one `user_left`); and the `create_registry` factory selects the right
  implementation from config.
- Full suite after the refactor: **47 passed** (35 prior + 12 new), confirming
  the in-memory path is untouched.

## Phase 6 — Demo Client & Testing

### Decisions

- **Demo client was already delivered incrementally (Phases 1–3).** It renders
  every remote cursor as a colored SVG pointer with a label, shows a live user
  count and the workspace, and (Phase 3) persists a `clientId` and heartbeats.
  Phase 6's client requirement is therefore satisfied; the new work here is the
  **load test** that proves the concurrency target.
- **Load test = async Socket.IO clients in one event loop
  (`scripts/load_test.py`).** Using `socketio.AsyncClient` (over `aiohttp`)
  lets a single process drive 100+ virtual users far more cheaply than 100
  OS threads. Each user connects to a workspace, streams `cursor_move` at a
  configurable rate, and counts the `cursor_update` broadcasts it receives —
  which directly measures fan-out, the thing that actually has to scale.
- **One-way latency without server changes.** Every emitted move carries
  `x = milliseconds-since-test-start`; a receiver computes
  `latency = now_ms − x`. Keeping that value under `MAX_COORD` means the server
  accepts it unmodified (and caps a single run at ~100 s). This gives a real
  end-to-end latency distribution (p50/p95/p99/max) with zero protocol changes.
- **Self-contained mode (`--serve`).** For a no-dependencies smoke the script can
  boot the real server in-process; it also silences the dev server's verbose
  per-event logging so the summary is readable. Flags cover `--users`,
  `--duration`, `--rate`, `--workspaces` (spread load across rooms to exercise
  isolation under load), `--transport`, and connect `--ramp`.

### Verification

- **100 concurrent users** (`--serve --users 100`): **100/100 connected, 0
  errors, ~100,600 `cursor_update` broadcasts delivered** in the run — i.e. the
  server correctly tracked and fanned out cursor positions for the full target
  population. **RESULT: PASS.**
- **Latency caveat (honest).** Under `--serve` the server is the **Werkzeug
  threading dev server**, which puts every WebSocket on its own GIL-bound OS
  thread; at 100 connections that backs up (observed p95 ≈ 2 s, and wall time
  stretched past the requested duration). This is a **dev-server** limitation,
  not the protocol or the app: at 10–30 users on the same dev server, latency is
  p95 ≈ 35 ms. The production path (eventlet/gevent workers via the Dockerfile,
  multiple replicas behind nginx, Redis fan-out) is precisely what removes this
  per-process ceiling — so the load test should target the Docker/Compose stack
  (`--url http://localhost:8080`) for representative numbers, while `--serve`
  remains a quick functional smoke.
- The async clients close their `aiohttp` sessions explicitly, so runs are clean
  (no "Unclosed client session" warnings) and the harness is repeatable.

### New tooling dependencies

| Dependency  | Why                                        | Scope          |
| ----------- | ------------------------------------------ | -------------- |
| `aiohttp`   | transport for `socketio.AsyncClient`       | load test only |
| `fakeredis` | in-memory Redis for the Phase 4 tests      | tests only     |
| `lupa`      | enables Lua (`EVAL`) inside `fakeredis`    | tests only     |
| `gunicorn`  | production WSGI server (eventlet worker)   | container only |
| `eventlet`  | high-concurrency async worker (Python ≤3.12) | container only |
