"""Phase 1 integration tests using the Flask-SocketIO test client.

These run without a real network or eventlet loop: the test client drives the
event handlers synchronously and collects emitted messages.
"""

import pytest

from app.server import create_app


@pytest.fixture
def clients():
    app, socketio = create_app()
    c1 = socketio.test_client(app)
    c2 = socketio.test_client(app)
    assert c1.is_connected()
    assert c2.is_connected()
    yield c1, c2
    if c1.is_connected():
        c1.disconnect()
    if c2.is_connected():
        c2.disconnect()


def _events(received):
    return {pkt["name"]: pkt["args"][0] for pkt in received}


def test_welcome_contains_identity(clients):
    c1, _ = clients
    events = _events(c1.get_received())
    assert "session_welcome" in events
    me = events["session_welcome"]
    assert me["userId"]
    assert me["color"].startswith("#")
    assert me["label"]


def test_two_users_get_distinct_ids_and_colors(clients):
    c1, c2 = clients
    me1 = _events(c1.get_received())["session_welcome"]
    me2 = _events(c2.get_received())["session_welcome"]
    assert me1["userId"] != me2["userId"]
    assert me1["color"] != me2["color"]


def test_cursor_move_is_broadcast_to_others_not_sender(clients):
    c1, c2 = clients
    c1.get_received()
    c2.get_received()

    c1.emit("cursor_move", {"x": 10, "y": 20})

    # Sender receives nothing back.
    assert c1.get_received() == []

    # Other client receives the update with full identity.
    out = _events(c2.get_received())
    assert "cursor_update" in out
    upd = out["cursor_update"]
    assert upd["x"] == 10 and upd["y"] == 20
    assert upd["color"].startswith("#")
    assert upd["userId"]


def test_invalid_payload_is_ignored(clients):
    c1, c2 = clients
    c1.get_received()
    c2.get_received()

    c1.emit("cursor_move", {"x": "not-a-number", "y": 5})
    assert c2.get_received() == []


def test_disconnect_emits_user_left(clients):
    c1, c2 = clients
    c1.get_received()
    c2.get_received()

    c1.disconnect()
    out = _events(c2.get_received())
    assert "user_left" in out
    assert out["user_left"]["userId"]
