"""Application factory: builds the Flask app and the Socket.IO server.

Usage:
    from app.server import create_app
    app, socketio = create_app()
    socketio.run(app, host=..., port=...)

Keeping construction in a factory makes the app importable from tests and from
multiple entry points (the dev runner in ``run.py`` and, later, a WSGI server
such as gunicorn/eventlet in production).
"""

from flask import Flask, jsonify, send_from_directory
from flask_socketio import SocketIO

from .config import config
from .events import register_handlers


def create_app() -> tuple[Flask, SocketIO]:
    """Create and configure the Flask app and Socket.IO server."""
    app = Flask(__name__, static_folder=None)
    app.config["SECRET_KEY"] = config.SECRET_KEY

    # message_queue stays None until a REDIS_URL is configured (Phase 4). With
    # it set, broadcasts fan out across every replica connected to the queue.
    message_queue = config.REDIS_URL or None

    socketio = SocketIO(
        app,
        cors_allowed_origins=config.CORS_ALLOWED_ORIGINS,
        message_queue=message_queue,
        async_mode=config.ASYNC_MODE,
        logger=True,
        engineio_logger=False,
    )

    register_handlers(socketio)

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    # Serve the demo client straight from the Flask app for convenience.
    @app.get("/")
    def index():
        return send_from_directory("../client", "index.html")

    @app.get("/<path:filename>")
    def client_assets(filename: str):
        return send_from_directory("../client", filename)

    return app, socketio
