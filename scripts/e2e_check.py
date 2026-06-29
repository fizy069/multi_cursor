"""Manual end-to-end check against a RUNNING server (real WebSocket path).

Not part of the pytest suite — run while `python run.py` is live:
    python scripts/e2e_check.py
"""

import sys
import time

import socketio

URL = "http://127.0.0.1:5000"

a = socketio.Client()
b = socketio.Client()

state = {
    "a_welcome": None,
    "b_welcome": None,
    "b_saw_join": False,
    "b_cursor_update": None,
    "a_self_echo": False,
    "b_saw_left": False,
}


@a.on("session_welcome")
def _a_welcome(d):
    state["a_welcome"] = d


@a.on("cursor_update")
def _a_cursor(d):
    state["a_self_echo"] = True  # should never fire for our own move


@b.on("session_welcome")
def _b_welcome(d):
    state["b_welcome"] = d


@b.on("user_join")
def _b_join(d):
    state["b_saw_join"] = True


@b.on("cursor_update")
def _b_cursor(d):
    state["b_cursor_update"] = d


@b.on("user_left")
def _b_left(d):
    state["b_saw_left"] = True


def main() -> int:
    b.connect(URL, transports=["websocket"])
    time.sleep(0.3)
    a.connect(URL, transports=["websocket"])
    time.sleep(0.5)  # allow welcome + user_join to propagate

    a.emit("cursor_move", {"x": 123, "y": 456})
    time.sleep(0.5)

    a.disconnect()
    time.sleep(0.5)

    ok = True

    def check(name, cond):
        nonlocal ok
        print(("PASS" if cond else "FAIL"), name)
        ok = ok and cond

    check("A received its own identity", state["a_welcome"] is not None)
    check("B received its own identity", state["b_welcome"] is not None)
    check(
        "A and B have distinct userIds",
        state["a_welcome"] and state["b_welcome"]
        and state["a_welcome"]["userId"] != state["b_welcome"]["userId"],
    )
    check("B was notified of A joining", state["b_saw_join"])
    check("B received A's cursor_update", state["b_cursor_update"] is not None)
    check(
        "cursor_update carried correct coords + identity",
        state["b_cursor_update"]
        and state["b_cursor_update"]["x"] == 123
        and state["b_cursor_update"]["y"] == 456
        and state["b_cursor_update"]["color"].startswith("#"),
    )
    check("A did NOT receive an echo of its own move", not state["a_self_echo"])
    check("B was notified of A leaving", state["b_saw_left"])

    b.disconnect()
    print("\nRESULT:", "ALL PASSED" if ok else "FAILURES PRESENT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
