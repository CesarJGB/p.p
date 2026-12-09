#!/usr/bin/env python3
"""E02 physical A/B: recorded diagnostics vs ``--no-record``.

Two equivalent short sessions on the tablet, same capture profile, same benign
tap at the same instant:

* A: diagnostics recording enabled (ring + routine frames + writer thread).
* B: ``--no-record`` (frames disabled; no image work at all).

The report separates:

* producer-side call time (``rec.log``/``push_ring``) — what could delay the
  touch path;
* writer-side frame encode/write and enqueue→written age;
* event-write time;
* close/drain time and whether the contact was released before it.

It also records that the transport only proves **sent**, not receiver
confirmation.  Effective Android DOWN→UP belongs to E04/V03.

    PYTHONPATH=src .venv/bin/python scripts/e02_physical_ab.py \
        --authorized --serial <serial>
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.recording import PRIORITY_OPTIONAL, RunRecorder  # noqa: E402
from petit.scrcpy import ScrcpyClient  # noqa: E402

SIZE, FPS, BITRATE = 1024, 12, 900_000
TAP_XY = (512, 600)          # sand near the avatar; no menu / destructive UI
DURATION_S = 12.0
TAP_AT_S = 5.0


def run_one(serial: str, out: Path, *, frames: bool) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    client = ScrcpyClient(serial=serial, max_size=SIZE, max_fps=FPS,
                          bitrate=BITRATE).start()
    rec = RunRecorder(out, frames=frames, clock=time.monotonic,
                      perf_clock=time.monotonic)
    producer_ms: list[float] = []
    tap_call_ms: float | None = None
    frame_gaps: list[float] = []
    t_up = None
    t_close = None
    last_seq = -1
    last_frame_at = None
    saved = 0
    try:
        rec.log("run_start", data={"mode": "e02-physical-ab", "frames": frames,
                                   "profile": {"size": SIZE, "fps": FPS,
                                               "bitrate": BITRATE}})
        pkt = client.wait_frame_packet(timeout=5.0)
        if pkt is None:
            raise RuntimeError("no first frame")
        rec.log("preflight", data={"tool_panel_score": None,
                                   "size": [pkt.width, pkt.height]},
                frame=pkt.img, save=True, tag="preflight",
                priority=PRIORITY_OPTIONAL)
        t0 = time.monotonic()
        tapped = False
        next_log = t0 + 1.0
        while time.monotonic() - t0 < DURATION_S:
            pkt = client.wait_frame_packet(timeout=0.5, after_seq=last_seq)
            now = time.monotonic()
            if pkt is not None and pkt.seq != last_seq:
                last_seq = pkt.seq
                if last_frame_at is not None:
                    frame_gaps.append((now - last_frame_at) * 1000.0)
                last_frame_at = now
                a = time.monotonic()
                rec.push_ring(pkt.img, pkt.seq, now=now)
                producer_ms.append((time.monotonic() - a) * 1000.0)
                a = time.monotonic()
                rec.log("frame", state="observe",
                        data={"tag": f"sample_{saved:03d}"},
                        seq=pkt.seq, frame=pkt.img, save=True,
                        tag=f"sample_{saved:03d}", priority=PRIORITY_OPTIONAL)
                producer_ms.append((time.monotonic() - a) * 1000.0)
                saved += 1
            if not tapped and time.monotonic() - t0 >= TAP_AT_S:
                scheduled = time.monotonic()
                a = time.monotonic()
                client.tap(*TAP_XY, hold_s=0.08)
                t_up = time.monotonic()
                tap_call_ms = (time.monotonic() - a) * 1000.0
                rec.log("touch", state="observe",
                        data={"action": "down", "reason": "e02_probe",
                              "x": TAP_XY[0], "y": TAP_XY[1],
                              "scheduled_up_mono": round(scheduled, 6),
                              "sent_up_mono": round(t_up, 6),
                              "release_confirmation": "sent",
                              "release_confirmed": False,
                              "seq": last_seq})
                tapped = True
            if time.monotonic() >= next_log:
                next_log += 1.0
                a = time.monotonic()
                rec.log("waiting", state="observe",
                        data={"elapsed_s": round(time.monotonic() - t0, 1)},
                        frame=pkt.img if pkt is not None else None, save=True,
                        tag="waiting", priority=PRIORITY_OPTIONAL)
                producer_ms.append((time.monotonic() - a) * 1000.0)
        rec.log("run_end", data={"frames": saved})
        summary = {"frames": saved, "frames_enabled": frames,
                   "tap": list(TAP_XY), "duration_s": DURATION_S}
        rec.write_summary(summary)
        t_close = time.monotonic()
        stats = rec.close(final_summary=summary, timeout_s=10.0)
        t_done = time.monotonic()
    finally:
        client.close()

    events = []
    path = out / "events.jsonl"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    written = [e for e in events if e.get("event") == "frame_written"]
    e2w = [e["data"].get("enqueue_to_written_ms") for e in written
           if isinstance(e.get("data"), dict)
           and isinstance(e["data"].get("enqueue_to_written_ms"), (int, float))]
    img_ms = [e["data"].get("image_write_ms") for e in written
              if isinstance(e.get("data"), dict)
              and isinstance(e["data"].get("image_write_ms"), (int, float))]
    ev_write = [e["data"].get("event_write_ms") for e in events
                if isinstance(e.get("data"), dict)
                and isinstance(e["data"].get("event_write_ms"), (int, float))]

    def pct(values, p):
        if not values:
            return None
        values = sorted(values)
        idx = min(len(values) - 1, int(round((len(values) - 1) * p / 100.0)))
        return round(values[idx], 3)

    diag = (stats or {}).get("diagnostics") or {}
    return {
        "frames_enabled": frames,
        "frames_saved": len(written),
        "frames_dir_exists": (out / "frames").is_dir(),
        "events": len(events),
        "tap_call_ms": round(tap_call_ms, 3) if tap_call_ms is not None else None,
        "producer_call_ms": {
            "n": len(producer_ms),
            "p50": pct(producer_ms, 50),
            "p90": pct(producer_ms, 90),
            "max": round(max(producer_ms), 3) if producer_ms else None,
        },
        "frame_gap_ms": {
            "n": len(frame_gaps),
            "p50": pct(frame_gaps, 50),
            "p90": pct(frame_gaps, 90),
            "max": round(max(frame_gaps), 3) if frame_gaps else None,
        },
        "enqueue_to_written_ms": {
            "n": len(e2w), "p50": pct(e2w, 50), "p90": pct(e2w, 90),
            "max": round(max(e2w), 3) if e2w else None,
        },
        "image_write_ms": {
            "n": len(img_ms), "p50": pct(img_ms, 50),
            "p90": pct(img_ms, 90),
            "max": round(max(img_ms), 3) if img_ms else None,
        },
        "event_write_ms": {
            "n": len(ev_write), "p50": pct(ev_write, 50),
            "p90": pct(ev_write, 90),
        },
        "close_ms": round((t_done - t_close) * 1000, 3) if t_close else None,
        "release_before_flush": bool(t_up is not None and t_close is not None
                                     and t_up < t_close),
        "release_confirmation": "sent",
        "diagnostics": diag,
        "stats": stats,
    }


def _pair(serial: str, out: Path, *, recorded_first: bool) -> dict:
    if recorded_first:
        a = run_one(serial, out / "recorded", frames=True)
        b = run_one(serial, out / "no_record", frames=False)
        order = "AB"
    else:
        b = run_one(serial, out / "no_record", frames=False)
        a = run_one(serial, out / "recorded", frames=True)
        order = "BA"
    return {
        "order": order,
        "A_recorded": a,
        "B_no_record": b,
        "delta": {
            "producer_p90_ms": round((a["producer_call_ms"]["p90"] or 0)
                                     - (b["producer_call_ms"]["p90"] or 0), 3),
            "frame_gap_p90_ms": round((a["frame_gap_ms"]["p90"] or 0)
                                      - (b["frame_gap_ms"]["p90"] or 0), 3),
            "close_ms": round((a["close_ms"] or 0) - (b["close_ms"] or 0), 3),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--authorized", action="store_true")
    ap.add_argument("--serial", required=True)
    ap.add_argument("--out", default="artifacts/e02/physical_ab")
    args = ap.parse_args()
    if not args.authorized:
        print("ERROR: --authorized is required", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    ab = _pair(args.serial, out / "ab", recorded_first=True)
    ba = _pair(args.serial, out / "ba", recorded_first=False)

    checks: dict = {}
    for name, pair in (("ab", ab), ("ba", ba)):
        a, b = pair["A_recorded"], pair["B_no_record"]
        checks[f"{name}_record_produced_frames"] = (
            a["frames_saved"] > 0 and a["frames_dir_exists"])
        checks[f"{name}_no_record_zero_image_work"] = (
            b["frames_saved"] == 0 and not b["frames_dir_exists"])
        checks[f"{name}_no_record_keeps_events"] = b["events"] > 0
        checks[f"{name}_diagnostics_complete"] = bool(
            (a["stats"] or {}).get("diagnostic_complete"))
        checks[f"{name}_release_before_flush"] = (
            a["release_before_flush"] and b["release_before_flush"])
        checks[f"{name}_producer_not_blocked"] = (
            (a["producer_call_ms"]["p90"] or 0) < 5.0
            and (b["producer_call_ms"]["p90"] or 0) < 5.0)
        checks[f"{name}_enqueue_to_written_bounded"] = (
            (a["enqueue_to_written_ms"]["p90"] or 0) < 1000.0)
    # The consumed-frame gap is dominated by the link.  It is only a
    # "diagnostic penalty" if recording is worse in BOTH orders by >100 ms.
    gap_ab = ab["delta"]["frame_gap_p90_ms"]
    gap_ba = ba["delta"]["frame_gap_p90_ms"]
    checks["no_consistent_recording_penalty"] = not (gap_ab > 100
                                                     and gap_ba > 100)

    report = {
        "schema": "petit.e02.physical_ab.v1",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "profile": {"size": SIZE, "fps": FPS, "bitrate": BITRATE},
        "tap": {"x": TAP_XY[0], "y": TAP_XY[1], "hold_s": 0.08,
                "note": "benign ground tap; no menu, purchase or destructive UI"},
        "pairs": {"AB": ab, "BA": ba},
        "combined_delta": {
            "producer_p90_ms": [ab["delta"]["producer_p90_ms"],
                                ba["delta"]["producer_p90_ms"]],
            "frame_gap_p90_ms": [gap_ab, gap_ba],
            "close_ms": [ab["delta"]["close_ms"], ba["delta"]["close_ms"]],
        },
        "checks": checks,
        "passed": all(checks.values()),
        "clock_domain": "host CLOCK_MONOTONIC; Android effective DOWN/UP not measured",
        "note": ("The transport call proves the UP was sent, not that Android "
                 "delivered it. Receiver-side measurement belongs to E04/V03. "
                 "The two orders separate diagnostic cost from link drift."),
    }
    (out / "ab_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "checks": checks,
                      "combined_delta": report["combined_delta"],
                      "ab": {"A_frames": ab["A_recorded"]["frames_saved"],
                             "A_producer": ab["A_recorded"]["producer_call_ms"],
                             "B_producer": ab["B_no_record"]["producer_call_ms"]},
                      "ba": {"A_frames": ba["A_recorded"]["frames_saved"],
                             "A_producer": ba["A_recorded"]["producer_call_ms"],
                             "B_producer": ba["B_no_record"]["producer_call_ms"]},
                      "out": str(out / "ab_report.json")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())