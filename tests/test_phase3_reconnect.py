"""Phase 3 tests — reconnection & robustness.

Covered:
- A reconnect with the same ``clientId`` resumes identity (no ghost user, no
  ``user_join``/``user_left`` churn) as long as it happens within the grace
  window.
- Reconnection restores the previous cursor position in the snapshot.
- A disconnected member is reaped (``user_left``) only after the grace window.
- Stale/zombie cursors are reaped via the last-seen TTL; a heartbeat keeps a
  member alive.
- Coordinate validation rejects out-of-bounds / non-finite / boolean values.
- Direct unit tests of the RoomRegistry sweep logic.
"""

import math
import time
from types import SimpleNamespace

import pytest

from app.config import config
from app.events import _valid_coord
from app.server import create_app
from app.state import RoomRegistry


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(config, "SWEEPER_ENABLED", False)
    yield SimpleNamespace(app=None, socketio=None, monkeypatch=monkeypatch)


def _events(received):
    out = {}
    for pkt in received:
        out.setdefault(pkt["name"], []).append(pkt["args"][0])
    return out


def _make(env, grace=10.0, ttl=60.0):
    env.monkeypatch.setattr(config, "RECONNECT_GRACE", grace)
    env.monkeypatch.setattr(config, "CURSOR_TTL", ttl)
    app, socketio = create_app()
    return app, socketio


def _connect(app, socketio, workspace_id, client_id):
    return socketio.test_client(
        app, auth={"workspaceId": workspace_id, "clientId": client_id}
    )


# --- Reconnection -------------------------------------------------------------


def test_reconnect_resumes_identity_within_grace(env):
    app, socketio = _make(env, grace=10.0)
    a = _connect(app, socketio, "ws", "alice")
    first = _events(a.get_received())["session_welcome"][0]

    a.disconnect()  # within grace, member is kept alive

    a2 = _connect(app, socketio, "ws", "alice")
    again = _events(a2.get_received())["session_welcome"][0]

    assert again["reconnected"] is True
    assert again["userId"] == first["userId"]
    assert again["color"] == first["color"]
    # The member was never removed, so no leave was emitted by a sweep.
    assert socketio.cursor_registry.member_count("ws") == 1


def test_reconnect_is_silent_to_others(env):
    app, socketio = _make(env, grace=10.0)
    observer = _connect(app, socketio, "ws", "obs")
    alice = _connect(app, socketio, "ws", "alice")
    observer.get_received()  # clear (saw alice join)

    alice.disconnect()
    alice2 = _connect(app, socketio, "ws", "alice")
    alice2.get_received()

    # The observer should see neither a leave nor a duplicate join.
    seen = _events(observer.get_received())
    assert "user_left" not in seen
    assert "user_join" not in seen


def test_reconnect_snapshot_restores_position(env):
    app, socketio = _make(env, grace=10.0)
    a = _connect(app, socketio, "ws", "alice")
    a.get_received()
    a.emit("cursor_move", {"x": 100, "y": 200})
    a.get_received()

    a.disconnect()
    a2 = _connect(app, socketio, "ws", "alice")
    # On reconnect the registry still holds alice's last position.
    member = socketio.cursor_registry.get("ws", "alice")
    assert member.x == 100 and member.y == 200
    a2.get_received()


def test_left_emitted_only_after_grace(env):
    app, socketio = _make(env, grace=10.0)
    observer = _connect(app, socketio, "ws", "obs")
    alice = _connect(app, socketio, "ws", "alice")
    alice_id = _events(alice.get_received())["session_welcome"][0]["userId"]
    observer.get_received()

    alice.disconnect()
    # Grace has not elapsed: sweep keeps the member (obs + alice held = 2).
    socketio.run_sweep_once()
    assert "user_left" not in _events(observer.get_received())
    assert socketio.cursor_registry.member_count("ws") == 2

    # Force the grace window to have elapsed.
    member = socketio.cursor_registry.get("ws", "alice")
    member.disconnect_at = time.time() - 999
    socketio.run_sweep_once()
    out = _events(observer.get_received())
    assert out["user_left"][0]["userId"] == alice_id
    # Only the observer remains.
    assert socketio.cursor_registry.member_count("ws") == 1


# --- Stale / zombie cleanup ---------------------------------------------------


def test_stale_connected_cursor_is_reaped(env):
    app, socketio = _make(env, grace=10.0, ttl=30.0)
    observer = _connect(app, socketio, "ws", "obs")
    alice = _connect(app, socketio, "ws", "alice")
    alice_id = _events(alice.get_received())["session_welcome"][0]["userId"]
    observer.get_received()

    # Simulate a zombie: still "connected" but last_seen far in the past.
    member = socketio.cursor_registry.get("ws", "alice")
    member.last_seen = time.time() - 999

    socketio.run_sweep_once()
    out = _events(observer.get_received())
    assert out["user_left"][0]["userId"] == alice_id


def test_heartbeat_keeps_member_alive(env):
    app, socketio = _make(env, grace=10.0, ttl=30.0)
    alice = _connect(app, socketio, "ws", "alice")
    alice.get_received()

    member = socketio.cursor_registry.get("ws", "alice")
    member.last_seen = time.time() - 999
    alice.emit("heartbeat")

    socketio.run_sweep_once()
    # Heartbeat refreshed last_seen, so the member survives.
    assert socketio.cursor_registry.member_count("ws") == 1


# --- Coordinate validation ----------------------------------------------------


@pytest.mark.parametrize(
    "value, ok",
    [
        (0, True),
        (10.5, True),
        (-25, True),
        (config.MAX_COORD, True),
        (config.MAX_COORD + 1, False),
        (-config.MAX_COORD - 1, False),
        (float("inf"), False),
        (float("nan"), False),
        ("12", False),
        (None, False),
        (True, False),
        (False, False),
    ],
)
def test_valid_coord(value, ok):
    result = _valid_coord(value)
    if ok:
        assert result is not None and math.isfinite(result)
    else:
        assert result is None


def test_out_of_bounds_move_is_dropped(env):
    app, socketio = _make(env)
    a = _connect(app, socketio, "ws", "a")
    b = _connect(app, socketio, "ws", "b")
    a.get_received()
    b.get_received()

    a.emit("cursor_move", {"x": config.MAX_COORD + 5, "y": 0})
    assert _events(b.get_received()) == {}


# --- RoomRegistry unit tests --------------------------------------------------


def _identity_factory():
    counter = {"n": 0}

    def factory():
        counter["n"] += 1
        n = counter["n"]
        return f"u{n}", f"#00000{n}", f"User-{n}"

    return factory


def test_registry_join_then_reconnect():
    reg = RoomRegistry()
    factory = _identity_factory()
    m1, reconnected = reg.join("ws", "c1", factory)
    assert reconnected is False
    reg.mark_disconnected("ws", "c1")
    m2, reconnected2 = reg.join("ws", "c1", factory)
    assert reconnected2 is True
    assert m2.user_id == m1.user_id
    assert m2.connected is True


def test_registry_sweep_grace_and_stale():
    reg = RoomRegistry()
    factory = _identity_factory()
    reg.join("ws", "disc", factory)
    reg.join("ws", "live", factory)
    reg.join("ws", "zombie", factory)

    now = time.time()
    reg.mark_disconnected("ws", "disc")
    reg.get("ws", "disc").disconnect_at = now - 100
    reg.get("ws", "zombie").last_seen = now - 100

    expired = reg.sweep(now, grace=10.0, stale_ttl=30.0)
    expired_ids = {m.client_id for _, m in expired}
    assert expired_ids == {"disc", "zombie"}
    assert reg.member_count("ws") == 1
    assert reg.get("ws", "live") is not None


def test_registry_empty_room_is_pruned():
    reg = RoomRegistry()
    factory = _identity_factory()
    reg.join("ws", "only", factory)
    reg.mark_disconnected("ws", "only")
    reg.get("ws", "only").disconnect_at = time.time() - 100
    reg.sweep(time.time(), grace=1.0, stale_ttl=30.0)
    assert "ws" not in reg.workspaces()
