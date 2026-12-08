#!/usr/bin/env python3
"""Long-lived interactive session: keeps one capture stream open and executes
commands received as newline-delimited JSON on a local TCP port.

Run in background:
    PYTHONPATH=src nohup .venv/bin/python scripts/live_session.py --port 7801 \
        > logs/session.log 2>&1 &

Client helper: scripts/ctl.py (or any netcat).

Supported ops (all coordinates are in the captured video frame, e.g. 1024x640):
  {"op":"ping"}
  {"op":"snap","path":"artifacts/frames/x.png"}        -> save newest frame
  {"op":"tap","x":500,"y":320}
  {"op":"swipe","x1":..,"y1":..,"x2":..,"y2":..,"dur":0.4}
  {"op":"hold","x":..,"y":..,"dur":1.2}                -> press & hold still
  {"op":"draghold","x1":..,"y1":..,"x2":..,"y2":..,"dur":1.2}
  {"op":"key","code":4}
  {"op":"stats"}
  {"op":"quit"}

A `--stop-file` (default artifacts/STOP) halts the loop immediately: safety stop.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from petit.scrcpy import ScrcpyClient  # noqa: E402


class Session:
    def __init__(self, client: ScrcpyClient, stop_file: Path) -> None:
        self.client = client
        self.stop_file = stop_file
        self.t0 = time.time()
        self.ops = 0

    def handle(self, req: dict) -> dict:
        op = req.get("op", "")
        c = self.client
        self.ops += 1
        try:
            if op == "ping":
                return {"ok": True, "t": round(time.time(), 3), "ops": self.ops}
            if op == "stats":
                return {"ok": True, **c.stats()}
            if op == "snap":
                path = Path(req.get("path", "artifacts/frames/snap.png"))
                path.parent.mkdir(parents=True, exist_ok=True)
                frame, seq = c.wait_frame(timeout=req.get("timeout", 3.0))
                if frame is None:
                    return {"ok": False, "error": "no frame"}
                if req.get("gray"):
                    cv2.imwrite(str(path), frame)
                else:
                    cv2.imwrite(str(path), frame)
                h, w = frame.shape[:2]
                return {"ok": True, "path": str(path), "w": w, "h": h, "seq": seq}
            if op == "seq":
                # Timeline executor: [{"sleep":0.2},{"act":"down","x":..,"y":..},
                #  {"act":"move","x":..,"y":..},{"act":"shot","tag":"x"},{"act":"up"}]
                path = Path(req.get("out", "artifacts/burst/seq"))
                path.mkdir(parents=True, exist_ok=True)
                log: list[dict] = []
                t0 = time.time()
                for step in req.get("steps", []):
                    act = step.get("act", "sleep")
                    if step.get("sleep"):
                        time.sleep(float(step["sleep"]))
                    if act == "down":
                        c.hold_start(float(step["x"]), float(step["y"]))
                    elif act == "move":
                        c.hold_move(float(step["x"]), float(step["y"]))
                    elif act == "up":
                        c.hold_end(float(step.get("x", 0)), float(step.get("y", 0)))
                    elif act == "tap":
                        c.tap(float(step["x"]), float(step["y"]),
                              hold_s=float(step.get("hold", 0.06)))
                    elif act == "shot":
                        fr, sq = c.wait_frame(timeout=1.5)
                        if fr is not None:
                            fp = path / f"{step.get('tag', 's')}.jpg"
                            cv2.imwrite(str(fp), fr, [cv2.IMWRITE_JPEG_QUALITY, 92])
                            log.append({"tag": step.get("tag"), "t": round(time.time() - t0, 3),
                                        "seq": sq, "path": str(fp)})
                    elif act == "sleep":
                        pass
                    else:
                        return {"ok": False, "error": f"bad step {step}"}
                return {"ok": True, "dir": str(path), "shots": log}
            if op == "aimrec":
                # press, steer the cast reticle, optional release; record every step
                path = Path(req.get("out", "artifacts/burst/aim"))
                path.mkdir(parents=True, exist_ok=True)
                x, y = float(req["x"]), float(req["y"])
                dx, dy = float(req.get("dx", 0)), float(req.get("dy", 0))
                steps = int(req.get("steps", 10))
                step_ms = float(req.get("step_ms", 70))
                shots: list[dict] = []

                def shot(tag: str) -> None:
                    fr, sq = c.wait_frame(timeout=1.5)
                    if fr is None:
                        return
                    fp = path / f"{tag}.jpg"
                    cv2.imwrite(str(fp), fr, [cv2.IMWRITE_JPEG_QUALITY, 92])
                    shots.append({"tag": tag, "path": str(fp), "seq": sq})

                shot("00_before")
                c.hold_start(x, y)
                time.sleep(req.get("pre_hold", 0.15))
                shot("01_down")
                for i in range(1, steps + 1):
                    fx, fy = x + dx * i / steps, y + dy * i / steps
                    c.hold_move(fx, fy)
                    time.sleep(step_ms / 1000.0)
                    shot(f"{i+1:02d}_move")
                if req.get("release", True):
                    fx, fy = x + dx, y + dy
                    c.hold_end(fx, fy)
                    t_rel = time.time()
                    for j in range(int(req.get("after", 8))):
                        shot(f"{steps+2+j:02d}_after")
                    shots.append({"tag": "release_at", "t": round(t_rel, 3)})
                return {"ok": True, "n": len(shots), "dir": str(path), "shots": shots}
            if op == "burst":
                path = Path(req.get("dir", "artifacts/burst"))
                path.mkdir(parents=True, exist_ok=True)
                n = int(req.get("n", 30))
                prefix = req.get("prefix", "f")
                t_start = time.time()
                saved = []
                last_seq = -1
                misses = 0
                while len(saved) < n and time.time() - t_start < req.get("budget", 30.0):
                    frame, seq = c.wait_frame(timeout=float(req.get("wait", 2.5)), after_seq=last_seq)
                    if frame is None:
                        misses += 1
                        if misses >= 4:      # tolerate brief stream hiccups
                            break
                        continue
                    misses = 0
                    last_seq = seq
                    fp = path / f"{prefix}_{len(saved):03d}.jpg"
                    cv2.imwrite(str(fp), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
                    saved.append({"i": len(saved), "t": round(time.time() - t_start, 3),
                                  "path": str(fp)})
                return {"ok": True, "n": len(saved), "frames": saved}
            if op == "tap":
                c.tap(req["x"], req["y"], hold_s=req.get("hold", 0.06))
                return {"ok": True}
            if op == "swipe":
                c.swipe(req["x1"], req["y1"], req["x2"], req["y2"],
                        duration_s=req.get("dur", 0.35), steps=req.get("steps", 12))
                return {"ok": True}
            if op == "hold":
                c.tap(req["x"], req["y"], hold_s=req.get("dur", 1.0))
                return {"ok": True}
            if op == "draghold":
                dur = float(req.get("dur", 1.0))
                steps = max(4, int(dur * 20))
                c.swipe(req["x1"], req["y1"], req["x2"], req["y2"],
                        duration_s=dur, steps=steps)
                return {"ok": True}
            if op == "key":
                c.key_tap(int(req["code"]))
                return {"ok": True}
            if op == "quit":
                return {"ok": True, "quit": True}
            return {"ok": False, "error": f"unknown op {op!r}"}
        except Exception as exc:  # never kill the session on one bad command
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7801)
    ap.add_argument("--max-size", type=int, default=1024)
    ap.add_argument("--max-fps", type=int, default=12)
    ap.add_argument("--bitrate", type=int, default=900_000)
    ap.add_argument("--serial", default=None)
    ap.add_argument("--stop-file", default="artifacts/STOP")
    ap.add_argument("--max-seconds", type=float, default=1800.0)
    args = ap.parse_args()

    stop_file = Path(args.stop_file)
    if stop_file.exists():
        stop_file.unlink()

    print(f"[session] starting capture {args.max_size} {args.max_fps}fps "
          f"{args.bitrate}bps", flush=True)
    client = ScrcpyClient(serial=args.serial, max_size=args.max_size,
                          max_fps=args.max_fps, bitrate=args.bitrate).start()
    print(f"[session] ready video={client.info.width}x{client.info.height}", flush=True)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.port))
    srv.listen(4)
    srv.settimeout(1.0)
    print(f"[session] listening on 127.0.0.1:{args.port}", flush=True)

    s = Session(client, stop_file)
    deadline = time.time() + args.max_seconds
    quit_requested = False
    try:
        while not quit_requested and time.time() < deadline:
            if stop_file.exists():
                print("[session] STOP file detected", flush=True)
                break
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            with conn:
                conn.settimeout(30.0)
                buf = b""
                while b"\n" not in buf:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                if not buf.strip():
                    continue
                try:
                    req = json.loads(buf.split(b"\n")[0])
                except ValueError:
                    conn.sendall(b'{"ok":false,"error":"bad json"}\n')
                    continue
                resp = s.handle(req)
                if resp.get("quit"):
                    quit_requested = True
                conn.sendall((json.dumps(resp) + "\n").encode())
                if resp.get("ok"):
                    print(f"[session] {req.get('op')} -> ok", flush=True)
    finally:
        client.close()
        srv.close()
        print("[session] closed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())