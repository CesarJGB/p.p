#!/usr/bin/env python3
"""Drive one scripted experiment against the live session and save a burst.

Usage: experiment.py --name cast2 --tap 895,490 --frames 45
"""
import argparse, json, socket, sys, time

def send(port, req, timeout=120):
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    s.sendall((json.dumps(req) + "\n").encode())
    buf = b""
    while b"\n" not in buf:
        chunk = s.recv(65536)
        if not chunk: break
        buf += chunk
    return json.loads(buf.decode().strip() or "{}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--port", type=int, default=7801)
    ap.add_argument("--tap", action="append", default=[], help="x,y[,hold]")
    ap.add_argument("--swipe", action="append", default=[], help="x1,y1,x2,y2[,dur]")
    ap.add_argument("--pre-frames", type=int, default=5)
    ap.add_argument("--frames", type=int, default=40)
    ap.add_argument("--budget", type=float, default=8.0)
    ap.add_argument("--after-wait", type=float, default=0.0)
    a = ap.parse_args()

    base = f"artifacts/burst/{a.name}"
    r = send(a.port, {"op": "burst", "dir": base, "n": a.pre_frames, "prefix": "pre", "budget": 5})
    print("pre", r.get("n"))
    for t in a.tap:
        parts = [float(v) for v in t.split(",")]
        send(a.port, {"op": "tap", "x": parts[0], "y": parts[1],
                      "hold": parts[2] if len(parts) > 2 else 0.06})
    for sw in a.swipe:
        p = [float(v) for v in sw.split(",")]
        send(a.port, {"op": "swipe", "x1": p[0], "y1": p[1], "x2": p[2], "y2": p[3],
                      "dur": p[4] if len(p) > 4 else 0.35})
    if a.after_wait:
        time.sleep(a.after_wait)
    r = send(a.port, {"op": "burst", "dir": base, "n": a.frames, "prefix": "f", "budget": a.budget})
    print(json.dumps({"saved": r.get("n"), "dir": base}))
    print(" ".join(f"{x['i']}:{x['t']}" for x in r.get("frames", [])))

if __name__ == "__main__":
    main()
