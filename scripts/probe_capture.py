#!/usr/bin/env python3
"""Probe the headless scrcpy capture path: fps, bitrate, end-to-end latency.

Usage:
  PYTHONPATH=src .venv/bin/python scripts/probe_capture.py --seconds 10 \
      --out artifacts/capture/probe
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
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--out", default="artifacts/capture/probe")
    ap.add_argument("--max-size", type=int, default=1280)
    ap.add_argument("--max-fps", type=int, default=12)
    ap.add_argument("--bitrate", type=int, default=1_500_000)
    ap.add_argument("--serial", default=None)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    t_start = time.time()
    client = ScrcpyClient(serial=args.serial, max_size=args.max_size,
                          max_fps=args.max_fps, bitrate=args.bitrate).start()
    t_ready = time.time()
    print(f"[probe] video={client.info.width}x{client.info.height} "
          f"codec={client.info.codec} startup={t_ready - t_start:.2f}s")

    seqs: list[tuple[float, int]] = []
    latencies: list[float] = []
    saved = 0
    last_seq = 0
    deadline = t_ready + args.seconds
    while time.time() < deadline:
        frame, seq = client.wait_frame(timeout=1.0, after_seq=last_seq)
        if frame is None:
            continue
        last_seq = seq
        now = time.time()
        seqs.append((now, seq))
        lat = client.e2e_latency_s()
        if lat is not None:
            latencies.append(lat)
        if saved < 3 and (not seqs or len(seqs) % 20 == 1):
            cv2.imwrite(str(out / f"frame_{saved:02d}.png"), frame)
            saved += 1

    stats = client.stats()
    client.close()

    elapsed = seqs[-1][0] - seqs[0][0] if len(seqs) > 1 else 1.0
    fps = (len(seqs) - 1) / elapsed if elapsed > 0 else 0.0
    inter = np.diff([t for t, _ in seqs]) if len(seqs) > 2 else np.array([0.0])
    result = {
        "video": stats["video"],
        "startup_s": round(t_ready - t_start, 2),
        "frames": len(seqs),
        "fps": round(fps, 2),
        "kbps": stats["kbps"],
        "decode_fps": stats["decode_fps"],
        "e2e_latency_ms_median": round(float(np.median(latencies)) * 1000, 1) if latencies else None,
        "e2e_latency_ms_p90": round(float(np.percentile(latencies, 90)) * 1000, 1) if latencies else None,
        "e2e_latency_ms_min": round(float(np.min(latencies)) * 1000, 1) if latencies else None,
        "frame_interval_ms_median": round(float(np.median(inter)) * 1000, 1),
        "frame_interval_ms_max": round(float(np.max(inter)) * 1000, 1),
        "keyframes": stats["keyframes"],
        "config_packets": stats["config_packets"],
    }
    (out / "probe.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())