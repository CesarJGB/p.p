#!/usr/bin/env python3
"""Brief physical smoke test for E01 capture identity (read-only video).

This script DOES connect to the tablet: it starts its own scrcpy-server with a
random scid, reads video for a few seconds and closes only its own session.  It
does not tap, swipe or otherwise control the game.

Do NOT run it while someone is playing.  The operator must authorize the
session first:

    PYTHONPATH=src .venv/bin/python scripts/e01_smoke_capture.py \
        --authorized --seconds 12 --size 1024 --fps 12 --bitrate 900000 \
        --out artifacts/e01/smoke

It records a read-only report with: negotiated size, PTS identity counts,
receive/decode/consume intervals, config/keyframe counts, stream state and
geometry generation.  It is deliberately short and does not test touch.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from petit.scrcpy import ScrcpyClient  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--authorized", action="store_true",
                    help="operator explicitly authorized this read-only capture")
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--fps", type=int, default=12)
    ap.add_argument("--bitrate", type=int, default=900_000)
    ap.add_argument("--serial", default=None)
    ap.add_argument("--out", default="artifacts/e01/smoke")
    args = ap.parse_args()
    if not args.authorized:
        print("ERROR: physical smoke test needs explicit --authorized and a "
              "coordinated, non-playing tablet.", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schema": "petit.e01.smoke.v1",
        "kind": "physical-read-only",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "authorized": True,
        "config": {"size": args.size, "fps": args.fps, "bitrate": args.bitrate,
                   "seconds": args.seconds},
    }
    client = ScrcpyClient(serial=args.serial, max_size=args.size,
                          max_fps=args.fps, bitrate=args.bitrate)
    try:
        client.start()
        report["video"] = client.info.as_dict() if client.info else None
        report["session_id"] = client.session_id
        report["scid"] = f"{client.scid:08x}"
        seen = 0
        last_seq = 0
        first_ready = None
        deadline = time.monotonic() + max(1.0, args.seconds)
        while time.monotonic() < deadline:
            pkt = client.wait_frame_packet(timeout=1.0, after_seq=last_seq)
            if pkt is None:
                continue
            last_seq = pkt.seq
            seen += 1
            if first_ready is None:
                first_ready = pkt.as_dict()
            time.sleep(0.002)
        stats = client.stats()
        frames = stats.get("frames") or {}
        identity = frames.get("pts_identity") or {}
        total = identity.get("total") or 0
        verified = identity.get("verified") or 0
        checks = {
            "frames_observed": seen >= 3,
            "capture_ready": bool(stats.get("capture_ready")),
            "stream_live_at_end": stats.get("stream_state") == "live",
            "pts_all_verified": total >= 3 and verified == total,
            "config_packet_seen": (stats.get("config_packets") or 0) >= 1,
            "keyframe_seen": (stats.get("keyframes") or 0) >= 1,
            "geometry_matches_stream": bool(
                client.info is not None
                and (stats.get("geometry") or {}).get("width") == client.info.width
                and (stats.get("geometry") or {}).get("height") == client.info.height),
        }
        report.update({
            "frames_seen": seen,
            "first_frame": first_ready,
            "stats": stats,
            "checks": checks,
            "passed": all(checks.values()),
        })
        print(json.dumps({"passed": report["passed"], "checks": checks,
                          "video": report["video"], "frames": seen,
                          "out": str(out / "smoke_report.json")}, indent=2))
    finally:
        client.close()
    (out / "smoke_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
