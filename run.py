"""Development entry point.

Run with:
    python run.py

For production, prefer an eventlet/gevent WSGI server fronted by Nginx with
sticky sessions (see README, Phase 4/7).
"""

from app.config import config
from app.server import create_app

app, socketio = create_app()

if __name__ == "__main__":
    socketio.run(
        app,
        host=config.HOST,
        port=config.PORT,
        debug=config.DEBUG,
    )
