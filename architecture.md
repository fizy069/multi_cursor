# Live Cursor Tracking Backend — Codebase Explanation

This document explains how the project works, the design decisions behind it,
the trade-offs and known issues, and a file-by-file breakdown of what every
piece is doing.

---

## 1. Top-Level Architecture

### What this project is

A backend (plus a small demo client) that lets many people see each other's
mouse cursors move around a shared canvas in real time — the "live cursors"
feature you see in tools like Figma, Google Docs, or Notion. Users are grouped
into **workspaces** (isolated rooms), so you only see the cursors of people in
your own workspace.

### The moving parts

```mermaid
flowchart TB
    subgraph Browsers
        A[Browser Tab A]
        B[Browser Tab B]
        C[Browser Tab C]
    end

    LB[Nginx Load Balancer\nsticky sessions]

    subgraph Replicas
        R1[App Replica 1\nFlask + Socket.IO]
        R2[App Replica 2\nFlask + Socket.IO]
    end

    REDIS[(Redis\nmessage queue +\nshared cursor state)]

    A -- WebSocket --> LB
    B -- WebSocket --> LB
    C -- WebSocket --> LB
    LB --> R1
    LB --> R2
    R1 <--> REDIS
    R2 <--> REDIS
```

The system is built in layers, and each layer can be turned on or off:

1. **The real-time transport.** The server uses WebSockets (via Socket.IO) so
   that the browser and server can push messages to each other instantly,
   instead of the browser constantly asking "anything new?". When a user moves
   their mouse, the browser sends a tiny message up; the server fans that
   message out to everyone else in the same workspace.

2. **The server application.** A Flask web app wrapped with Socket.IO. It does
   three jobs: serve the demo web page, accept WebSocket connections, and run
   the event handlers that react to people joining, moving, and leaving.

3. **The state store.** The server has to remember who is currently in each
   workspace and where their cursor last was. There are two interchangeable
   implementations of this memory:
   - An **in-memory** version (a plain Python dictionary) used when running a
     single server.
   - A **Redis-backed** version used when running several servers at once, so
     they all share one source of truth.

4. **The scaling layer.** To handle lots of users, you run multiple copies
   (replicas) of the server behind a load balancer (Nginx). Redis acts as the
   shared messenger so that a cursor move received by one replica is delivered
   to users connected to a different replica.

5. **The client.** A single HTML page with JavaScript that connects to the
   server, draws everyone's cursors, and streams the local mouse position up.

### The lifecycle of a cursor, end to end

- A browser connects and announces which workspace it wants and a stable
  "client id" it remembers for itself.
- The server assigns the user a unique id, a color, and a label, then puts them
  into the workspace room.
- The server immediately sends the newcomer a **snapshot** of everyone already
  in the room (so the screen isn't empty), and tells everyone else that a new
  person joined.
- As the user moves their mouse, the browser streams coordinates up, and the
  server rebroadcasts them to everyone else in that workspace.
- If the user's connection briefly drops, the server keeps their slot warm for a
  short **grace period**. If they reconnect quickly with the same client id,
  they silently resume — no flicker, no "ghost" duplicate cursor.
- If they don't come back in time, or if their cursor goes silent for too long,
  a background **sweeper** removes them and tells everyone they left.

### Why this design

The key idea is **graceful degradation by configuration**. The exact same event
code runs whether you're on a laptop with one process or on a cluster with ten
replicas. The only thing that changes is whether `REDIS_URL` is set. This keeps
local development simple while leaving a clean path to production scale.

---

## 2. Alternative Approaches and Issues

### Alternative approaches that could have been used

**Transport: polling vs. WebSockets vs. WebRTC.**
The project uses WebSockets (with HTTP long-polling as a fallback). Alternatives:
- *Plain HTTP polling* — simpler, but high latency and wasteful; cursors would
  feel laggy.
- *Server-Sent Events* — one-directional (server→client) only, so you'd still
  need a second channel for the client to send moves up. Awkward for this use.
- *WebRTC peer-to-peer* — lowest latency because browsers talk directly, and it
  removes server fan-out cost. But it's far more complex (signaling, NAT
  traversal, mesh scaling) and hard to make reliable across many users. For a
  cursor demo the WebSocket hub-and-spoke model is the pragmatic choice.

**State storage: in-memory vs. Redis vs. a database.**
- *In-memory only* — fastest and simplest, but state is lost on restart and
  can't be shared across replicas. Used here for single-server mode.
- *Redis* — used here for multi-replica mode. It doubles as both the shared
  state store and the cross-replica message bus.
- *A SQL/NoSQL database* — overkill. Cursor positions are ephemeral, change
  dozens of times per second, and don't need durability. Writing every cursor
  move to a real database would be slow and pointless.

**Broadcast fan-out: Redis pub/sub vs. a dedicated broker.**
Redis pub/sub is used as the message queue. Alternatives like Kafka, RabbitMQ,
or NATS would be heavier and are designed for durable/ordered messaging — not a
good fit for fire-and-forget cursor positions where the latest one is all that
matters.

**Concurrency model: threading vs. eventlet/gevent.**
Locally it runs in simple threading mode. In the container it uses eventlet,
which handles thousands of concurrent connections far more efficiently than OS
threads. The trade-off is that eventlet requires care (it monkey-patches the
standard library) and pins the project to Python 3.12 because newer Python
versions aren't fully supported by these async workers yet.

**Load balancing: sticky sessions vs. stateless routing.**
Because a WebSocket connection is long-lived and starts as an HTTP request that
then upgrades, every message for one connection must reach the same replica.
The project solves this with Nginx `ip_hash` (sticky by client IP). The
downside: if many users share one IP (e.g., behind a corporate NAT) they all
land on the same replica, creating uneven load. A cookie-based or
connection-id-based affinity would balance better but is more complex to set up.

### Known issues and limitations

- **No client-side throttling of cursor moves.** The browser emits a message on
  *every* mouse-move event. At high frequencies this floods the server and
  network. The plan document calls for throttling (~30–60 ms / one per animation
  frame); the current client does not implement it, so very fast mouse movement
  produces more traffic than necessary.

- **Color collisions across replicas.** Colors are handed out by cycling through
  a fixed 12-color palette held in each process's memory. Different replicas
  have independent cycles, so two users in the same workspace but connected to
  different replicas can end up with the same color. Also, more than 12 users in
  a workspace will reuse colors.

- **Sticky-session imbalance.** As noted above, IP-based stickiness can unevenly
  distribute users that share a public IP.

- **In-memory mode loses everything on restart.** Without Redis, restarting or
  deploying a new version wipes all cursor state; everyone re-joins fresh.

- **`CORS_ALLOWED_ORIGINS` defaults to `*`.** Convenient for development but
  must be locked down to specific origins in production.

- **The development server caps out around ~100 connections.** The built-in
  load-test `--serve` mode uses Werkzeug's dev server, which isn't built for
  high concurrency. Real load numbers require the Docker Compose stack with
  eventlet workers.

- **Heartbeat vs. TTL tuning is manual.** If the client heartbeat interval, the
  reconnect grace, and the stale TTL are misconfigured relative to each other,
  you can get premature evictions or lingering ghosts. The defaults are sane but
  there's no automatic safety check.

---

## 3. Full Breakdown — What Each Part Does

This section walks through every file and explains, in plain terms, what is
happening inside it.

### Backend application (`app/`)

**`app/__init__.py`**
Just marks the folder as a Python package. It only contains a description
string and no logic.

**`app/config.py`**
The single place where all tunable settings live. It reads values from
environment variables (optionally loaded from a `.env` file) and applies
sensible defaults. The settings cover: the network address and port to bind to,
the secret used to sign sessions, whether debug mode is on, which web origins
are allowed to connect, the Redis connection string (empty means "single-server
mode"), the concurrency model, the default workspace name, and the timing knobs
for reconnection grace, stale-cursor TTL, and how often the background sweeper
runs. It also has a small helper that interprets text like "true", "yes", "on",
or "1" as a boolean true.

**`app/identity.py`**
Responsible for giving each new user a distinct appearance and a unique id.
It holds a fixed palette of twelve high-contrast colors and hands them out in
rotation so consecutive users look different. It generates a short unique id for
each user, and builds a friendly default label like "User-a1b2" from the first
few characters of that id.

**`app/server.py`**
The application factory — the function that assembles everything and returns a
ready-to-run app. It creates the Flask web app, sets the session secret, and
configures the Socket.IO layer (telling it which origins are allowed, whether to
use Redis as the message bus, and which concurrency model to use). It then wires
up all the real-time event handlers, and defines three simple web routes: a
health-check endpoint that returns "ok", the route that serves the demo HTML
page, and a route that serves the page's CSS/JS assets.

**`app/events.py`**
The heart of the real-time behavior. This is where all the "when X happens, do
Y" logic lives. It defines:

- *Input validation helpers.* One checks that a workspace or client id is a
  reasonable string (right length, only safe characters). Another checks that a
  cursor coordinate is a real, finite number within bounds — rejecting things
  like text, infinity, not-a-number, booleans, and absurdly large values. This
  is the security boundary against malformed or malicious input.

- *The "connect" handler.* When a browser connects, it figures out which
  workspace the user wants and what stable client id they carry (falling back to
  generating one). It registers the user in the state store — which either
  creates a brand-new member or resumes an existing one if they're reconnecting.
  It then puts the user into the right room and sends them three things: a
  personal welcome (their id, color, label, and whether this was a reconnect), a
  snapshot of everyone already present, and — only for genuinely new users — a
  broadcast to the room announcing the new arrival.

- *The "cursor move" handler.* Validates the incoming coordinates, updates the
  user's stored position and "last seen" time, and rebroadcasts the new position
  to everyone else in the workspace (never echoing it back to the sender).

- *The "heartbeat" handler.* A periodic ping from the client that simply
  refreshes the user's "last seen" time so they aren't mistaken for a dead
  connection during quiet periods with no mouse movement.

- *The "disconnect" handler.* When a socket drops, the user is *not* removed
  immediately. Instead they're marked as disconnected and a grace timer starts.
  This is what prevents brief network blips from creating annoying
  flicker/ghost cursors.

- *The background sweeper.* A loop that wakes up periodically and removes two
  kinds of dead members: those whose disconnect grace period has fully elapsed
  (a real departure), and those who are technically still connected but have
  gone silent past the stale timeout (a zombie connection). For each one
  removed, it tells the room that the user left.

**`app/state.py`**
The memory of the system — who's where and at what position. It defines a
"member" record holding a user's id, stable client id, color, label, current
socket, last cursor position, last-seen timestamp, connected flag, and the
moment a disconnect began. It then provides two interchangeable storage engines
with the same set of operations (join, snapshot, update position, heartbeat
touch, mark disconnected, sweep, counts, lookups):

- *The in-process registry.* Stores everything in nested Python dictionaries
  protected by a lock so concurrent connections don't corrupt the data. Fast and
  simple, but only valid for a single server process.

- *The Redis-backed registry.* Stores the same information inside Redis so that
  multiple server replicas share one consistent view. The tricky part —
  ensuring that when several replicas notice the same expired user, only *one*
  of them announces the departure — is solved by running small atomic Lua
  scripts on the Redis server. These scripts perform "check and remove" as a
  single indivisible operation, so exactly one replica "wins" and emits the
  leave event.

A small factory function picks which engine to use: if a Redis URL is
configured, it uses Redis; otherwise it uses the in-process store. The event
handlers don't know or care which one is active — they call the same methods
either way.

### The demo client (`client/`)

**`client/index.html`**
The single-page demo. It shows a header with the app title, the current
workspace name (read from the page's web address), the user's own status badge,
and a live count of people present. The main area is the "stage" where cursors
appear. It loads the Socket.IO client library and the page's own script.

**`client/client.js`**
The browser-side logic. It connects to the server, passing along the desired
workspace and a stable client id that it remembers per-tab so reconnects resume
cleanly. It's configured to retry connecting forever with increasing delays and
a bit of randomness so that, when a server replica restarts, all the clients
don't reconnect in a synchronized stampede. It listens for the server's events —
welcome, snapshot, join, cursor update, leave, and disconnect — and updates the
on-screen cursors accordingly, drawing each remote cursor as a colored pointer
with a name label. It streams the local mouse position up to the server on every
mouse move, and sends a heartbeat every few seconds to stay alive during idle
periods.

**`client/styles.css`**
The visual styling: a dark header, the cursor stage with a crosshair pointer,
and the cursor/label appearance. Cursors are moved with hardware-accelerated
transforms and a short smoothing transition so motion looks fluid, and they're
set to ignore pointer events so they never block the real user's interaction.

### Deployment and scaling (`deploy/`, `Dockerfile`, `docker-compose.yml`)

**`deploy/nginx.conf`**
The load-balancer configuration. It defines a pool of two backend replicas and
routes each client consistently to the same one based on their IP address
(sticky sessions), which is required for long-lived WebSocket connections. It
sets the special headers that allow an ordinary HTTP request to be upgraded into
a WebSocket, preserves the client's real IP for logging, and uses long timeouts
so idle-but-open connections aren't dropped.

**`Dockerfile`**
The recipe for building the server's container image. It starts from a slim
Python 3.12 base (chosen because the high-concurrency async workers don't yet
support newer Python), installs the dependencies plus the production server
(Gunicorn) and the eventlet async worker, and sets the startup command to run
the app with a single eventlet worker bound to the container's port.

**`docker-compose.yml`**
The one-command local cluster definition. It starts Redis, two identical copies
of the app (both pointed at the same Redis for shared state and messaging), and
Nginx in front of them exposed on a local port. It includes a health check for
Redis and makes the app wait for Redis to be ready before starting.

### Tests and verification (`tests/`, `scripts/`, root checks)

**`tests/test_phase1_events.py`**
Verifies the core real-time behavior using an in-memory test client: that
connecting yields a welcome with an id/color/label, that two users get distinct
identities, that a move from one becomes an update for the other, that a sender
never receives its own move back, that invalid coordinates are silently dropped,
and that disconnecting eventually produces a "left" event.

**`tests/test_phase2_rooms.py`**
Verifies workspace isolation: that the welcome includes the workspace and client
ids, that moves only reach people in the same workspace, that a newcomer
receives a snapshot of the existing cursors (and that the snapshot excludes
themselves and other rooms), that join announcements stay within the workspace,
and that invalid workspace names fall back to the default.

**`tests/test_phase3_reconnect.py`**
Verifies resilience: that reconnecting with the same client id resumes the same
identity and position within the grace window without any disruptive
join/leave churn, that a "left" event only fires after the grace window passes,
that silent/zombie cursors are reaped after the stale timeout, that heartbeats
keep a user alive, and that the coordinate validator accepts valid numbers while
rejecting out-of-bounds values, infinities, not-a-number, strings, nulls, and
booleans.

**`tests/test_phase4_redis.py`**
Verifies the Redis-backed store using an in-memory fake Redis (no real Redis
needed): that it behaves identically to the in-process store for join, snapshot,
isolation, updates, heartbeat, and sweeping — and crucially, that when multiple
replicas sweep the same expired member, the atomic script guarantees exactly one
"left" event across the whole cluster. It also checks the factory picks the
right store based on configuration.

**`scripts/load_test.py`** (and the root `e2e_check.py`, `e2e_phase23_check.py`,
`scripts/e2e_check.py`)
The performance and end-to-end harnesses. The load test spins up many simulated
users that connect and stream cursor moves at a fixed rate, then reports how many
connected, the message throughput, and latency percentiles — encoding a
timestamp into each move so the receiver can compute one-way latency. It can
spread users across multiple workspaces and stagger their connects to avoid a
handshake stampede. The end-to-end checks launch a real server and drive real
clients to confirm the whole flow works against an actual running process —
basic connectivity in one, and workspace isolation plus reconnection in the
other.

### Top-level files

**`run.py`** — the development entry point; builds the app and runs it locally.
**`requirements.txt`** — the list of Python dependencies and their versions.
**`README.md`** — human-facing setup, run, and event-contract documentation.
**`iterative_plan.md` / `task.md` / `journal.md`** — the planning, task, and
progress notes that guided the phased build.

---

## Quick Reference: The Event Contract

| Direction | Event | Payload |
|-----------|-------|---------|
| Client → Server | `cursor_move` | `{ x, y }` |
| Client → Server | `heartbeat` | *(none)* |
| Server → joining client | `session_welcome` | `{ userId, clientId, color, label, workspaceId, reconnected }` |
| Server → joining client | `workspace_snapshot` | `{ workspaceId, cursors: [ { userId, color, label, x, y } ] }` |
| Server → room | `user_join` | `{ userId, color, label }` |
| Server → room (excluding sender) | `cursor_update` | `{ userId, x, y, color, label }` |
| Server → room | `user_left` | `{ userId }` |
