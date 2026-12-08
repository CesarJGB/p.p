#!/usr/bin/env python3
"""Benchmark scrcpy capture configurations (size / fps / bitrate).

E01 metrics are separated by clock domain:

  recv    - complete H.264 packet receipt intervals (monotonic VPS).
  decode  - intervals between frames returned by libavcodec (monotonic VPS).
  consume - intervals between frames actually read by this benchmark.
  PTS     - original MediaCodec timestamps (relative stream arithmetic only).
  drift   - consume span minus PTS span; descriptive, never an absolute age.

The old `wall`/`pts` linear fit mixed a wall clock with the Android PTS.  This
version uses `time.monotonic()` end to end and reports unknown PTS explicitly.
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
from petit.video import FramePacket  # noqa: E402

CONFIGS = [
    (1280, 12, 1_500_000),
    (1280, 15, 2_500_000),
    (1024, 15, 1_500_000),
    (1024, 12, 900_000),
    (800, 15, 900_000),
    (640, 15, 700_000),
]


def _intervals_ms(values: list[float]) -> dict:
    if len(values) < 2:
        return {"n": 0, "p50": None, "p90": None, "max": None}
    arr = np.diff(np.asarray(values, dtype=np.float64)) * 1000.0
    arr = arr[arr >= 0]
    if arr.size == 0:
        return {"n": 0, "p50": None, "p90": None, "max": None}
    return {
        "n": int(arr.size),
        "p50": round(float(np.percentile(arr, 50)), 1),
        "p90": round(float(np.percentile(arr, 90)), 1),
        "max": round(float(arr.max()), 1),
    }


def run_one(client: ScrcpyClient, seconds: float) -> dict:
    samples: list[FramePacket] = []
    last_seq = 0
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        pkt = client.wait_frame_packet(timeout=1.0, after_seq=last_seq)
        if pkt is None:
            continue
        last_seq = pkt.seq
        samples.append(pkt)
    if len(samples) < 3:
        return {"frames": len(samples), "error": "too few frames"}

    consume = [p.consume_mono for p in samples if p.consume_mono is not None]
    recv = [p.recv_mono for p in samples if p.recv_mono is not None]
    decode = [p.decode_mono for p in samples]
    pts = [float(p.pts_us) for p in samples if p.pts_us is not None]

    consume_span = consume[-1] - consume[0] if len(consume) >= 2 else 0.0
    pts_span = (pts[-1] - pts[0]) / 1e6 if len(pts) >= 2 else 0.0
    slope = 0.0
    if len(consume) >= 2 and len(pts) == len(consume) and consume_span > 0:
        slope = float(np.polyfit(
            np.asarray(consume) - consume[0],
            (np.asarray(pts) - pts[0]) / 1e6, 1)[0])

    identities = {"verified": 0, "missing": 0, "ambiguous": 0, "unmapped": 0}
    for p in samples:
        identities[p.pts_identity] = identities.get(p.pts_identity, 0) + 1

    recv_intervals = _intervals_ms(recv)
    stats = client.stats()
    return {
        "frames": len(samples),
        "fps": round((len(samples) - 1) / consume_span, 2) if consume_span > 0 else None,
        "consume_span_s": round(consume_span, 3),
        "pts_span_s": round(pts_span, 3),
        "drift_consume_minus_pts_s": round(consume_span - pts_span, 3),
        "pts_slope_vs_consume": round(slope, 3),
        "recv_interval_ms": recv_intervals,
        "decode_interval_ms": _intervals_ms(decode),
        "consume_interval_ms": _intervals_ms(consume),
        "pts_interval_ms": _intervals_ms(pts),
        "stream_gap_count_gt_500ms": sum(
            1 for gap in (np.diff(recv) * 1000.0) if gap > 500.0) if len(recv) >= 2 else 0,
        "pts_identity": identities,
        "temporal_uncertainty": stats.get("frames", {}).get("temporal_uncertainty"),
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
        t0 = time.monotonic()
        try:
            client.start()
            startup = time.monotonic() - t0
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