"""Phase 1 integration tests using the Flask-SocketIO test client.

These run without a real network or eventlet loop: the test client drives the
event handlers synchronously and collects emitted messages.

Note: from Phase 3 onward a disconnect no longer emits ``user_left``
immediately — the member is held for a reconnection grace window and reaped by
the sweeper. These tests pin ``RECONNECT_GRACE`` to 0 and drive the sweep
explicitly so the leave is observed deterministically.
"""

from types import SimpleNamespace

import pytest

from app.config import config
from app.server import create_app


@pytest.fixture
def env(monkeypatch):
    # Deterministic + no background timer thread for unit tests.
    monkeypatch.setattr(config, "SWEEPER_ENABLED", False)
    monkeypatch.setattr(config, "RECONNECT_GRACE", 0.0)

    app, socketio = create_app()
    c1 = socketio.test_client(app)
    c2 = socketio.test_client(app)
    assert c1.is_connected()
    assert c2.is_connected()
    yield SimpleNamespace(app=app, socketio=socketio, c1=c1, c2=c2)
    if c1.is_connected():
        c1.disconnect()
    if c2.is_connected():
        c2.disconnect()


def _events(received):
    return {pkt["name"]: pkt["args"][0] for pkt in received}


def test_welcome_contains_identity(env):
    events = _events(env.c1.get_received())
    assert "session_welcome" in events
    me = events["session_welcome"]
    assert me["userId"]
    assert me["color"].startswith("#")
    assert me["label"]


def test_two_users_get_distinct_ids_and_colors(env):
    me1 = _events(env.c1.get_received())["session_welcome"]
    me2 = _events(env.c2.get_received())["session_welcome"]
    assert me1["userId"] != me2["userId"]
    assert me1["color"] != me2["color"]


def test_cursor_move_is_broadcast_to_others_not_sender(env):
    env.c1.get_received()
    env.c2.get_received()

    env.c1.emit("cursor_move", {"x": 10, "y": 20})

    # Sender receives nothing back.
    assert env.c1.get_received() == []

    # Other client receives the update with full identity.
    out = _events(env.c2.get_received())
    assert "cursor_update" in out
    upd = out["cursor_update"]
    assert upd["x"] == 10 and upd["y"] == 20
    assert upd["color"].startswith("#")
    assert upd["userId"]


def test_invalid_payload_is_ignored(env):
    env.c1.get_received()
    env.c2.get_received()

    env.c1.emit("cursor_move", {"x": "not-a-number", "y": 5})
    assert env.c2.get_received() == []


def test_disconnect_emits_user_left_after_grace(env):
    me1 = _events(env.c1.get_received())["session_welcome"]
    env.c2.get_received()

    env.c1.disconnect()
    # With the grace window the leave is not immediate.
    assert "user_left" not in _events(env.c2.get_received())

    # Grace is 0, so the next sweep evicts the member and emits user_left.
    env.socketio.run_sweep_once()
    out = _events(env.c2.get_received())
    assert "user_left" in out
    assert out["user_left"]["userId"] == me1["userId"]
