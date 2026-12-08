#!/usr/bin/env python3
"""Benchmark scrcpy capture configurations (size / fps / bitrate).

Metrics that matter for closed-loop control:
  fps        - decoded frames per second (distinct frames)
  lag_drift  - (wall elapsed) - (stream pts elapsed). >0 and growing means the
               stream falls behind real time (dangerous for automation).
  interval   - median / p90 wall gap between decoded frames
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from petit.scrcpy import ScrcpyClient  # noqa: E402

CONFIGS = [
    (1280, 12, 1_500_000),
    (1280, 15, 2_500_000),
    (1024, 15, 1_500_000),
    (1024, 12, 900_000),
    (800, 15, 900_000),
    (640, 15, 700_000),
]


def run_one(client: ScrcpyClient, seconds: float) -> dict:
    samples: list[tuple[float, int, int]] = []  # (wall, seq, pts_us)
    last_seq = 0
    deadline = time.time() + seconds
    while time.time() < deadline:
        frame, seq = client.wait_frame(timeout=1.0, after_seq=last_seq)
        if frame is None:
            continue
        last_seq = seq
        snap = client.grabber.snapshot()
        samples.append((time.time(), seq, snap["pts_us"]))
    if len(samples) < 3:
        return {"frames": len(samples), "error": "too few frames"}
    walls = np.array([s[0] for s in samples])
    ptss = np.array([s[2] for s in samples], dtype=float)
    wall_span = walls[-1] - walls[0]
    pts_span = (ptss[-1] - ptss[0]) / 1e6
    intervals = np.diff(walls) * 1000
    # Linear fit of pts vs wall: slope 1.0 == no drift.
    if wall_span > 0:
        slope = float(np.polyfit(walls - walls[0], (ptss - ptss[0]) / 1e6, 1)[0])
    else:
        slope = 0.0
    stats = client.stats()
    return {
        "frames": len(samples),
        "fps": round((len(samples) - 1) / wall_span, 2),
        "wall_span_s": round(wall_span, 2),
        "pts_span_s": round(pts_span, 2),
        "lag_drift_s": round(wall_span - pts_span, 3),
        "pts_slope": round(slope, 3),
        "interval_median_ms": round(float(np.median(intervals)), 1),
        "interval_p90_ms": round(float(np.percentile(intervals, 90)), 1),
        "interval_max_ms": round(float(np.max(intervals)), 1),
        "kbps": stats["kbps"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--out", default="artifacts/capture/bench")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--configs", default="", help="semicolon list size,fps,bitrate")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    configs = CONFIGS
    if args.configs:
        configs = [tuple(int(x) for x in c.split(",")) for c in args.configs.split(";")]

    results = []
    for size, fps, br in configs:
        client = ScrcpyClient(serial=args.serial, max_size=size, max_fps=fps, bitrate=br)
        t0 = time.time()
        try:
            client.start()
            startup = time.time() - t0
            res = run_one(client, args.seconds)
            res.update({"max_size": size, "max_fps": fps, "bitrate": br,
                        "startup_s": round(startup, 2),
                        "video": client.stats()["video"]})
            frame = client.frame()
            if frame is not None:
                import cv2
                cv2.imwrite(str(out / f"cfg_{size}_{fps}_{br}.png"), frame)
        except Exception as exc:  # keep benchmarking the rest
            res = {"max_size": size, "max_fps": fps, "bitrate": br,
                   "error": f"{type(exc).__name__}: {exc}"}
        finally:
            client.close()
        results.append(res)
        print(json.dumps(res), flush=True)
        time.sleep(1.0)

    (out / "bench.json").write_text(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())