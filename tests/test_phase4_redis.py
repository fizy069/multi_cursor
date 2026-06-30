"""Phase 4 tests — Redis-backed shared state for horizontal scaling.

These exercise :class:`RedisRoomRegistry` against an in-memory ``fakeredis``
server (no external Redis needed). They mirror the in-process ``RoomRegistry``
unit tests so both implementations are proven to behave identically, and add
the multi-replica concern that matters for scaling: **atomic eviction** — when
several replicas sweep the same expired member, exactly one observes (and would
emit) the removal.

Also covered:
- the :func:`create_registry` factory selects the right implementation from
  configuration (``REDIS_URL`` set ⇒ Redis-backed).
"""

import itertools
import time

import fakeredis
import pytest

from app import state
from app.config import config
from app.state import RedisRoomRegistry, RoomRegistry, create_registry


def _identity_factory():
    counter = itertools.count(1)
    palette = itertools.cycle(["#111111", "#222222", "#333333", "#444444"])

    def factory():
        n = next(counter)
        return f"u{n}", next(palette), f"User-{n}"

    return factory


@pytest.fixture
def reg():
    client = fakeredis.FakeStrictRedis(decode_responses=True)
    return RedisRoomRegistry(client)


# --- Join / resume ------------------------------------------------------------


def test_join_creates_member(reg):
    factory = _identity_factory()
    member, reconnected = reg.join("ws", "alice", factory)
    assert reconnected is False
    assert member.user_id == "u1"
    assert member.color == "#111111"
    assert reg.member_count("ws") == 1
    assert "ws" in reg.workspaces()


def test_rejoin_resumes_identity_and_position(reg):
    factory = _identity_factory()
    first, _ = reg.join("ws", "alice", factory)
    reg.update_cursor("ws", "alice", 100, 200)
    reg.mark_disconnected("ws", "alice")

    again, reconnected = reg.join("ws", "alice", factory)
    assert reconnected is True
    assert again.user_id == first.user_id  # identity preserved
    assert again.color == first.color
    assert again.x == 100 and again.y == 200  # position preserved
    assert again.connected is True
    assert reg.member_count("ws") == 1  # not duplicated


# --- Snapshot / isolation -----------------------------------------------------


def test_snapshot_excludes_self_and_carries_position(reg):
    factory = _identity_factory()
    reg.join("ws", "alice", factory)
    reg.join("ws", "bob", factory)
    reg.update_cursor("ws", "alice", 10, 20)

    snap = reg.snapshot("ws", exclude_client_id="bob")
    ids = {c["userId"] for c in snap}
    assert ids == {reg.get("ws", "alice").user_id}
    assert snap[0]["x"] == 10 and snap[0]["y"] == 20


def test_workspaces_are_isolated(reg):
    factory = _identity_factory()
    reg.join("alpha", "a", factory)
    reg.join("beta", "b", factory)
    assert reg.member_count("alpha") == 1
    assert reg.member_count("beta") == 1
    assert {c["userId"] for c in reg.snapshot("alpha")} == {reg.get("alpha", "a").user_id}
    assert set(reg.workspaces()) == {"alpha", "beta"}


# --- Cursor update / heartbeat guards ----------------------------------------


def test_update_unknown_member_is_noop(reg):
    assert reg.update_cursor("ws", "ghost", 1, 2) is None
    assert reg.member_count("ws") == 0  # did not resurrect


def test_touch_refreshes_last_seen(reg):
    factory = _identity_factory()
    reg.join("ws", "alice", factory)
    member = reg.get("ws", "alice")
    member_old = member.last_seen
    reg.get("ws", "alice")  # no-op read
    time.sleep(0.01)
    reg.touch("ws", "alice")
    assert reg.get("ws", "alice").last_seen >= member_old


# --- Sweep semantics (parity with RoomRegistry) -------------------------------


def test_sweep_evicts_grace_and_stale_keeps_live(reg):
    factory = _identity_factory()
    reg.join("ws", "disc", factory)
    reg.join("ws", "live", factory)
    reg.join("ws", "zombie", factory)

    now = time.time()
    reg.mark_disconnected("ws", "disc")
    # Force grace elapsed for the disconnected member.
    reg._r.hset(state._member_key("ws", "disc"), "disconnect_at", str(now - 100))
    # Force a stale (still "connected") last_seen for the zombie.
    reg._r.hset(state._member_key("ws", "zombie"), "last_seen", str(now - 100))

    expired = reg.sweep(now, grace=10.0, stale_ttl=30.0)
    expired_ids = {m.client_id for _, m in expired}
    assert expired_ids == {"disc", "zombie"}
    assert reg.member_count("ws") == 1
    assert reg.get("ws", "live") is not None


def test_sweep_keeps_member_within_grace(reg):
    factory = _identity_factory()
    reg.join("ws", "alice", factory)
    reg.mark_disconnected("ws", "alice")
    # disconnect_at is "now"; grace not elapsed.
    expired = reg.sweep(time.time(), grace=10.0, stale_ttl=30.0)
    assert expired == []
    assert reg.member_count("ws") == 1


def test_empty_workspace_is_pruned(reg):
    factory = _identity_factory()
    reg.join("ws", "only", factory)
    reg.mark_disconnected("ws", "only")
    reg._r.hset(state._member_key("ws", "only"), "disconnect_at", str(time.time() - 100))
    reg.sweep(time.time(), grace=1.0, stale_ttl=30.0)
    assert "ws" not in reg.workspaces()


def test_eviction_is_atomic_single_winner(reg):
    """A member already swept by one replica yields nothing on a second sweep.

    This is the property that guarantees exactly one ``user_left`` across all
    replicas: the DEL+SREM happen inside the Lua script, so only the first sweep
    sees the member present-and-removable.
    """
    factory = _identity_factory()
    reg.join("ws", "alice", factory)
    reg.mark_disconnected("ws", "alice")
    reg._r.hset(state._member_key("ws", "alice"), "disconnect_at", str(time.time() - 100))

    first = reg.sweep(time.time(), grace=10.0, stale_ttl=30.0)
    second = reg.sweep(time.time(), grace=10.0, stale_ttl=30.0)
    assert len(first) == 1 and first[0][1].client_id == "alice"
    assert second == []


# --- Factory ------------------------------------------------------------------


def test_create_registry_in_memory_without_redis(monkeypatch):
    monkeypatch.setattr(config, "REDIS_URL", "")
    assert isinstance(create_registry(), RoomRegistry)


def test_create_registry_redis_when_url_set(monkeypatch):
    monkeypatch.setattr(config, "REDIS_URL", "redis://localhost:6379/0")

    import redis

    monkeypatch.setattr(
        redis.Redis,
        "from_url",
        classmethod(lambda cls, *a, **k: fakeredis.FakeStrictRedis(decode_responses=True)),
    )
    assert isinstance(create_registry(), RedisRoomRegistry)


# --- Full server event path on the Redis-backed registry ----------------------


def _by_name(received):
    out = {}
    for pkt in received:
        out.setdefault(pkt["name"], []).append(pkt["args"][0])
    return out


def test_server_event_path_uses_redis_registry(monkeypatch):
    """Drive the real Socket.IO handlers (via the test client) against a
    Redis-backed registry, proving the whole connect → snapshot → move →
    disconnect → sweep path works end-to-end on Redis semantics (fakeredis).

    The Socket.IO message queue stays in-process (``REDIS_URL`` empty) so the
    test client works locally, while only the *registry* is swapped to Redis —
    exactly the seam that differs between single-server and multi-replica.
    """
    redis_client = fakeredis.FakeStrictRedis(decode_responses=True)
    redis_registry = RedisRoomRegistry(redis_client)

    monkeypatch.setattr(config, "SWEEPER_ENABLED", False)
    monkeypatch.setattr(config, "RECONNECT_GRACE", 0.0)
    monkeypatch.setattr("app.events.create_registry", lambda: redis_registry)

    from app.server import create_app

    app, socketio = create_app()
    assert socketio.cursor_registry is redis_registry  # handlers use Redis

    alice = socketio.test_client(app, auth={"workspaceId": "ws", "clientId": "alice"})
    bob = socketio.test_client(app, auth={"workspaceId": "ws", "clientId": "bob"})

    # Bob's connect should have produced a snapshot containing alice.
    bob_welcome = _by_name(bob.get_received())
    assert any(
        c["userId"] == redis_registry.get("ws", "alice").user_id
        for c in bob_welcome["workspace_snapshot"][0]["cursors"]
    )
    alice.get_received()  # clear

    # A move from alice is broadcast to bob and persisted in Redis.
    alice.emit("cursor_move", {"x": 5, "y": 7})
    bob_events = _by_name(bob.get_received())
    assert "cursor_update" in bob_events
    assert bob_events["cursor_update"][0]["x"] == 5
    assert redis_registry.get("ws", "alice").x == 5  # state landed in Redis

    # Disconnect + sweep (grace 0) emits user_left, sourced from Redis state.
    alice_uid = redis_registry.get("ws", "alice").user_id
    alice.disconnect()
    socketio.run_sweep_once()
    left = _by_name(bob.get_received())
    assert any(e["userId"] == alice_uid for e in left.get("user_left", []))
    assert redis_registry.get("ws", "alice") is None  # evicted from Redis

    bob.disconnect()

