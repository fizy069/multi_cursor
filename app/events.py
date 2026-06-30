"""Socket.IO event handlers for live cursor tracking (Phases 1-3).

Event contract
--------------
Client -> Server:
    ``cursor_move``  payload: ``{ "x": <number>, "y": <number> }``
    ``heartbeat``    payload: *(none)* — refreshes the server-side last-seen clock.

Connection handshake (client -> server, via Socket.IO ``auth`` or query string):
    ``workspaceId``  the room to join (defaults to ``config.DEFAULT_WORKSPACE``).
    ``clientId``     a stable, client-persisted id used to resume identity across
                     reconnects. If absent, a fresh one is generated and returned.

Server -> Client:
    ``session_welcome``  ``{ userId, clientId, color, label, workspaceId, reconnected }``
        Sent once to the connecting socket so it knows its identity and which
        ``clientId`` to persist for future reconnects.
    ``workspace_snapshot`` ``{ workspaceId, cursors: [ { userId, color, label, x, y } ] }``
        Sent once to the connecting socket: the current cursors of everyone else
        already in the room (Phase 2).
    ``user_join``  ``{ userId, color, label }``   broadcast to the room (not self).
    ``cursor_update`` ``{ userId, x, y, color, label }`` broadcast to the room (not self).
    ``user_left``  ``{ userId }``  emitted to the room when a member truly leaves
        (after the reconnection grace window) or is reaped as a stale zombie.

Design (Phase 2 & 3)
--------------------
- **Rooms keyed by ``workspaceId``** isolate workspaces: a cursor move only fans
  out to sockets in the same room.
- **Authoritative per-room state** lives in a :class:`RoomRegistry`; the joining
  client receives an immediate snapshot so cursors appear without waiting for the
  next move.
- **Stable identity via ``clientId``**: a brief disconnect keeps the member alive
  for ``RECONNECT_GRACE`` seconds. Reconnecting with the same ``clientId`` resumes
  the same userId/color/label and emits **no** join/leave churn.
- **Sweeper**: a background task periodically evicts members whose grace window
  elapsed (real leave) or whose cursor went stale past ``CURSOR_TTL`` (zombie),
  emitting ``user_left`` so clients stay consistent.
"""

import logging
import math
import re
import time

from flask import request, session
from flask_socketio import SocketIO, emit, join_room

from .config import config
from .identity import default_label, new_user_id, next_color
from .state import create_registry

logger = logging.getLogger(__name__)

# Allowed shape for client-supplied workspace/client ids. Sanitising these keeps
# room names predictable and rejects oversized/garbage values at the boundary.
_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def _clean_id(value: object) -> str | None:
    """Return a sanitised id string, or ``None`` if ``value`` is unusable."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or not _ID_RE.fullmatch(value):
        return None
    return value


def _valid_coord(value: object) -> float | None:
    """Validate a cursor coordinate: finite number within configured bounds.

    Note ``bool`` is a subclass of ``int`` and is explicitly rejected so that
    ``True``/``False`` cannot masquerade as ``1``/``0`` coordinates.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    coord = float(value)
    if not math.isfinite(coord) or abs(coord) > config.MAX_COORD:
        return None
    return coord


def _new_identity() -> tuple[str, str, str]:
    """Mint a fresh ``(user_id, color, label)`` triple for a new member."""
    user_id = new_user_id()
    return user_id, next_color(), default_label(user_id)


def register_handlers(socketio: SocketIO):
    """Attach cursor-tracking handlers and return the backing registry.

    The registry and a ``run_sweep_once`` helper are also attached to
    ``socketio`` so tests can drive cleanup deterministically. The concrete
    registry (in-process vs. Redis-backed for multi-replica scaling) is chosen
    by :func:`create_registry` from configuration.
    """

    registry = create_registry()

    @socketio.on("connect")
    def handle_connect(auth=None):
        auth = auth if isinstance(auth, dict) else {}

        workspace_id = (
            _clean_id(auth.get("workspaceId"))
            or _clean_id(request.args.get("workspaceId"))
            or config.DEFAULT_WORKSPACE
        )
        client_id = (
            _clean_id(auth.get("clientId"))
            or _clean_id(request.args.get("clientId"))
            or new_user_id()
        )

        member, reconnected = registry.join(workspace_id, client_id, _new_identity)
        member.sid = request.sid

        # Persist routing keys on the socket session for later events.
        session["workspace_id"] = workspace_id
        session["client_id"] = client_id

        join_room(workspace_id)

        # 1) Tell the new client who it is (and which clientId to persist).
        emit(
            "session_welcome",
            {
                "userId": member.user_id,
                "clientId": client_id,
                "color": member.color,
                "label": member.label,
                "workspaceId": workspace_id,
                "reconnected": reconnected,
            },
        )

        # 2) Send the current snapshot of everyone else already in the room.
        emit(
            "workspace_snapshot",
            {
                "workspaceId": workspace_id,
                "cursors": registry.snapshot(workspace_id, exclude_client_id=client_id),
            },
        )

        # 3) Announce a genuinely new member to the rest of the room. A reconnect
        #    within the grace window is silent — the others never saw a leave.
        if not reconnected:
            emit("user_join", member.identity(), room=workspace_id, include_self=False)
            logger.info("join ws=%s user=%s sid=%s", workspace_id, member.user_id, request.sid)
        else:
            logger.info("reconnect ws=%s user=%s sid=%s", workspace_id, member.user_id, request.sid)

    @socketio.on("cursor_move")
    def handle_cursor_move(data):
        workspace_id = session.get("workspace_id")
        client_id = session.get("client_id")
        if not workspace_id or not client_id or not isinstance(data, dict):
            return

        x = _valid_coord(data.get("x"))
        y = _valid_coord(data.get("y"))
        if x is None or y is None:
            return

        member = registry.update_cursor(workspace_id, client_id, x, y)
        if member is None:
            return

        emit(
            "cursor_update",
            {
                "userId": member.user_id,
                "x": x,
                "y": y,
                "color": member.color,
                "label": member.label,
            },
            room=workspace_id,
            include_self=False,
        )

    @socketio.on("heartbeat")
    def handle_heartbeat(_data=None):
        workspace_id = session.get("workspace_id")
        client_id = session.get("client_id")
        if workspace_id and client_id:
            registry.touch(workspace_id, client_id)

    @socketio.on("disconnect")
    def handle_disconnect():
        workspace_id = session.get("workspace_id")
        client_id = session.get("client_id")
        if not workspace_id or not client_id:
            return

        # Do NOT emit user_left yet: keep the member alive for the grace window so
        # a quick reconnect resumes cleanly. The sweeper emits user_left if the
        # window elapses without a reconnect.
        registry.mark_disconnected(workspace_id, client_id)
        logger.info("disconnect ws=%s client=%s (grace started)", workspace_id, client_id)

    # --- Background cleanup -------------------------------------------------

    def run_sweep_once():
        """Run a single sweep, emit ``user_left`` for evictions, return them."""
        expired = registry.sweep(
            time.time(), grace=config.RECONNECT_GRACE, stale_ttl=config.CURSOR_TTL
        )
        for workspace_id, member in expired:
            socketio.emit("user_left", {"userId": member.user_id}, room=workspace_id)
            logger.info("expire ws=%s user=%s", workspace_id, member.user_id)
        return expired

    def _sweeper_loop():
        while True:
            socketio.sleep(config.SWEEP_INTERVAL)
            try:
                run_sweep_once()
            except Exception:  # pragma: no cover - defensive, keep the loop alive
                logger.exception("sweeper iteration failed")

    # Expose for deterministic testing and external introspection.
    socketio.cursor_registry = registry
    socketio.run_sweep_once = run_sweep_once

    if config.SWEEPER_ENABLED:
        socketio.start_background_task(_sweeper_loop)

    return registry
