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
This registry is **per-process** in-memory state. Phase 4 moves the shared
snapshot into Redis so any replica can serve it; until then a single process
owns the authoritative view for the rooms it hosts.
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
