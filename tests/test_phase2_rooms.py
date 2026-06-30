"""Phase 2 tests — session & room (workspace) management.

Covered:
- Workspaces isolate broadcasts (a move in A is invisible in B).
- A joining client receives a snapshot of everyone already in its room.
- ``user_join`` fans out only to the joiner's room.
- Invalid/oversized workspace ids fall back to the default workspace.
"""

from types import SimpleNamespace

import pytest

from app.config import config
from app.server import create_app


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(config, "SWEEPER_ENABLED", False)
    monkeypatch.setattr(config, "RECONNECT_GRACE", 0.0)
    app, socketio = create_app()
    yield SimpleNamespace(app=app, socketio=socketio)


def _events(received):
    out = {}
    for pkt in received:
        out.setdefault(pkt["name"], []).append(pkt["args"][0])
    return out


def _connect(env, workspace_id=None, client_id=None):
    auth = {}
    if workspace_id is not None:
        auth["workspaceId"] = workspace_id
    if client_id is not None:
        auth["clientId"] = client_id
    return env.socketio.test_client(env.app, auth=auth or None)


def test_welcome_reports_workspace(env):
    c = _connect(env, workspace_id="team-a")
    welcome = _events(c.get_received())["session_welcome"][0]
    assert welcome["workspaceId"] == "team-a"
    assert welcome["clientId"]
    assert welcome["reconnected"] is False


def test_moves_are_isolated_per_workspace(env):
    a = _connect(env, workspace_id="alpha")
    b = _connect(env, workspace_id="beta")
    a.get_received()
    b.get_received()

    a.emit("cursor_move", {"x": 1, "y": 2})

    # b is in a different workspace and must not see a's move.
    assert _events(b.get_received()) == {}


def test_moves_reach_same_workspace(env):
    a1 = _connect(env, workspace_id="alpha")
    a2 = _connect(env, workspace_id="alpha")
    a1.get_received()
    a2.get_received()

    a1.emit("cursor_move", {"x": 7, "y": 9})

    updates = _events(a2.get_received()).get("cursor_update", [])
    assert len(updates) == 1
    assert updates[0]["x"] == 7 and updates[0]["y"] == 9


def test_join_snapshot_includes_existing_cursors(env):
    a = _connect(env, workspace_id="ws1", client_id="alice")
    a.get_received()
    a.emit("cursor_move", {"x": 42, "y": 24})
    a.get_received()

    # New joiner should immediately learn about alice's cursor.
    b = _connect(env, workspace_id="ws1", client_id="bob")
    snap = _events(b.get_received())["workspace_snapshot"][0]
    assert snap["workspaceId"] == "ws1"
    ids = {c["userId"]: c for c in snap["cursors"]}
    assert len(snap["cursors"]) == 1
    only = next(iter(ids.values()))
    assert only["x"] == 42 and only["y"] == 24


def test_snapshot_excludes_self_and_other_rooms(env):
    _connect(env, workspace_id="other", client_id="x")
    b = _connect(env, workspace_id="mine", client_id="bob")
    snap = _events(b.get_received())["workspace_snapshot"][0]
    # bob is alone in "mine"; the user in "other" must not appear.
    assert snap["cursors"] == []


def test_user_join_only_in_same_workspace(env):
    a = _connect(env, workspace_id="alpha", client_id="a")
    other = _connect(env, workspace_id="beta", client_id="o")
    a.get_received()
    other.get_received()

    b = _connect(env, workspace_id="alpha", client_id="b")
    b_id = _events(b.get_received())["session_welcome"][0]["userId"]

    joins = _events(a.get_received()).get("user_join", [])
    assert [j["userId"] for j in joins] == [b_id]
    # The beta-room client saw nothing.
    assert _events(other.get_received()) == {}


def test_invalid_workspace_falls_back_to_default(env):
    bad = "../../etc/passwd has spaces!"
    c = _connect(env, workspace_id=bad)
    welcome = _events(c.get_received())["session_welcome"][0]
    assert welcome["workspaceId"] == config.DEFAULT_WORKSPACE


def test_registry_tracks_membership(env):
    _connect(env, workspace_id="counted", client_id="m1")
    _connect(env, workspace_id="counted", client_id="m2")
    assert env.socketio.cursor_registry.member_count("counted") == 2
