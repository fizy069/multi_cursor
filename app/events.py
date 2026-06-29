"""Socket.IO event handlers for live cursor tracking (Phase 1).

Event contract
--------------
Client -> Server:
    ``cursor_move``  payload: ``{ "x": <number>, "y": <number> }``

Server -> Client:
    ``session_welcome`` payload: ``{ "userId", "color", "label" }``
        Sent once to the connecting socket so the client knows its own identity.
    ``user_join``       payload: ``{ "userId", "color", "label" }``
        Broadcast to everyone else when a new user connects.
    ``cursor_update``   payload: ``{ "userId", "x", "y", "color", "label" }``
        Broadcast to everyone else when a user moves their cursor.
    ``user_left``       payload: ``{ "userId" }``
        Broadcast to everyone else when a user disconnects.

Phase 1 scope: a single global "room" (default Socket.IO namespace) with no
workspace isolation yet — that arrives in Phase 2. Per-connection identity is
stored in the Flask-SocketIO session so it survives across events on the same
socket without any shared global state.
"""

import logging

from flask import request
from flask_socketio import SocketIO, emit

from .identity import default_label, new_user_id, next_color

logger = logging.getLogger(__name__)


def register_handlers(socketio: SocketIO) -> None:
    """Attach all cursor-tracking event handlers to ``socketio``."""

    @socketio.on("connect")
    def handle_connect() -> None:
        user = {
            "userId": new_user_id(),
            "color": next_color(),
            "label": default_label(""),
        }
        user["label"] = default_label(user["userId"])

        # Persist identity on the socket session for later events/disconnect.
        from flask import session

        session["user"] = user

        # Tell the new client who it is.
        emit("session_welcome", user)

        # Announce the new user to everyone already connected.
        emit("user_join", user, broadcast=True, include_self=False)

        logger.info("connect sid=%s user=%s", request.sid, user["userId"])

    @socketio.on("cursor_move")
    def handle_cursor_move(data: dict) -> None:
        from flask import session

        user = session.get("user")
        if not user or not isinstance(data, dict):
            return

        x = data.get("x")
        y = data.get("y")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            return

        emit(
            "cursor_update",
            {
                "userId": user["userId"],
                "x": x,
                "y": y,
                "color": user["color"],
                "label": user["label"],
            },
            broadcast=True,
            include_self=False,
        )

    @socketio.on("disconnect")
    def handle_disconnect() -> None:
        from flask import session

        user = session.get("user")
        if not user:
            return

        emit("user_left", {"userId": user["userId"]}, broadcast=True, include_self=False)
        logger.info("disconnect sid=%s user=%s", request.sid, user["userId"])
