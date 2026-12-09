#!/usr/bin/env python3
"""E04 physical policy trace: real backend B + synthetic observations.

This is not a game attempt and does not claim a catch.  It drives the canonical
``SemiAutoFisher._reel`` policy against the real local Android helper and the
neutral receiver, while the *observations* are synthetic (REELING, then
FREE_CONFIRMED) because E04 does not own the bite/tension detectors.

It is the physical complement to the offline policy tests: it shows on the
tablet that the hookset segment is not cut by the reel heartbeat and that the
actuator closes every contact.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.actuator import GeometryRef, LocalAndroidActuator  # noqa: E402
from petit.observable import WorldSnapshot, WorldState  # noqa: E402
from petit.recording import RunRecorder  # noqa: E402
from petit.scrcpy import ScrcpyClient  # noqa: E402
from petit.semiauto import SemiAutoFisher  # noqa: E402

PKG = "petit.e04.neutral"
REMOTE_LOG = f"/data/user/0/{PKG}/files/e04_events.jsonl"


class DummyVision:
    def tool_panel_score(self, frame):
        return 0.46

    def detect_bite(self, frame):
        return None

    def detect_bobber(self, frame):
        return None

    def detect_red_line(self, frame):
        return None

    def score_catch_toast(self, frame):
        return 0.0


def read_events(serial: str) -> list[dict]:
    import subprocess
    out = subprocess.run(["adb", "-s", serial, "shell", "run-as", PKG,
                          "cat", REMOTE_LOG], capture_output=True, text=True,
                         timeout=30)
    events = []
    for line in out.stdout.splitlines():
        if line.strip().startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--out", default=str(ROOT / "artifacts/e04/physical/policy_01"))
    ap.add_argument("--jar", default=str(ROOT / "artifacts/e04/build/e04touch.jar"))
    ap.add_argument("--free-after", type=float, default=2.20,
                    help="seconds of synthetic REELING before FREE_CONFIRMED")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    client = ScrcpyClient(serial=args.serial, max_size=1024, max_fps=12,
                          bitrate=900_000).start()
    try:
        geom = client.grabber.geometry
        geometry = GeometryRef(geom.width, geom.height, geom.geometry_id,
                               client.session_id)
        import subprocess
        subprocess.run(["adb", "-s", args.serial, "shell", "am", "force-stop",
                        PKG], capture_output=True)
        subprocess.run(["adb", "-s", args.serial, "shell", "am", "start", "-W",
                        "-n", f"{PKG}/.MainActivity"], capture_output=True)
        time.sleep(0.7)
        actuator = LocalAndroidActuator(args.serial, jar=args.jar,
                                        max_pulse_ms=1500,
                                        ack_timeout_s=1.0)
        actuator.update_geometry(geometry)
        actuator.open()
        recorder = RunRecorder(out / "run", frames=False)
        fisher = SemiAutoFisher(client, run_dir=out / "run", mode="manual",
                                recorder=recorder, vision=DummyVision(),
                                actuator=actuator,
                                log=lambda msg: print(f"[policy] {msg}", flush=True))
        fisher._actuator_open = True
        start = time.monotonic()
        free_at = start + args.free_after
        state = {"calls": 0}

        def fake_observe(pkt, **_kwargs):
            state["calls"] += 1
            now = time.monotonic()
            if now >= free_at:
                snap = WorldSnapshot(
                    state=WorldState.FREE_CONFIRMED, actionable=True,
                    reason="confirmed", evidence=("hud_free:0.46",),
                    frame_id=pkt.frame_id, seq=pkt.seq,
                    session_id=pkt.session_id, geometry_id=pkt.geometry_id,
                    epoch_id=pkt.epoch_id, confirmed_frames=2, age_s=0.0)
            else:
                snap = WorldSnapshot(
                    state=WorldState.REELING, actionable=True,
                    reason="confirmed", evidence=("reel_button",),
                    frame_id=pkt.frame_id, seq=pkt.seq,
                    session_id=pkt.session_id, geometry_id=pkt.geometry_id,
                    epoch_id=pkt.epoch_id, confirmed_frames=2, age_s=0.0)
            fisher._last_world = snap
            fisher._last_signal_metrics = None
            return snap

        fisher._observe = fake_observe
        result = fisher._reel()
        time.sleep(0.3)
        events = read_events(args.serial)
        contacts = {}
        for ev in events:
            if ev.get("event") not in ("down", "up", "cancel"):
                continue
            seq = ev.get("seq")
            contacts.setdefault(seq, {"seq": seq})
            if ev["event"] == "down":
                contacts[seq]["down"] = ev
            else:
                contacts[seq].setdefault("ups", []).append(ev)
        pulses = []
        for seq in sorted(contacts):
            c = contacts[seq]
            down = c.get("down")
            up = (c.get("ups") or [None])[-1]
            if down and up:
                pulses.append({
                    "seq": seq,
                    "down_event_ms": down.get("event_time_ms"),
                    "up_event_ms": up.get("event_time_ms"),
                    "duration_ms": up.get("event_time_ms") - down.get("event_time_ms"),
                    "up_action": up.get("event"),
                })
        report = {
            "schema": "petit.e04.policy_physical.v1",
            "scope": "canonical _reel + real backend B + synthetic observations",
            "free_after_s": args.free_after,
            "policy": result.recovery,
            "reel_result": {
                "outcome": result.outcome,
                "holds": result.holds,
                "releases": result.releases,
                "tension_releases": result.red_events,
                "max_hold_ms": round(result.max_hold_s * 1000.0, 1),
                "frames": result.frames,
                "notes": result.notes,
            },
            "android_events": events,
            "pulses": pulses,
            "contacts_left": sum(1 for c in contacts.values()
                                 if c.get("down") and not c.get("ups")),
            "n_pulses": len(pulses),
            "hookset_pulse_ms": pulses[0]["duration_ms"] if pulses else None,
            "later_pulses_ms": [p["duration_ms"] for p in pulses[1:]],
            "notes": [
                "Synthetic visual observations; no game capture is claimed.",
                "Pulse durations are Android MotionEvent UP-DOWN.",
                "Hookset should be ~1100 ms (provisional), not the 450 ms heartbeat.",
            ],
        }
        (out / "policy_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        (out / "android_events.jsonl").write_text(
            "\n".join(json.dumps(e, sort_keys=True) for e in events) + "\n",
            encoding="utf-8")
        recorder.close(final_summary={"scope": "e04_policy_physical"},
                       timeout_s=5.0)
        print(json.dumps({k: report[k] for k in
                          ("n_pulses", "hookset_pulse_ms", "later_pulses_ms",
                           "contacts_left")}, indent=2))
    finally:
        try:
            client.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())