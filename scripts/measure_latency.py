#!/usr/bin/env python3
"""Measure tap -> visual-response latency and dump before/after frames.

E01 separates the measurement into monotonic segments:

  send          - local tap injection return (VPS CLOCK_MONOTONIC).
  send->recv    - first frame whose complete packet arrived after send.
  send->decode  - same frame returned by libavcodec.
  send->consume - this process read that frame.
  PTS           - original MediaCodec timestamp and identity if verified.

It does **not** claim an absolute device age: Android and VPS clocks are not
synchronized.  A changed frame whose packet arrived before the tap is marked
`received_before_send` and is not used as a reaction-time sample.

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
from petit.video import CaptureUnavailable, FramePacket  # noqa: E402


def _segments(t0: float, pkt: FramePacket) -> dict:
    return {
        "send_to_recv_ms": (None if pkt.recv_mono is None
                            else round((pkt.recv_mono - t0) * 1000.0, 2)),
        "send_to_decode_ms": round((pkt.decode_mono - t0) * 1000.0, 2),
        "send_to_consume_ms": (None if pkt.consume_mono is None
                               else round((pkt.consume_mono - t0) * 1000.0, 2)),
        "recv_to_decode_ms": (None if pkt.recv_mono is None
                              else round((pkt.decode_mono - pkt.recv_mono) * 1000.0, 2)),
        "decode_to_consume_ms": (None if pkt.consume_mono is None
                                 else round((pkt.consume_mono - pkt.decode_mono) * 1000.0, 2)),
        "pts_us": pkt.pts_us,
        "pts_identity": pkt.pts_identity,
        "seq": pkt.seq,
        "geometry_id": pkt.geometry_id,
        "time_valid": pkt.time_valid,
        "received_before_send": (pkt.recv_mono is not None and pkt.recv_mono < t0),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--x", type=float, required=True)
    ap.add_argument("--y", type=float, required=True)
    ap.add_argument("--port", type=int, default=0,
                    help="reserved; the live_session port bridge is not implemented")
    ap.add_argument("--thresh", type=float, default=6.0)
    ap.add_argument("--roi", type=int, nargs=4, default=None)
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--hold", type=float, default=0.06)
    ap.add_argument("--wait", type=float, default=2.5, help="pause between trials")
    ap.add_argument("--out", default="artifacts/latency")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    client = None
    if args.port == 0:
        client = ScrcpyClient(max_size=1024, max_fps=12, bitrate=900_000).start()
    else:
        print("ERROR: --port bridge is not implemented in E01; use --port 0",
              file=sys.stderr)
        return 2

    results = []
    try:
        for trial in range(args.trials):
            base_pkt = client.wait_frame_packet(timeout=3.0)
            if base_pkt is None:
                print(json.dumps({"trial": trial, "error": "no frame"}))
                continue
            base = base_pkt.img
            base_c = base.astype(np.int16)
            cv2.imwrite(str(out / f"before_{trial}.png"), base)
            last_seq = base_pkt.seq

            t0 = time.monotonic()
            try:
                client.tap(args.x, args.y, hold_s=args.hold)
            except CaptureUnavailable as exc:
                results.append({"trial": trial, "error": f"capture_unavailable: {exc}"})
                print(json.dumps(results[-1]), flush=True)
                continue
            t_sent = time.monotonic()

            found: FramePacket | None = None
            observed: list[dict] = []
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                pkt = client.wait_frame_packet(timeout=0.5, after_seq=last_seq)
                if pkt is None:
                    continue
                last_seq = pkt.seq
                diff = np.abs(pkt.img.astype(np.int16) - base_c)
                if args.roi:
                    x, y, w, h = args.roi
                    diff = diff[y:y + h, x:x + w]
                score = float(diff.mean())
                seg = _segments(t0, pkt)
                seg["diff_score"] = round(score, 3)
                observed.append(seg)
                if score > args.thresh:
                    found = pkt
                    break

            if found is None:
                results.append({"trial": trial, "latency_s": None,
                                "observations": observed[-4:]})
            else:
                seg = _segments(t0, found)
                seg.update({
                    "trial": trial,
                    "latency_s": (None if found.consume_mono is None
                                  else round(found.consume_mono - t0, 4)),
                    "tap_return_s": round(t_sent - t0, 6),
                })
                if seg["received_before_send"]:
                    seg["valid_reaction_sample"] = False
                    seg["note"] = ("changed frame packet arrived before the tap; "
                                   "not attributable to this stimulus")
                else:
                    seg["valid_reaction_sample"] = True
                results.append(seg)
                cv2.imwrite(str(out / f"after_{trial}.png"), found.img)
            print(json.dumps(results[-1]), flush=True)
            time.sleep(args.wait)
    finally:
        if client:
            client.close()

    ok = [r["latency_s"] for r in results
          if r.get("latency_s") is not None and r.get("valid_reaction_sample")]
    if ok:
        print(f"median={np.median(ok)*1000:.0f}ms min={min(ok)*1000:.0f}ms "
              f"max={max(ok)*1000:.0f}ms n={len(ok)}")
    (out / "latency.json").write_text(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())