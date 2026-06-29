"""Manual end-to-end check: real server + two live Socket.IO clients.

Starts the actual Socket.IO server in a background thread and connects two
real python-socketio clients over a live transport. Verifies that a cursor
move from client A is delivered to client B (and not echoed to A).

Run:
    python e2e_check.py
"""

import threading
import time

import socketio

from app.server import create_app

HOST = "127.0.0.1"
PORT = 5099


def start_server():
    app, sio = create_app()
    sio.run(app, host=HOST, port=PORT, allow_unsafe_werkzeug=True)


def main() -> int:
    t = threading.Thread(target=start_server, daemon=True)
    t.start()
    time.sleep(2.0)  # let the server bind

    url = f"http://{HOST}:{PORT}"

    a = socketio.Client()
    b = socketio.Client()

    a_welcome = {}
    b_received = []
    a_received = []

    @a.on("session_welcome")
    def _aw(data):
        a_welcome.update(data)

    @a.on("cursor_update")
    def _au(data):
        a_received.append(data)

    @b.on("cursor_update")
    def _bu(data):
        b_received.append(data)

    a.connect(url, transports=["websocket"])
    b.connect(url, transports=["websocket"])
    time.sleep(0.5)

    assert a_welcome.get("userId"), "client A did not receive session_welcome"
    print("PASS: A got identity:", a_welcome)

    a.emit("cursor_move", {"x": 123, "y": 456})
    time.sleep(0.5)

    assert b_received, "client B did not receive cursor_update"
    upd = b_received[-1]
    assert upd["x"] == 123 and upd["y"] == 456, f"bad coords: {upd}"
    assert upd["userId"] == a_welcome["userId"], "userId mismatch"
    print("PASS: B received A's cursor_update over a live socket:", upd)

    assert a_received == [], "sender should not receive its own cursor_update"
    print("PASS: A did not get its own move echoed back")

    # Disconnect A; B should see user_left.
    b_left = []
    b.on("user_left", lambda data: b_left.append(data))
    a.disconnect()
    time.sleep(0.5)
    assert b_left and b_left[-1]["userId"] == a_welcome["userId"], "no user_left"
    print("PASS: B received user_left for A:", b_left[-1])

    b.disconnect()
    print("\nALL END-TO-END CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
