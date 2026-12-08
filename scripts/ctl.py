#!/usr/bin/env python3
"""Tiny client for scripts/live_session.py.

Examples:
  .venv/bin/python scripts/ctl.py ping
  .venv/bin/python scripts/ctl.py snap artifacts/frames/a.png
  .venv/bin/python scripts/ctl.py tap 700 500
  .venv/bin/python scripts/ctl.py swipe 300 500 420 500 0.5
  .venv/bin/python scripts/ctl.py drag 400 300 500 300 1.5
  .venv/bin/python scripts/ctl.py stats
  .venv/bin/python scripts/ctl.py quit
"""
from __future__ import annotations

import argparse
import json
import socket
import sys


def send(port: int, req: dict, timeout: float = 60.0) -> dict:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode().strip() or "{}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7801)
    ap.add_argument("action", choices=["ping", "snap", "tap", "swipe", "hold",
                                       "drag", "key", "stats", "quit"])
    ap.add_argument("args", nargs="*")
    args = ap.parse_args()

    a = args.args
    if args.action == "ping":
        req = {"op": "ping"}
    elif args.action == "stats":
        req = {"op": "stats"}
    elif args.action == "quit":
        req = {"op": "quit"}
    elif args.action == "snap":
        req = {"op": "snap", "path": a[0] if a else "artifacts/frames/snap.png"}
    elif args.action == "tap":
        req = {"op": "tap", "x": float(a[0]), "y": float(a[1]),
               "hold": float(a[2]) if len(a) > 2 else 0.06}
    elif args.action == "hold":
        req = {"op": "hold", "x": float(a[0]), "y": float(a[1]),
               "dur": float(a[2]) if len(a) > 2 else 1.0}
    elif args.action == "swipe":
        req = {"op": "swipe", "x1": float(a[0]), "y1": float(a[1]),
               "x2": float(a[2]), "y2": float(a[3]),
               "dur": float(a[4]) if len(a) > 4 else 0.35}
    elif args.action == "drag":
        req = {"op": "draghold", "x1": float(a[0]), "y1": float(a[1]),
               "x2": float(a[2]), "y2": float(a[3]),
               "dur": float(a[4]) if len(a) > 4 else 1.0}
    else:
        req = {"op": "key", "code": int(a[0])}

    resp = send(args.port, req)
    print(json.dumps(resp))
    return 0 if resp.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())