"""In-memory room/session state for live cursor tracking (Phase 2 & 3).

Responsibilities
----------------
- Track which users are present in each **workspace** (Socket.IO room).
- Remember every user's last-known cursor position so a newly-joined client can
  be sent an immediate snapshot of the room.
- Give each user a **stable identity** keyed by a client-provided ``clientId`` so
  that a brief disconnect/reconnect resumes the same user instead of spawning a
  "ghost" (Phase 3).
- Support TTL-based cleanup of stale/zombie cursors driven by a periodic sweep.

Concurrency
-----------
Flask-SocketIO's ``threading`` async mode dispatches handlers on real OS
threads, so every read/modify of shared state is guarded by a single re-entrant
lock. The critical sections are tiny (dict lookups/updates), so a coarse lock is
both correct and more than fast enough for the cursor workload.

Scope note
----------
:class:`RoomRegistry` is **per-process** in-memory state — correct for a single
replica. Phase 4 adds :class:`RedisRoomRegistry`, a drop-in implementation that
keeps the shared snapshot in Redis so *any* replica can serve it; the
:func:`create_registry` factory picks the right one from configuration
(``REDIS_URL`` set ⇒ Redis-backed). The Socket.IO handlers are written against
the common method surface and never depend on which one is in play.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Member:
    """A single participant within a workspace."""

    user_id: str
    client_id: str
    color: str
    label: str
    sid: str | None = None
    x: float | None = None
    y: float | None = None
    last_seen: float = field(default_factory=time.time)
    connected: bool = True
    disconnect_at: float | None = None

    def identity(self) -> dict:
        """Public identity payload (no cursor coordinates)."""
        return {"userId": self.user_id, "color": self.color, "label": self.label}

    def cursor(self) -> dict:
        """Identity plus last-known cursor coordinates (may be ``None``)."""
        return {
            "userId": self.user_id,
            "color": self.color,
            "label": self.label,
            "x": self.x,
            "y": self.y,
        }


# A factory returns a fresh ``(user_id, color, label)`` triple for a new member.
IdentityFactory = Callable[[], "tuple[str, str, str]"]


class RoomRegistry:
    """Thread-safe registry of workspaces and the members within them."""

    def __init__(self) -> None:
        # workspace_id -> { client_id -> Member }
        self._rooms: dict[str, dict[str, Member]] = {}
        self._lock = threading.RLock()

    def join(
        self, workspace_id: str, client_id: str, identity_factory: IdentityFactory
    ) -> tuple[Member, bool]:
        """Add ``client_id`` to ``workspace_id`` (or resume an existing member).

        Returns ``(member, reconnected)``. When ``reconnected`` is ``True`` the
        client's identity (userId/color/label) and last cursor position are
        preserved — this is the path that prevents ghost users on a brief drop.
        """
        with self._lock:
            room = self._rooms.setdefault(workspace_id, {})
            member = room.get(client_id)
            if member is not None:
                member.connected = True
                member.disconnect_at = None
                member.last_seen = time.time()
                return member, True

            user_id, color, label = identity_factory()
            member = Member(
                user_id=user_id, client_id=client_id, color=color, label=label
            )
            room[client_id] = member
            return member, False

    def snapshot(self, workspace_id: str, exclude_client_id: str | None = None) -> list[dict]:
        """Return the current cursor snapshot for everyone else in the room."""
        with self._lock:
            room = self._rooms.get(workspace_id, {})
            return [
                member.cursor()
                for client_id, member in room.items()
                if client_id != exclude_client_id
            ]

    def update_cursor(
        self, workspace_id: str, client_id: str, x: float, y: float
    ) -> Member | None:
        """Record a cursor move and refresh the member's last-seen timestamp."""
        with self._lock:
            member = self._rooms.get(workspace_id, {}).get(client_id)
            if member is None:
                return None
            member.x = x
            member.y = y
            member.last_seen = time.time()
            member.connected = True
            member.disconnect_at = None
            return member

    def touch(self, workspace_id: str, client_id: str) -> Member | None:
        """Refresh a member's last-seen timestamp (heartbeat)."""
        with self._lock:
            member = self._rooms.get(workspace_id, {}).get(client_id)
            if member is not None:
                member.last_seen = time.time()
                member.connected = True
                member.disconnect_at = None
            return member

    def mark_disconnected(self, workspace_id: str, client_id: str) -> Member | None:
        """Flag a member as disconnected and start its reconnection grace clock.

        The member is intentionally **kept** in the room so a reconnect within the
        grace window resumes the same identity. Final removal happens in ``sweep``.
        """
        with self._lock:
            member = self._rooms.get(workspace_id, {}).get(client_id)
            if member is None:
                return None
            member.connected = False
            member.disconnect_at = time.time()
            member.sid = None
            return member

    def sweep(self, now: float, grace: float, stale_ttl: float) -> list[tuple[str, Member]]:
        """Evict expired members and return ``(workspace_id, member)`` for each.

        A member is evicted when either:
        - it has been **disconnected** for longer than ``grace`` (reconnection
          window elapsed — a real leave), or
        - it still appears **connected** but has not been seen (no move/heartbeat)
          for longer than ``stale_ttl`` (a zombie socket the transport never
          cleaned up). Live clients heartbeat well within ``stale_ttl``.
        """
        expired: list[tuple[str, Member]] = []
        with self._lock:
            for workspace_id in list(self._rooms.keys()):
                room = self._rooms[workspace_id]
                for client_id in list(room.keys()):
                    member = room[client_id]
                    if not member.connected:
                        if member.disconnect_at is not None and now - member.disconnect_at >= grace:
                            del room[client_id]
                            expired.append((workspace_id, member))
                    elif now - member.last_seen >= stale_ttl:
                        del room[client_id]
                        expired.append((workspace_id, member))
                if not room:
                    del self._rooms[workspace_id]
        return expired

    # --- Introspection helpers (used by tests / health) --------------------

    def member_count(self, workspace_id: str) -> int:
        with self._lock:
            return len(self._rooms.get(workspace_id, {}))

    def workspaces(self) -> list[str]:
        with self._lock:
            return list(self._rooms.keys())

    def get(self, workspace_id: str, client_id: str) -> Member | None:
        with self._lock:
            return self._rooms.get(workspace_id, {}).get(client_id)


# ---------------------------------------------------------------------------
# Phase 4 — Redis-backed registry for horizontal scaling
# ---------------------------------------------------------------------------
#
# The in-memory ``RoomRegistry`` above is authoritative only for the process it
# lives in. With multiple replicas behind a load balancer, two clients in the
# same workspace may land on different replicas, so the *shared* room state
# (who is present + their last cursor) must live somewhere every replica can
# read and write. That shared store is Redis.
#
# ``RedisRoomRegistry`` implements the exact same interface as ``RoomRegistry``
# (duck-typed — the event handlers don't care which they hold), backed by:
#
#   cur:workspaces                  SET   of active workspace ids
#   cur:ws:{wid}:members            SET   of client ids present in a workspace
#   cur:ws:{wid}:m:{cid}            HASH  one member's fields (see Member)
#
# Every mutation that must be race-free across replicas (join/resume, cursor
# update, disconnect, and — critically — sweep eviction) is a small Lua script
# so it executes atomically on the Redis server. In particular, eviction
# deletes the member hash and removes it from the set in one atomic step, so
# when N replicas all run the sweeper only **one** of them observes the member
# as present-and-now-removed and therefore emits exactly one ``user_left``.

# Redis key helpers / prefixes.
_WORKSPACES_KEY = "cur:workspaces"


def _members_key(workspace_id: str) -> str:
    return f"cur:ws:{workspace_id}:members"


def _member_key(workspace_id: str, client_id: str) -> str:
    return f"cur:ws:{workspace_id}:m:{client_id}"


def _s(value: float | str | None) -> str:
    """Serialise an optional number/string to a Redis field ('' for None)."""
    return "" if value is None else str(value)


def _opt_float(value: str | None) -> float | None:
    """Parse a Redis field back to ``float`` (or ``None`` for '' / missing)."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _member_from_map(m: dict) -> Member | None:
    """Reconstruct a :class:`Member` from a Redis hash mapping."""
    if not m or not m.get("user_id"):
        return None
    return Member(
        user_id=m["user_id"],
        client_id=m.get("client_id", ""),
        color=m.get("color", ""),
        label=m.get("label", ""),
        sid=(m.get("sid") or None),
        x=_opt_float(m.get("x")),
        y=_opt_float(m.get("y")),
        last_seen=float(m.get("last_seen") or 0.0),
        connected=(m.get("connected") == "1"),
        disconnect_at=_opt_float(m.get("disconnect_at")),
    )


def _flat_to_map(flat: list) -> dict:
    """Turn a Lua ``HGETALL`` flat ``[k, v, k, v, ...]`` list into a dict."""
    return {flat[i]: flat[i + 1] for i in range(0, len(flat), 2)}


# --- Lua scripts (executed atomically on the Redis server) -----------------

# Join or resume. Returns 1 if the member already existed (reconnect), else 0
# after creating it. The identity (user_id/color/label) supplied in ARGV is only
# used when the member is new; on resume the stored identity/position is kept.
_LUA_JOIN = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  redis.call('HSET', KEYS[1], 'connected', '1', 'disconnect_at', '', 'last_seen', ARGV[3])
  return 1
end
redis.call('HSET', KEYS[1],
  'user_id', ARGV[4], 'client_id', ARGV[1], 'color', ARGV[5], 'label', ARGV[6],
  'sid', '', 'x', '', 'y', '', 'last_seen', ARGV[3], 'connected', '1', 'disconnect_at', '')
redis.call('SADD', KEYS[2], ARGV[1])
redis.call('SADD', KEYS[3], ARGV[2])
return 0
"""

# Record a cursor move, but only for a member that still exists. Returns 1 on
# success, 0 if the member was already gone (avoids resurrecting a swept member).
_LUA_UPDATE = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'x', ARGV[1], 'y', ARGV[2], 'last_seen', ARGV[3], 'connected', '1', 'disconnect_at', '')
return 1
"""

# Refresh last-seen (heartbeat). Returns 1 if applied, 0 if member missing.
_LUA_TOUCH = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'last_seen', ARGV[1], 'connected', '1', 'disconnect_at', '')
return 1
"""

# Flag a member disconnected and start its grace clock (member is kept).
_LUA_DISCONNECT = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'connected', '0', 'disconnect_at', ARGV[1], 'sid', '')
return 1
"""

# Atomically evict a member IFF it is expired (grace elapsed while disconnected,
# or last-seen older than stale_ttl while still "connected"). Returns the member
# hash (flat array) when it evicts, or an empty array otherwise. Because the
# DEL + SREM happen inside the script, exactly one replica wins the eviction.
_LUA_SWEEP_MEMBER = """
local h = redis.call('HGETALL', KEYS[1])
if #h == 0 then
  redis.call('SREM', KEYS[2], ARGV[1])
  return {}
end
local m = {}
for i = 1, #h, 2 do m[h[i]] = h[i + 1] end
local now = tonumber(ARGV[2])
local grace = tonumber(ARGV[3])
local stale = tonumber(ARGV[4])
local evict = false
if m['connected'] == '0' then
  local da = tonumber(m['disconnect_at'])
  if da ~= nil and (now - da) >= grace then evict = true end
else
  local ls = tonumber(m['last_seen'])
  if ls ~= nil and (now - ls) >= stale then evict = true end
end
if evict then
  redis.call('DEL', KEYS[1])
  redis.call('SREM', KEYS[2], ARGV[1])
  return h
end
return {}
"""


class RedisRoomRegistry:
    """Shared, multi-replica room/cursor state backed by Redis.

    Drop-in replacement for :class:`RoomRegistry` (same method surface) so the
    Socket.IO handlers are agnostic to which one is in use. Pass a configured
    ``redis.Redis`` client (``decode_responses=True``); tests inject a fake.
    """

    def __init__(self, client) -> None:
        self._r = client
        self._join = client.register_script(_LUA_JOIN)
        self._update = client.register_script(_LUA_UPDATE)
        self._touch = client.register_script(_LUA_TOUCH)
        self._disconnect = client.register_script(_LUA_DISCONNECT)
        self._sweep_member = client.register_script(_LUA_SWEEP_MEMBER)

    def join(
        self, workspace_id: str, client_id: str, identity_factory: IdentityFactory
    ) -> tuple[Member, bool]:
        user_id, color, label = identity_factory()
        now = time.time()
        reconnected = self._join(
            keys=[
                _member_key(workspace_id, client_id),
                _members_key(workspace_id),
                _WORKSPACES_KEY,
            ],
            args=[client_id, workspace_id, _s(now), user_id, color, label],
        )
        member = self.get(workspace_id, client_id)
        if member is None:  # pragma: no cover - lost a race with a concurrent sweep
            member = Member(
                user_id=user_id, client_id=client_id, color=color, label=label
            )
        return member, bool(reconnected)

    def snapshot(self, workspace_id: str, exclude_client_id: str | None = None) -> list[dict]:
        members_key = _members_key(workspace_id)
        client_ids = list(self._r.smembers(members_key))
        if not client_ids:
            return []
        pipe = self._r.pipeline()
        for cid in client_ids:
            pipe.hgetall(_member_key(workspace_id, cid))
        cursors = []
        for cid, raw in zip(client_ids, pipe.execute()):
            if cid == exclude_client_id:
                continue
            member = _member_from_map(raw)
            if member is not None:
                cursors.append(member.cursor())
        return cursors

    def update_cursor(
        self, workspace_id: str, client_id: str, x: float, y: float
    ) -> Member | None:
        ok = self._update(
            keys=[_member_key(workspace_id, client_id)],
            args=[_s(x), _s(y), _s(time.time())],
        )
        if not ok:
            return None
        return self.get(workspace_id, client_id)

    def touch(self, workspace_id: str, client_id: str) -> Member | None:
        ok = self._touch(
            keys=[_member_key(workspace_id, client_id)], args=[_s(time.time())]
        )
        if not ok:
            return None
        return self.get(workspace_id, client_id)

    def mark_disconnected(self, workspace_id: str, client_id: str) -> Member | None:
        ok = self._disconnect(
            keys=[_member_key(workspace_id, client_id)], args=[_s(time.time())]
        )
        if not ok:
            return None
        return self.get(workspace_id, client_id)

    def sweep(self, now: float, grace: float, stale_ttl: float) -> list[tuple[str, Member]]:
        expired: list[tuple[str, Member]] = []
        for workspace_id in list(self._r.smembers(_WORKSPACES_KEY)):
            members_key = _members_key(workspace_id)
            for client_id in list(self._r.smembers(members_key)):
                result = self._sweep_member(
                    keys=[_member_key(workspace_id, client_id), members_key],
                    args=[client_id, _s(now), _s(grace), _s(stale_ttl)],
                )
                if result:
                    member = _member_from_map(_flat_to_map(result))
                    if member is not None:
                        expired.append((workspace_id, member))
            # Prune an emptied workspace so it stops being swept.
            if self._r.scard(members_key) == 0:
                self._r.srem(_WORKSPACES_KEY, workspace_id)
        return expired

    # --- Introspection helpers (parity with RoomRegistry) ------------------

    def member_count(self, workspace_id: str) -> int:
        return int(self._r.scard(_members_key(workspace_id)))

    def workspaces(self) -> list[str]:
        return list(self._r.smembers(_WORKSPACES_KEY))

    def get(self, workspace_id: str, client_id: str) -> Member | None:
        return _member_from_map(self._r.hgetall(_member_key(workspace_id, client_id)))


def create_registry():
    """Return the registry implementation appropriate for the configuration.

    A ``REDIS_URL`` selects the shared :class:`RedisRoomRegistry` (multi-replica
    scaling, Phase 4); otherwise the in-process :class:`RoomRegistry` is used.
    """
    from .config import config

    if config.REDIS_URL:
        from redis import Redis

        client = Redis.from_url(config.REDIS_URL, decode_responses=True)
        return RedisRoomRegistry(client)
    return RoomRegistry()
