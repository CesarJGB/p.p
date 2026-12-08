#!/usr/bin/env python3
"""Probe the headless scrcpy capture path: fps, bitrate and E01 intervals.

Usage:
  PYTHONPATH=src .venv/bin/python scripts/probe_capture.py --seconds 10 \
      --out artifacts/capture/probe

E01 replaces the old "end-to-end latency" figure (which subtracted a device
uptime reading from a raw PTS) with monotonic receive/decode/consume segments.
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


def _summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p90": None, "max": None}
    arr = np.asarray(values, dtype=np.float64)
    return {"n": int(arr.size), "p50": round(float(np.percentile(arr, 50)), 1),
            "p90": round(float(np.percentile(arr, 90)), 1),
            "max": round(float(arr.max()), 1)}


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

    t_start = time.monotonic()
    client = ScrcpyClient(serial=args.serial, max_size=args.max_size,
                          max_fps=args.max_fps, bitrate=args.bitrate).start()
    t_ready = time.monotonic()
    print(f"[probe] video={client.info.width}x{client.info.height} "
          f"codec={client.info.codec} startup={t_ready - t_start:.2f}s")

    consume: list[float] = []
    recv: list[float] = []
    decode: list[float] = []
    pts: list[float] = []
    r2d: list[float] = []
    d2c: list[float] = []
    identities = {"verified": 0, "missing": 0, "ambiguous": 0, "unmapped": 0}
    saved = 0
    last_seq = 0
    deadline = time.monotonic() + args.seconds
    while time.monotonic() < deadline:
        pkt = client.wait_frame_packet(timeout=1.0, after_seq=last_seq)
        if pkt is None:
            continue
        last_seq = pkt.seq
        if pkt.consume_mono is not None:
            consume.append(pkt.consume_mono)
            d2c.append(max(0.0, pkt.consume_mono - pkt.decode_mono) * 1000.0)
        if pkt.recv_mono is not None:
            recv.append(pkt.recv_mono)
            r2d.append(max(0.0, pkt.decode_mono - pkt.recv_mono) * 1000.0)
        decode.append(pkt.decode_mono)
        if pkt.pts_us is not None:
            pts.append(float(pkt.pts_us))
        identities[pkt.pts_identity] = identities.get(pkt.pts_identity, 0) + 1
        if saved < 3 and len(consume) % 20 == 1:
            cv2.imwrite(str(out / f"frame_{saved:02d}.png"), pkt.img)
            saved += 1

    stats = client.stats()
    client.close()

    def gaps(values: list[float]) -> list[float]:
        return [max(0.0, b - a) * 1000.0 for a, b in zip(values, values[1:])]

    result = {
        "video": stats["video"],
        "startup_s": round(t_ready - t_start, 2),
        "frames": len(consume),
        "fps": round(len(consume) / max(1e-6, consume[-1] - consume[0]), 2)
        if len(consume) > 1 else None,
        "kbps": stats["kbps"],
        "decode_fps": stats["decode_fps"],
        "recv_interval_ms": _summary(gaps(recv)),
        "decode_interval_ms": _summary(gaps(decode)),
        "consume_interval_ms": _summary(gaps(consume)),
        "pts_interval_ms": _summary(gaps(pts)),
        "recv_to_decode_ms": _summary(r2d),
        "decode_to_consume_ms": _summary(d2c),
        "stream_gap_count_gt_500ms": sum(1 for gap in gaps(recv) if gap > 500.0),
        "pts_identity": identities,
        "e2e_latency_ms": None,
        "e2e_latency_status": "clock_domain_unverified",
        "keyframes": stats["keyframes"],
        "config_packets": stats["config_packets"],
    }
    (out / "probe.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
