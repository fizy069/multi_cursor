"""Phase 6 — load test: simulate many concurrent cursor users.

Spins up N virtual users (async Socket.IO clients) that each connect to a
workspace and stream ``cursor_move`` events at a fixed rate, while recording the
``cursor_update`` broadcasts they receive back from every *other* user in their
workspace. This proves the concurrency target from the brief — "at least 100
concurrent users ... broadcast ... without noticeable lag" — and prints
throughput plus end-to-end (one-way) latency percentiles.

Latency trick
-------------
Every emitted move carries ``x = milliseconds-since-test-start``. When another
user receives that move, one-way latency = ``now_ms - x``. (Kept below
``MAX_COORD`` so the server accepts it, which caps a single run at ~100 s.)

Usage
-----
Against an already-running server (``python run.py`` or ``docker compose up``)::

    python scripts/load_test.py --url http://localhost:5000 --users 100

Self-contained smoke (starts an in-process server, no external deps)::

    python scripts/load_test.py --serve --users 60 --duration 10

Useful flags: ``--workspaces N`` (spread users across N rooms to exercise
isolation under load), ``--rate`` (moves/sec per user), ``--transport``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import statistics
import sys
import threading
import time

# Allow ``python scripts/load_test.py`` to import the ``app`` package (the
# project root is the parent of this scripts/ directory).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import socketio

# Keep emitted "timestamp" coordinates under the server's MAX_COORD bound.
_MAX_COORD = 100_000


class Stats:
    """Aggregate counters/latencies shared across all virtual users."""

    def __init__(self) -> None:
        self.connected = 0
        self.connect_errors = 0
        self.moves_sent = 0
        self.updates_recv = 0
        self.latencies_ms: list[float] = []


async def run_user(
    user_index: int,
    url: str,
    workspace_id: str,
    transport: str,
    duration: float,
    rate: float,
    start_wall: float,
    stats: Stats,
) -> None:
    """One virtual user: connect, stream moves, record received broadcasts."""
    sio = socketio.AsyncClient(reconnection=False)

    @sio.on("cursor_update")
    def _on_update(data):  # noqa: ANN001 - socketio callback
        stats.updates_recv += 1
        sent_ms = data.get("x")
        if isinstance(sent_ms, (int, float)):
            now_ms = (time.perf_counter() - start_wall) * 1000.0
            latency = now_ms - sent_ms
            # Ignore obviously bogus values (clock skew / non-timestamp coords).
            if 0 <= latency < 60_000:
                stats.latencies_ms.append(latency)

    client_id = f"load-{workspace_id}-{user_index}"
    try:
        try:
            await sio.connect(
                url,
                transports=[transport],
                auth={"workspaceId": workspace_id, "clientId": client_id},
                wait_timeout=10,
            )
        except Exception as exc:  # connection failures are part of the metrics
            stats.connect_errors += 1
            print(f"  user {user_index}: connect failed: {exc}", file=sys.stderr)
            return

        stats.connected += 1
        interval = 1.0 / rate if rate > 0 else 0.05
        deadline = time.perf_counter() + duration
        while time.perf_counter() < deadline:
            elapsed_ms = (time.perf_counter() - start_wall) * 1000.0
            x = elapsed_ms if elapsed_ms < _MAX_COORD else _MAX_COORD - 1
            await sio.emit("cursor_move", {"x": x, "y": float(random.randint(0, 1000))})
            stats.moves_sent += 1
            await asyncio.sleep(interval)
    finally:
        try:
            await sio.disconnect()
        except Exception:
            pass
        # Explicitly close the underlying aiohttp session to avoid noisy
        # "Unclosed client session" warnings at interpreter shutdown.
        try:
            eio = getattr(sio, "eio", None)
            http = getattr(eio, "http", None)
            if http is not None and not http.closed:
                await http.close()
        except Exception:
            pass


async def drive(args, stats: Stats) -> None:
    start_wall = time.perf_counter()
    tasks = []
    for i in range(args.users):
        workspace_id = f"ws{i % args.workspaces}" if args.workspaces > 1 else args.workspace
        tasks.append(
            asyncio.create_task(
                run_user(
                    i, args.url, workspace_id, args.transport,
                    args.duration, args.rate, start_wall, stats,
                )
            )
        )
        # Stagger connects so we don't hammer the handshake all at once.
        if args.ramp > 0:
            await asyncio.sleep(args.ramp)
    await asyncio.gather(*tasks)


def _start_inproc_server(host: str, port: int) -> None:
    """Start the real server in a background thread for --serve smoke runs."""
    from app.server import create_app

    app, sio = create_app()
    sio.run(app, host=host, port=port, allow_unsafe_werkzeug=True)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[k]


def main() -> int:
    parser = argparse.ArgumentParser(description="Cursor tracking load test")
    parser.add_argument("--url", default="http://localhost:5000")
    parser.add_argument("--users", type=int, default=100)
    parser.add_argument("--duration", type=float, default=15.0, help="seconds")
    parser.add_argument("--rate", type=float, default=20.0, help="moves/sec per user")
    parser.add_argument("--workspace", default="loadtest")
    parser.add_argument("--workspaces", type=int, default=1, help="spread users across N rooms")
    parser.add_argument("--transport", default="websocket", choices=["websocket", "polling"])
    parser.add_argument("--ramp", type=float, default=0.02, help="seconds between connects")
    parser.add_argument("--serve", action="store_true", help="start an in-process server first")
    parser.add_argument("--serve-host", default="127.0.0.1")
    parser.add_argument("--serve-port", type=int, default=5097)
    args = parser.parse_args()

    if args.serve:
        threading.Thread(
            target=_start_inproc_server, args=(args.serve_host, args.serve_port), daemon=True
        ).start()
        args.url = f"http://{args.serve_host}:{args.serve_port}"
        time.sleep(2.0)  # let the server bind

        # Quiet the dev server's verbose Socket.IO event logging (and the benign
        # Werkzeug WebSocket-close artifact) so the load-test summary is readable.
        # Done AFTER boot because create_app() raises these levels back to INFO.
        # The script reports via print(), not logging, so disabling logging here
        # only affects the embedded server's noise.
        import logging

        logging.disable(logging.CRITICAL)

    print(
        f"Load test: {args.users} users, {args.duration}s, "
        f"{args.rate} moves/s each, {args.workspaces} workspace(s) -> {args.url}"
    )

    stats = Stats()
    wall_start = time.perf_counter()
    asyncio.run(drive(args, stats))
    wall = time.perf_counter() - wall_start

    sent_rate = stats.moves_sent / wall if wall else 0
    recv_rate = stats.updates_recv / wall if wall else 0
    lat = stats.latencies_ms

    print("\n=== Results ===")
    print(f"connected users     : {stats.connected}/{args.users} (errors: {stats.connect_errors})")
    print(f"wall time           : {wall:.1f}s")
    print(f"moves sent          : {stats.moves_sent}  (~{sent_rate:,.0f}/s)")
    print(f"updates received    : {stats.updates_recv}  (~{recv_rate:,.0f}/s)")
    if lat:
        print(
            "latency ms          : "
            f"p50={_percentile(lat, 50):.1f} "
            f"p95={_percentile(lat, 95):.1f} "
            f"p99={_percentile(lat, 99):.1f} "
            f"max={max(lat):.1f} "
            f"mean={statistics.fmean(lat):.1f}"
        )
    else:
        print("latency ms          : (no broadcasts received)")

    # Success = (almost) everyone connected and broadcasts actually flowed.
    ok = stats.connected >= max(1, int(args.users * 0.95)) and stats.updates_recv > 0
    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
