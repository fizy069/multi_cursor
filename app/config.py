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

    # --- Phase 2: rooms / workspaces ------------------------------------
    # Workspace used when a client connects without specifying one.
    DEFAULT_WORKSPACE: str = os.getenv("DEFAULT_WORKSPACE", "lobby").strip() or "lobby"

    # --- Phase 3: reconnection & robustness -----------------------------
    # How long (seconds) a disconnected member is kept before being declared
    # "left". A reconnect with the same clientId inside this window resumes the
    # same identity — preventing ghost users on brief network blips.
    RECONNECT_GRACE: float = float(os.getenv("RECONNECT_GRACE", "10"))

    # Hard TTL (seconds) for a cursor that still looks connected but has gone
    # silent (no move/heartbeat) — defends against zombie sockets the transport
    # failed to reap. Must be comfortably larger than the client heartbeat.
    CURSOR_TTL: float = float(os.getenv("CURSOR_TTL", "60"))

    # How often (seconds) the background sweeper runs.
    SWEEP_INTERVAL: float = float(os.getenv("SWEEP_INTERVAL", "5"))

    # Reject cursor coordinates whose absolute value exceeds this bound (defends
    # against malformed/oversized payloads). Generous enough for any real screen.
    MAX_COORD: float = float(os.getenv("MAX_COORD", "100000"))

    # Whether the background sweeper auto-starts. Disabled in unit tests, which
    # drive the sweep deterministically instead of relying on a timer thread.
    SWEEPER_ENABLED: bool = _bool(os.getenv("SWEEPER_ENABLED"), default=True)


config = Config()
