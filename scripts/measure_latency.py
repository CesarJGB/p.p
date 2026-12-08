#!/usr/bin/env python3
"""Measure tap->visual-response latency and dump before/after frames.

Sends a tap, then polls the live stream until the frame differs from the
baseline by more than `--thresh` on the given ROI, recording the wall-clock
delay. This includes touch transport, game reaction, encode, network and decode,
i.e. the real closed-loop latency we can work with.

  .venv/bin/python scripts/measure_latency.py --x 65 --y 45 --roi 0 0 1024 640
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from petit.scrcpy import ScrcpyClient  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--x", type=float, required=True)
    ap.add_argument("--y", type=float, required=True)
    ap.add_argument("--port", type=int, default=0,
                    help="use live_session instead of opening a new capture")
    ap.add_argument("--thresh", type=float, default=6.0)
    ap.add_argument("--roi", type=int, nargs=4, default=None)
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--hold", type=float, default=0.06)
    ap.add_argument("--wait", type=float, default=2.5, help="pause between trials")
    ap.add_argument("--out", default="artifacts/latency")
    args = ap.parse_args()

    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    client = None
    if args.port == 0:
        client = ScrcpyClient(max_size=1024, max_fps=12, bitrate=900_000).start()

    def frame():
        f, _ = client.wait_frame(timeout=3.0) if client else (None, 0)
        return f

    results = []
    for trial in range(args.trials):
        base, _ = client.wait_frame(timeout=3.0)
        if base is None:
            print("no frame"); continue
        base_c = base.astype(np.int16)
        cv2.imwrite(str(out / f"before_{trial}.png"), base)
        t0 = time.perf_counter()
        client.tap(args.x, args.y, hold_s=args.hold)
        t_sent = time.perf_counter()
        seen = None
        last = None
        while time.perf_counter() - t_sent < 4.0:
            f, _ = client.wait_frame(timeout=1.0)
            if f is None:
                continue
            diff = np.abs(f.astype(np.int16) - base_c)
            if args.roi:
                x, y, w, h = args.roi
                diff = diff[y:y + h, x:x + w]
            score = float(diff.mean())
            if score > args.thresh:
                seen = time.perf_counter() - t0
                last = f
                break
        results.append({"trial": trial, "latency_s": None if seen is None else round(seen, 3)})
        if last is not None:
            cv2.imwrite(str(out / f"after_{trial}.png"), last)
        print(json.dumps(results[-1]), flush=True)
        time.sleep(args.wait)

    if client:
        client.close()
    ok = [r["latency_s"] for r in results if r["latency_s"] is not None]
    if ok:
        print(f"median={np.median(ok)*1000:.0f}ms min={min(ok)*1000:.0f}ms max={max(ok)*1000:.0f}ms")
    (out / "latency.json").write_text(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())