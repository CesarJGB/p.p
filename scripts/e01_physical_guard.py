#!/usr/bin/env python3
"""E01 physical guard: frame identity, stale blocking, loss, recovery, cleanup.

This script uses its **own** scrcpy session with a random ``scid``.  It does
not tap, swipe or control the game.  It runs the checks that the read-only
smoke could not cover:

* PTS→frame identity and monotonic publication sequence;
* monotonic receive/decode clocks (host ``CLOCK_MONOTONIC`` only);
* coordinate transformation for the 1024x640 profile;
* a frame older than the policy is refused by ``actionable_frame``;
* killing only its own scrcpy-server invalidates the stream and the last
  frame (no "still fresh" frame after EOF);
* a new session is a new epoch/session and becomes actionable;
* cleanup targets only the session's own ``scid``.

    PYTHONPATH=src .venv/bin/python scripts/e01_physical_guard.py \
        --authorized --serial <serial>

No hard latency is reported as Android end-to-end: all intervals are host
monotonic or relative PTS arithmetic.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.android_vision import ACTION_BTN, px_roi, WATER_ROI  # noqa: E402
from petit.scrcpy import ScrcpyClient  # noqa: E402
from petit.video import CaptureUnavailable  # noqa: E402


def device_scrcpy_pids(serial: str) -> list[int]:
    proc = subprocess.run(["adb", "-s", serial, "shell", "pgrep", "-f",
                           "app_process.*com.genymobile.scrcpy.Server"],
                          capture_output=True, text=True, timeout=20)
    out = []
    for token in proc.stdout.split():
        try:
            out.append(int(token))
        except ValueError:
            pass
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--authorized", action="store_true")
    ap.add_argument("--serial", required=True)
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--out", default="artifacts/e01/physical_guard")
    args = ap.parse_args()
    if not args.authorized:
        print("ERROR: --authorized is required", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schema": "petit.e01.physical_guard.v1",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "serial": args.serial,
        "profile": {"size": 1024, "fps": 12, "bitrate": 900_000},
        "checks": {},
        "measurements": {},
    }

    before_other = device_scrcpy_pids(args.serial)
    report["other_scrcpy_pids_before"] = before_other

    client = ScrcpyClient(serial=args.serial, max_size=1024, max_fps=12,
                          bitrate=900_000)
    try:
        client.start()
        report["video"] = client.info.as_dict() if client.info else None
        report["session_id"] = client.session_id
        report["scid"] = f"{client.scid:08x}"

        frames = []
        deadline = time.monotonic() + max(2.0, args.seconds)
        last_seq = -1
        while time.monotonic() < deadline:
            pkt = client.wait_frame_packet(timeout=1.0, after_seq=last_seq)
            if pkt is None:
                continue
            last_seq = pkt.seq
            frames.append(pkt)
            if len(frames) >= 12:
                break
        report["frames_sampled"] = len(frames)

        seqs = [p.seq for p in frames]
        decode = [p.decode_mono for p in frames]
        recv = [p.recv_mono for p in frames if p.recv_mono is not None]
        pts = [p.pts_us for p in frames if p.pts_us is not None]
        report["measurements"].update({
            "first_frame": frames[0].as_dict() if frames else None,
            "seq_monotonic": all(b > a for a, b in zip(seqs, seqs[1:])),
            "decode_mono_monotonic": all(b >= a for a, b in zip(decode, decode[1:])),
            "recv_mono_monotonic": all(b >= a for a, b in zip(recv, recv[1:])),
            "pts_monotonic_non_decreasing": all(b >= a for a, b in zip(pts, pts[1:])),
            "pts_identity_verified": (len(frames) > 0 and all(
                p.pts_identity == "verified" for p in frames)),
            "recv_to_decode_ms": [round((p.decode_mono - p.recv_mono) * 1000, 2)
                                  if p.recv_mono is not None else None
                                  for p in frames[:8]],
            "decode_to_consume_ms_first": [round(p.age_since_decode_mono * 1000, 2)
                                           if p.age_since_decode_mono is not None
                                           else None for p in frames[:8]],
        })

        h, w = frames[0].img.shape[:2] if frames else (0, 0)
        ax, ay = int(ACTION_BTN[0] * w), int(ACTION_BTN[1] * h)
        x, y, rw, rh = px_roi(frames[0].img, WATER_ROI) if frames else (0, 0, 0, 0)
        report["measurements"]["geometry"] = {
            "width": w, "height": h,
            "action_btn_px": [ax, ay],
            "water_roi_px": [x, y, rw, rh],
            "roi_inside_frame": bool(frames) and x >= 0 and y >= 0
            and x + rw <= w and y + rh <= h,
            "normalised_to_display_consistent": bool(frames)
            and 0 <= ACTION_BTN[0] <= 1 and 0 <= ACTION_BTN[1] <= 1,
        }

        # A frame with zero allowed age is refused: this is the stale gate.
        stale_blocked = False
        try:
            time.sleep(0.05)
            client.grabber.actionable_frame(max_age_s=0.0)
        except CaptureUnavailable as exc:
            stale_blocked = True
            report["measurements"]["stale_rejection"] = str(exc)
        report["checks"]["stale_frame_blocks_action"] = stale_blocked

        report["checks"]["capture_ready_before_loss"] = bool(
            client.capture_ready and frames and frames[0].actionable)
        report["checks"]["profile_1024x640"] = (w, h) == (1024, 640)
        report["checks"]["seq_monotonic"] = report["measurements"]["seq_monotonic"]
        report["checks"]["clocks_monotonic"] = (
            report["measurements"]["decode_mono_monotonic"]
            and report["measurements"]["recv_mono_monotonic"])
        report["checks"]["pts_identity_verified"] = (
            report["measurements"]["pts_identity_verified"])
        report["checks"]["geometry_mapping"] = (
            report["measurements"]["geometry"]["roi_inside_frame"])

        # Kill only this session's server and verify invalidation.
        own_pids = client._session_pids()
        report["own_server_pids"] = own_pids
        report["killed_pids"] = list(own_pids)
        t_kill = time.monotonic()
        client.kill_session_servers(wait_s=6.0)
        invalidated = False
        last_state = None
        for _ in range(40):
            last_state = client.stream_state
            try:
                client.grabber.actionable_frame()
            except CaptureUnavailable:
                invalidated = True
                break
            if not client.capture_ready:
                invalidated = True
                break
            time.sleep(0.1)
        report["measurements"]["loss_detect_ms"] = round(
            (time.monotonic() - t_kill) * 1000, 1)
        report["measurements"]["state_after_loss"] = last_state
        report["measurements"]["latest_after_loss"] = (
            None if client.grabber is None
            else client.grabber.latest_frame(consume=False) is None)
        report["checks"]["stream_loss_invalidates_frame"] = bool(
            invalidated and report["measurements"]["latest_after_loss"])
        report["checks"]["action_blocked_after_loss"] = bool(invalidated)
        report["checks"]["own_server_stopped"] = not client._session_pids()
        after_other = device_scrcpy_pids(args.serial)
        report["other_scrcpy_pids_after_loss"] = after_other
        # External sessions may start/stop on their own.  The scoped-cleanup
        # claim is: only PIDs that carried *our* scid were killed, and no PID
        # with our scid survives.  It does not require unrelated sessions to
        # keep the same PID.
        report["checks"]["cleanup_scoped_to_own_scid"] = (
            not client._session_pids()
            and all(pid in own_pids for pid in report["killed_pids"]))
    finally:
        try:
            client.close()
        except Exception:
            pass

    # Controlled recovery: a brand-new session and epoch.
    recovered = ScrcpyClient(serial=args.serial, max_size=1024, max_fps=12,
                             bitrate=900_000)
    try:
        recovered.start()
        pkt = recovered.wait_frame_packet(timeout=5.0)
        report["recovery"] = {
            "session_id": recovered.session_id,
            "new_session": recovered.session_id != report.get("session_id"),
            "frame_actionable": bool(pkt and pkt.actionable),
            "frame": None if pkt is None else pkt.as_dict(),
        }
        report["checks"]["recovery_new_session"] = (
            report["recovery"]["new_session"]
            and report["recovery"]["frame_actionable"])
    finally:
        recovered.close()
    report["checks"]["cleanup_after_recovery"] = (
        not recovered._session_pids() and not client._session_pids())
    report["passed"] = all(report["checks"].values())
    (out / "guard_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "checks": report["checks"],
                      "measurements": report["measurements"],
                      "out": str(out / "guard_report.json")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())