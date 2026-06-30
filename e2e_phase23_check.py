"""Live end-to-end check for Phase 2 & 3 over a real WebSocket transport.

Starts the actual Socket.IO server in a background thread (with the sweeper
running and a short grace/TTL) and drives real python-socketio clients to prove:

  Phase 2
    - workspace isolation (a move in workspace A is invisible in workspace B)
    - join snapshot delivers existing cursors to a newcomer
  Phase 3
    - reconnect with the same clientId resumes identity (no ghost)
    - a real disconnect eventually yields user_left after the grace window
    - the sweeper reaps the member

Run:
    python e2e_phase23_check.py
"""

import os
import threading
import time

# Timings for the check (read at import time by config). Grace is generous
# enough that a reconnect lands inside the window even with the Werkzeug dev
# server's WebSocket-close latency; the sweep interval stays short so the
# eventual leave is observed quickly.
os.environ.setdefault("RECONNECT_GRACE", "5")
os.environ.setdefault("CURSOR_TTL", "60")
os.environ.setdefault("SWEEP_INTERVAL", "1")

import socketio  # noqa: E402

from app.server import create_app  # noqa: E402

HOST = "127.0.0.1"
PORT = 5098
URL = f"http://{HOST}:{PORT}"


def start_server():
    app, sio = create_app()
    sio.run(app, host=HOST, port=PORT, allow_unsafe_werkzeug=True)


def _client():
    return socketio.Client(reconnection=False)


def main() -> int:
    threading.Thread(target=start_server, daemon=True).start()
    time.sleep(2.0)

    ok = True

    def check(name, cond):
        nonlocal ok
        print(("PASS" if cond else "FAIL"), name)
        ok = ok and cond

    # --- Phase 2: workspace isolation -----------------------------------
    a = _client()  # workspace alpha
    b = _client()  # workspace beta
    a_updates, b_updates = [], []
    a.on("cursor_update", lambda d: a_updates.append(d))
    b.on("cursor_update", lambda d: b_updates.append(d))

    a.connect(URL, transports=["websocket"], auth={"workspaceId": "alpha", "clientId": "ca"})
    b.connect(URL, transports=["websocket"], auth={"workspaceId": "beta", "clientId": "cb"})
    time.sleep(0.5)

    a.emit("cursor_move", {"x": 11, "y": 22})
    time.sleep(0.5)
    check("cross-workspace move is isolated (beta saw nothing)", b_updates == [])

    # --- Phase 2: join snapshot -----------------------------------------
    a2_snapshot = {}
    a2 = _client()  # joins alpha after ca has moved
    a2.on("workspace_snapshot", lambda d: a2_snapshot.update(d))
    a2.connect(URL, transports=["websocket"], auth={"workspaceId": "alpha", "clientId": "ca2"})
    time.sleep(0.5)
    cursors = a2_snapshot.get("cursors", [])
    check(
        "newcomer snapshot carries existing cursor position",
        any(c.get("x") == 11 and c.get("y") == 22 for c in cursors),
    )

    # --- Phase 3: reconnect resumes identity ----------------------------
    welcomes = []
    r1 = _client()
    r1.on("session_welcome", lambda d: welcomes.append(d))
    r1.connect(URL, transports=["websocket"], auth={"workspaceId": "gamma", "clientId": "stable"})
    time.sleep(0.4)
    first_id = welcomes[-1]["userId"]
    r1.disconnect()
    time.sleep(0.3)  # still within grace

    r2 = _client()
    r2.on("session_welcome", lambda d: welcomes.append(d))
    r2.connect(URL, transports=["websocket"], auth={"workspaceId": "gamma", "clientId": "stable"})
    time.sleep(0.4)
    check("reconnect resumed same userId", welcomes[-1]["userId"] == first_id)
    check("reconnect flagged reconnected=True", welcomes[-1]["reconnected"] is True)

    # --- Phase 3: real leave after grace --------------------------------
    obs_left = []
    obs = _client()
    obs.on("user_left", lambda d: obs_left.append(d))
    obs.connect(URL, transports=["websocket"], auth={"workspaceId": "delta", "clientId": "obs"})
    time.sleep(0.3)

    leaver_welcome = {}
    leaver = _client()
    leaver.on("session_welcome", lambda d: leaver_welcome.update(d))
    leaver.connect(URL, transports=["websocket"], auth={"workspaceId": "delta", "clientId": "leaver"})
    time.sleep(0.4)
    leaver.disconnect()

    # Wait beyond grace + a sweep interval for the sweeper to reap.
    time.sleep(7.0)
    check(
        "user_left emitted after grace window",
        any(d.get("userId") == leaver_welcome.get("userId") for d in obs_left),
    )

    for c in (a, b, a2, r2, obs):
        try:
            c.disconnect()
        except Exception:
            pass

    print("\nRESULT:", "ALL PASSED" if ok else "FAILURES PRESENT")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
