#!/usr/bin/env python3
"""P11.1 focused verification: observation time vs processing time (offline).

Checks F01 (the tracker must not rejuvenate an observation that was already
old when it was processed) and F02 (a slow inference must not publish an
actionable target from an expired frame).  All fixtures are synthetic and only
exercise semantics; they are not accuracy evidence.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.perception import (Detection, DetectionValidity, FishPerception,  # noqa: E402
                              FixtureDetector, FrameIdentity, FrameStatus,
                              PerceptionConfig, SelectionStatus, TrackState)
from petit.perception.types import FishClass  # noqa: E402

OUT = ROOT / "artifacts" / "p11"
REPORT = OUT / "p11_1_verify_report.json"
_RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    _RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


class SlowFixtureDetector(FixtureDetector):
    def __init__(self, *args, delay_s: float = 0.0, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.delay_s = float(delay_s)

    def infer(self, frame, identity, context, **kwargs):
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return super().infer(frame, identity, context, **kwargs)


def _bbox(cx: float, cy: float, w: float = 0.06, h: float = 0.07):
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


class Harness:
    def __init__(self, *, delay_s: float = 0.0, max_age_s: float = 1.0,
                 identity_provider=None, live: bool = False) -> None:
        dets: dict[str, list[dict]] = {}
        self.det = SlowFixtureDetector(dets, delay_s=delay_s)
        self.p = FishPerception(
            self.det,
            config=PerceptionConfig(max_frame_age_s=max_age_s, live=live),
            identity_provider=identity_provider)
        self.width, self.height = 1024, 640
        self.img = np.zeros((self.height, self.width, 3), np.uint8)

    def step(self, *, t: float, seq: int, frame_id: str,
             dets=None, now: float | None = None,
             session: str = "s", geometry: str = "1024x640", epoch: str = "e",
             provenance: str = "replay_clock", live: bool = False):
        if dets is not None:
            self.det._by_frame[frame_id] = [
                {"bbox_norm": bbox, "confidence": conf, "class": cls}
                for bbox, conf, cls in dets
            ]
        identity = FrameIdentity(
            frame_id=frame_id, seq=seq, session_id=session,
            geometry_id=geometry, epoch_id=epoch, decode_mono=t,
            width=self.width, height=self.height,
            time_valid=not live or provenance == "pts_verified",
            geometry_valid=True, stream_state="live",
            temporal_provenance=provenance, replay=not live)
        return self.p.process(self.img, identity=identity,
                              now_mono=now if now is not None else t)


def test_observation_time_not_processing_time() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="a0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.0)
    # The frame is 0.9 s old when it is processed at 1000.9.
    r1 = h.step(t=1000.1, seq=1, frame_id="a1",
                dets=[(_bbox(0.52, 0.50), 0.85, "fish")], now=1000.9)
    tr = r1.tracks[0]
    check("f01_last_seen_is_observation_time",
          abs(tr.last_seen_mono - 1000.1) < 1e-6,
          {"last_seen": tr.last_seen_mono, "processing_now": 1000.9})
    check("f01_age_uses_current_instant",
          abs(tr.observation_age_s - 0.8) < 0.02,
          {"age": tr.observation_age_s, "expected": 0.8})
    # 0.1 s of true motion over a 0.1 s observation interval: 0.2 norm/s.
    # First velocity sample: EMA(0 -> measured) with alpha=0.55.
    check("f01_velocity_uses_observation_dt",
          abs(tr.velocity_norm_s[0] - 0.55 * 0.2) < 0.02,
          {"vx": tr.velocity_norm_s[0], "expected": 0.11})
    check("f01_valid_until_is_observation_based",
          r1.target is not None
          and abs(r1.target.valid_until_mono - (1000.1 + 1.0)) < 1e-6,
          None if r1.target is None else
          {"valid_until": r1.target.valid_until_mono,
           "expected": 1001.1})


def test_stale_by_observation_age() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="b0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.0)
    r = h.step(t=1000.1, seq=1, frame_id="b1",
               dets=[(_bbox(0.51, 0.50), 0.85, "fish")], now=1001.3)
    check("f01_old_observation_is_stale_even_if_processed_now",
          r.frame_status == FrameStatus.STALE and r.actionable is False,
          {"status": r.frame_status.value, "age": r.frame.age_s(1001.3)})


def test_non_monotonic_detection_time() -> None:
    from petit.perception import FishTracker
    tracker = FishTracker()
    img = np.zeros((640, 1024, 3), np.uint8)
    ident0 = FrameIdentity.replay_frame(
        frame_id="c0", seq=0, decode_mono=1000.0, width=1024, height=640,
        session_id="s", geometry_id="g", epoch_id="e")
    det0 = Detection(
        detection_id="d0", frame=ident0, observed_mono=1000.0,
        bbox_norm=_bbox(0.50, 0.50), center_norm=(0.50, 0.50),
        aim_point_norm=(0.50, 0.50), confidence=0.9, fish_class=FishClass.FISH,
        validity=DetectionValidity.VALID, source="test")
    tracker.update(ident0, [det0], now_mono=1000.0)
    ident1 = FrameIdentity.replay_frame(
        frame_id="c1", seq=1, decode_mono=1000.1, width=1024, height=640,
        session_id="s", geometry_id="g", epoch_id="e")
    det1 = Detection(
        detection_id="d1", frame=ident1, observed_mono=1000.5,  # future
        bbox_norm=_bbox(0.60, 0.50), center_norm=(0.60, 0.50),
        aim_point_norm=(0.60, 0.50), confidence=0.9, fish_class=FishClass.FISH,
        validity=DetectionValidity.VALID, source="test")
    upd = tracker.update(ident1, [det1], now_mono=1000.6)
    check("f01_future_observation_time_is_rejected",
          upd.counts.get("timestamp_anomalies", 0) >= 1
          and tracker.timestamp_anomalies >= 1,
          {"anomalies": tracker.timestamp_anomalies,
           "detail": upd.detail})


def test_unknown_timestamp_no_update() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="u0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r = h.step(t=0.0, seq=1, frame_id="u1", provenance="unknown",
               dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    check("f01_unknown_timestamp_is_not_tracked",
          r.frame_status == FrameStatus.INVALID_TIME
          and r.actionable is False,
          {"status": r.frame_status.value})


def test_slow_inference_expires() -> None:
    h = Harness(delay_s=1.15, live=True, max_age_s=1.0)
    h.step(t=1000.0, seq=0, frame_id="s0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.0,
           provenance="pts_verified", live=True)
    r = h.step(t=1000.1, seq=1, frame_id="s1",
               dets=[(_bbox(0.51, 0.50), 0.85, "fish")], now=1000.2,
               provenance="pts_verified", live=True)
    ok, reason = r.actionable_at(1000.2)
    check("f02_slow_inference_is_stale_after_inference",
          r.frame_status == FrameStatus.STALE
          and r.actionable is False,
          {"status": r.frame_status.value,
           "age": r.diagnostics.get("temporal", {})})
    check("f02_slow_inference_target_is_not_actionable",
          ok is False
          and (r.target is None
               or r.target.status != SelectionStatus.SELECTED)
          and r.selection_status != SelectionStatus.SELECTED,
          {"reason": reason,
           "target_status": None if r.target is None else r.target.status.value,
           "selection": r.selection_status.value})


def test_stale_frame_does_not_rewind_frontier() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="q0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.0)
    stale = h.step(t=1001.0, seq=1, frame_id="q1",
                   dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1003.0)
    # The discarded frame was not remembered: replaying it is stale again, not
    # a duplicate of the accepted frontier.
    stale_again = h.step(t=1001.0, seq=1, frame_id="q1",
                         dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1003.0)
    # This frame is newer than the accepted frontier (t=1000.0) but older than
    # the discarded stale frame (t=1001.0).  It must still be accepted.
    fresh = h.step(t=1000.5, seq=2, frame_id="q2",
                   dets=[(_bbox(0.51, 0.50), 0.85, "fish")], now=1000.6)
    # Replaying q0 is now an old frame relative to the accepted q2 frontier,
    # proving the frontier did not stay at 1001.0 nor rewind to 1000.0.
    old = h.step(t=1000.0, seq=0, frame_id="q0",
                 dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.7)
    check("f02_stale_frame_does_not_advance_frontier",
          stale.frame_status == FrameStatus.STALE
          and stale_again.frame_status == FrameStatus.STALE
          and fresh.frame_status == FrameStatus.OK
          and old.frame_status == FrameStatus.OUT_OF_ORDER,
          {"stale": stale.frame_status.value,
           "stale_again": stale_again.frame_status.value,
           "fresh": fresh.frame_status.value,
           "old": old.frame_status.value})


def test_identity_authority_recheck() -> None:
    calls = {"n": 0}

    def provider():
        calls["n"] += 1
        # Match on the pre-check, change by the time the result is published.
        session = "s" if calls["n"] <= 2 else "s2"
        return (session, "1024x640", "e")

    h = Harness(identity_provider=provider)
    h.step(t=1000.0, seq=0, frame_id="i0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.0)
    r = h.step(t=1000.1, seq=1, frame_id="i1",
               dets=[(_bbox(0.51, 0.50), 0.85, "fish")], now=1000.1)
    check("f02_identity_change_during_inference_blocks_action",
          r.frame_status == FrameStatus.IDENTITY_CHANGED
          and r.actionable is False
          and r.target is None
          and r.selection_status == SelectionStatus.ABSTAINED,
          {"status": r.frame_status.value, "calls": calls["n"],
           "selection": r.selection_status.value})


def test_actionable_at_consumption() -> None:
    h = Harness(live=True)
    h.step(t=1000.0, seq=0, frame_id="z0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")], now=1000.0,
           provenance="pts_verified", live=True)
    r = h.step(t=1000.1, seq=1, frame_id="z1",
               dets=[(_bbox(0.51, 0.50), 0.85, "fish")], now=1000.1,
               provenance="pts_verified", live=True)
    ok_now, reason_now = r.actionable_at(1000.15)
    ok_late, reason_late = r.actionable_at(1003.0)
    ok_session, reason_session = r.actionable_at(
        1000.15, session_id="other")
    check("f02_actionable_at_consumption",
          r.actionable is True and ok_now is True and reason_now == "ok"
          and ok_late is False and reason_late in ("frame_stale",
                                                    "target_expired")
          and ok_session is False and reason_session == "session_changed",
          {"now": reason_now, "late": reason_late,
           "session": reason_session})


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for fn in (test_observation_time_not_processing_time,
               test_stale_by_observation_age,
               test_non_monotonic_detection_time,
               test_unknown_timestamp_no_update,
               test_slow_inference_expires,
               test_stale_frame_does_not_rewind_frontier,
               test_identity_authority_recheck,
               test_actionable_at_consumption):
        fn()
    failed = [r for r in _RESULTS if not r["ok"]]
    report = {
        "schema": "petit.p11_1.verify.v1",
        "offline_only": True,
        "tablet_used": False,
        "model_used": False,
        "fixtures_are_semantic_only": True,
        "checks": _RESULTS,
        "passed": len(_RESULTS) - len(failed),
        "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nP11.1 temporal integrity: {report['passed']}/{len(_RESULTS)} "
          f"checks, verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())