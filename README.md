# Live Cursor Tracking Backend

Real-time, multi-user cursor sharing for a collaborative workspace. Built with
**Flask** + **Flask-SocketIO** (WebSocket transport via **eventlet**), with a
path to horizontal scaling through a **Redis** message queue.

> Status: **Phase 0** (scaffolding) and **Phase 1** (core real-time cursor
> tracking on a single server) are implemented. See
> [`iterative_plan.md`](iterative_plan.md) for the full roadmap.

## Project structure

```
app/
  __init__.py     # package marker
  config.py       # env-driven configuration
  identity.py     # userId + color/label assignment
  events.py       # Socket.IO event handlers (cursor tracking)
  server.py       # Flask + Socket.IO application factory
client/
  index.html      # demo page
  styles.css
  client.js       # connects, streams cursor moves, renders remote cursors
tests/
  test_phase1_events.py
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
each tab sees the other's cursor move in real time.

## Event contract

| Direction        | Event             | Payload                                          |
| ---------------- | ----------------- | ------------------------------------------------ |
| Client → Server  | `cursor_move`     | `{ x, y }`                                        |
| Server → Client  | `session_welcome` | `{ userId, color, label }` (to the sender only)  |
| Server → Clients | `user_join`       | `{ userId, color, label }`                       |
| Server → Clients | `cursor_update`   | `{ userId, x, y, color, label }`                 |
| Server → Clients | `user_left`       | `{ userId }`                                      |

Broadcasts exclude the originating socket (`include_self=False`).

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
| `REDIS_URL`            | _(empty)_      | Redis message queue for multi-server (Phase 4)     |
