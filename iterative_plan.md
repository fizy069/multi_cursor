# Live Cursor Tracking Backend — Phase-wise Plan (Python/Flask)

## Tech Stack
- **Flask** + **Flask-SocketIO** (WebSocket transport via `eventlet` or `gevent`)
- **Redis** as the Socket.IO message broker (enables broadcasting across multiple server replicas)
- **Nginx** (or any L7 load balancer) for fronting multiple replicas
- Plain HTML/JS client for the demo

---

## Phase 0 — Project Setup & Scaffolding
- Initialize repo structure: `app/`, `client/`, `tests/`, `requirements.txt`, `.env`, `README.md`.
- Pin dependencies: `flask`, `flask-socketio`, `eventlet`, `redis`, `python-socketio`.
- Create a minimal Flask app + SocketIO server that accepts a WebSocket connection and logs connect/disconnect.
- **Deliverable:** server boots, client connects, handshake works.

## Phase 1 — Core Real-time Cursor Tracking (single server)
- Define event contract:
  - Client → server: `cursor_move` `{ x, y }`
  - Server → clients: `cursor_update` `{ userId, x, y, color, label }`
  - `user_join` / `user_left` broadcasts.
- Assign each connection a `userId` + unique color/label on connect.
- Broadcast cursor moves to all other clients in the session (exclude sender).
- **Deliverable:** two browser tabs see each other's cursors move in real time.

## Phase 2 — Session & Room Management
- Introduce **rooms** keyed by `workspaceId` so users only see cursors in their own workspace.
- Maintain in-memory state per room: active users and last-known cursor positions.
- On join, send the new user the current snapshot of all existing cursors.
- Handle disconnect → emit `user_left`, clean up state.
- **Deliverable:** isolated workspaces, correct join/leave lifecycle.

## Phase 3 — Reconnection & Robustness
- Support client reconnection with a stable identity (session token / clientId) so a brief drop doesn't create a "ghost" user.
- Add server-side TTL/cleanup for stale cursors (heartbeat or last-seen timestamp).
- Graceful handling of rapid join/leave and malformed payloads (validate `x`/`y` bounds and types).
- **Deliverable:** reconnects restore the user cleanly; no orphaned cursors.

## Phase 4 — Multi-Server / Horizontal Scaling
- Wire Flask-SocketIO to a **Redis message queue** (`message_queue='redis://...'`) so broadcasts fan out across all replicas.
- Move shared session/cursor state into Redis (so any replica can serve a snapshot).
- Document load-balancer requirements: **sticky sessions** (session affinity) for the WebSocket upgrade, Redis pub/sub for cross-replica delivery.
- Document behavior on replica kill/restart/upgrade and what the client must do (auto-reconnect with backoff).
- **Deliverable:** run 2+ replicas behind a load balancer; cursors sync across all of them.

## Phase 5 — Performance & Efficiency
- **Client-side throttling** of cursor emits (e.g., ~30–60 ms / coalesce to animation frame).
- Optionally server-side rate limiting and dropping of stale intermediate positions.
- Use binary/compact payloads where helpful; keep messages minimal.
- **Deliverable:** smooth tracking under high-frequency movement, 100+ concurrent users.

## Phase 6 — Demo Client & Testing
- Build a basic web client (canvas/div) rendering all remote cursors with color + label.
- Load-test script simulating 100+ virtual users emitting cursor moves (e.g., `python-socketio` async client or Locust).
- Unit/integration tests for events, room isolation, and reconnection.
- **Deliverable:** working demo + repeatable load test proving the concurrency target.

## Phase 7 — Documentation & Deployment
- `README` with environment setup, run instructions, and event-contract reference.
- Deployment guide: Docker/Compose for app + Redis, Nginx config with sticky sessions and WebSocket upgrade headers.
- Notes on horizontal scaling, graceful shutdown, and client reconnection strategy.
- **Deliverable:** one-command local run + documented multi-server deployment.
