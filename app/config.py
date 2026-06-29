"""Runtime configuration loaded from environment variables.

Values are read once at import time from the process environment (optionally
populated from a local ``.env`` file via python-dotenv). Keeping configuration
in one place makes it easy to override behaviour per-deployment without code
changes.
"""

import os

from dotenv import load_dotenv

# Load a local .env file if present. In production the variables are expected
# to be injected by the orchestrator (Docker/Compose/Kubernetes) instead.
load_dotenv()


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    """Strongly-typed view over the supported environment variables."""

    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "5000"))
    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-secret-change-me")
    DEBUG: bool = _bool(os.getenv("FLASK_DEBUG"), default=False)

    # "*" allows any origin (convenient for local demos). In production this
    # should be set to the explicit front-end origin(s).
    CORS_ALLOWED_ORIGINS: str | list[str]

    _raw_cors = os.getenv("CORS_ALLOWED_ORIGINS", "*").strip()
    CORS_ALLOWED_ORIGINS = (
        "*" if _raw_cors == "*" else [o.strip() for o in _raw_cors.split(",") if o.strip()]
    )

    # Empty string => single-server / in-process broadcasting (Phases 0-3).
    # A redis:// URL wires Flask-SocketIO to a Redis message queue (Phase 4).
    REDIS_URL: str = os.getenv("REDIS_URL", "").strip()

    # Socket.IO async worker model. "threading" works on every Python version
    # (and still serves WebSockets via simple-websocket), which is convenient
    # for local dev and tests. For high-concurrency production, switch to
    # "eventlet" or "gevent" on a compatible Python runtime (see README).
    ASYNC_MODE: str = os.getenv("ASYNC_MODE", "threading").strip() or "threading"


config = Config()
