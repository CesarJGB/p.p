#!/usr/bin/env python3
"""P11 focused semantic verification (offline, no model, no tablet).

These checks exercise the tracker/selector invariants that cannot be inferred
from a single screenshot: duplicate frames, out-of-order frames, brief loss and
reacquisition, definitive loss, identity changes, target hysteresis and the
P12/P14 output contract.

Synthetic fixtures are used **only** to drive those semantics.  They are not
and must not be reported as in-game accuracy evidence; the real-frame replay is
``scripts/p11_replay.py``.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.perception import (FixtureDetector, FishPerception,  # noqa: E402
                              FrameIdentity, FrameStatus, PerceptionConfig,
                              SelectionStatus, TrackState)

OUT = ROOT / "artifacts" / "p11"
REPORT = OUT / "p11_verify_report.json"
_RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    _RESULTS.append({"check": name, "ok": bool(ok),
                     "detail": detail if detail is not None else None})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


class Harness:
    def __init__(self, *, max_age_s: float = 1.0) -> None:
        self.det = FixtureDetector({})
        self.p = FishPerception(
            self.det, config=PerceptionConfig(max_frame_age_s=max_age_s,
                                              live=False))
        self.width, self.height = 1024, 640
        self.img = np.zeros((self.height, self.width, 3), np.uint8)

    def set(self, frame_id: str, dets: list[tuple[tuple[float, float, float, float],
                                                  float, str]]) -> None:
        self.det._by_frame[frame_id] = [
            {"bbox_norm": bbox, "confidence": conf, "class": cls}
            for bbox, conf, cls in dets
        ]

    def step(self, *, t: float, seq: int, frame_id: str,
             dets: list[tuple[tuple[float, float, float, float], float, str]]
             | None = None, now: float | None = None, session: str = "s",
             geometry: str = "1024x640", epoch: str = "e"):
        if dets is not None:
            self.set(frame_id, dets)
        identity = FrameIdentity.replay_frame(
            frame_id=frame_id, seq=seq, decode_mono=t,
            width=self.width, height=self.height, session_id=session,
            geometry_id=geometry, epoch_id=epoch)
        return self.p.process(self.img, identity=identity,
                              now_mono=now if now is not None else t)


def _bbox(cx: float, cy: float, w: float = 0.06, h: float = 0.07):
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def test_confirm_duplicate() -> None:
    h = Harness()
    r0 = h.step(t=1000.0, seq=0, frame_id="f0",
                dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r1 = h.step(t=1000.1, seq=1, frame_id="f1",
                dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    check("p11_initial_tentative_abstains",
          r0.tracks and r0.tracks[0].state == TrackState.TENTATIVE
          and r0.selection_status == SelectionStatus.ABSTAINED,
          r0.selection_reason)
    check("p11_second_hit_confirms_and_selects",
          r1.target is not None and r1.target.status == SelectionStatus.SELECTED
          and r1.tracks[0].state == TrackState.CONFIRMED,
          r1.target.target_id if r1.target else None)
    hits_before = r1.tracks[0].hits
    misses_before = r1.tracks[0].misses
    r2 = h.step(t=1000.1, seq=1, frame_id="f1",
                dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    check("p11_duplicate_frame_is_not_new_evidence",
          r2.frame_status == FrameStatus.DUPLICATE
          and r2.target is not None
          and r2.target.status == SelectionStatus.HELD
          and r2.tracks[0].hits == hits_before
          and r2.tracks[0].misses == misses_before
          and r2.actionable is False,
          r2.target.reason if r2.target else None)
    check("p11_held_duplicate_has_no_new_actionable_frame",
          r2.target is not None and r2.target.frame.frame_id == "f1"
          and r2.selection_status == SelectionStatus.HELD)


def test_out_of_order() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="f0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r1 = h.step(t=1000.2, seq=2, frame_id="f2",
                dets=[(_bbox(0.52, 0.50), 0.85, "fish")])
    hits = r1.tracks[0].hits
    r2 = h.step(t=1000.1, seq=1, frame_id="f1",
                dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    check("p11_out_of_order_does_not_advance_tracker",
          r2.frame_status == FrameStatus.OUT_OF_ORDER
          and r2.tracks[0].hits == hits,
          {"status": r2.frame_status.value, "hits": r2.tracks[0].hits})


def test_lost_reacquire() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="f0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r1 = h.step(t=1000.1, seq=1, frame_id="f1",
                dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    target_id = r1.target.target_id
    r2 = h.step(t=1000.4, seq=2, frame_id="f2", dets=[])
    check("p11_brief_loss_is_held",
          r2.target is not None and r2.target.target_id == target_id
          and r2.target.status == SelectionStatus.HELD
          and r2.tracks[0].state == TrackState.LOST,
          r2.target.reason if r2.target else None)
    r3 = h.step(t=1000.7, seq=3, frame_id="f3", dets=[])
    check("p11_loss_within_grace_still_held",
          r3.target is not None and r3.target.status == SelectionStatus.HELD,
          r3.target.reason if r3.target else None)
    r4 = h.step(t=1000.9, seq=4, frame_id="f4",
                dets=[(_bbox(0.53, 0.50), 0.85, "fish")])
    check("p11_reacquires_same_identity",
          r4.target is not None and r4.target.target_id == target_id
          and r4.tracks[0].reacquired is True
          and r4.tracks[0].hits > 2,
          {"target": r4.target.target_id if r4.target else None,
           "tracks": [(t.track_id, t.reacquired, t.hits) for t in r4.tracks]})


def test_definitive_loss() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="f0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r1 = h.step(t=1000.1, seq=1, frame_id="f1",
                dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    old = r1.target.target_id
    r2 = h.step(t=1001.5, seq=2, frame_id="f2", dets=[])
    check("p11_definitive_loss_abandons_target",
          r2.target is None
          and r2.selection_status == SelectionStatus.ABSTAINED
          and not any(t.track_id == old and t.state != TrackState.EXPIRED
                      for t in r2.tracks),
          {"status": r2.selection_status.value,
           "reason": r2.abstain_reason,
           "tracks": [(t.track_id, t.state.value) for t in r2.tracks]})


def test_stale_frame() -> None:
    h = Harness(max_age_s=1.0)
    h.step(t=1000.0, seq=0, frame_id="f0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    h.step(t=1000.1, seq=1, frame_id="f1",
           dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    r2 = h.step(t=1000.1, seq=2, frame_id="f2",
                dets=[(_bbox(0.52, 0.50), 0.85, "fish")], now=1003.0)
    check("p11_stale_frame_is_not_actionable",
          r2.frame_status == FrameStatus.STALE
          and r2.actionable is False
          and r2.selection_status in (SelectionStatus.HELD,
                                      SelectionStatus.ABSTAINED),
          {"status": r2.frame_status.value,
           "selection": r2.selection_status.value,
           "age": r2.frame.age_s(1003.0)})


def test_no_flapping() -> None:
    h = Harness()
    t = 1000.0
    ids = []
    for i in range(20):
        t += 0.1
        r = h.step(t=t, seq=i, frame_id=f"n{i}",
                   dets=[(_bbox(0.40 + i * 0.002, 0.50), 0.85, "fish"),
                         (_bbox(0.60 + i * 0.002, 0.52), 0.82, "fish")])
        if r.target is not None:
            ids.append(r.target.target_id)
    check("p11_two_fish_do_not_flap",
          len(set(ids)) == 1 and h.p.selector.switches == 0,
          {"ids": ids[:3], "switches": h.p.selector.switches})


def test_hysteresis_switch() -> None:
    h = Harness()
    t = 1000.0
    h.step(t=t, seq=0, frame_id="h0",
           dets=[(_bbox(0.40, 0.50), 0.60, "fish")])
    r1 = h.step(t=t + 0.1, seq=1, frame_id="h1",
                dets=[(_bbox(0.40, 0.50), 0.60, "fish")])
    first = r1.target.target_id if r1.target else None
    # A much better fish appears, persistently.
    r_mid = None
    for i in range(2, 17):
        r = h.step(t=t + 0.1 * i, seq=i, frame_id=f"h{i}",
                   dets=[(_bbox(0.40, 0.50), 0.60, "fish"),
                         (_bbox(0.55, 0.55), 0.95, "fish")])
        if i == 10:
            r_mid = r
    final = r
    check("p11_switch_respects_persistence_and_cooldown",
          first is not None and r_mid.target is not None
          and r_mid.target.target_id == first
          and final.target is not None
          and final.target.target_id != first
          and h.p.selector.switches >= 1,
          {"first": first,
           "at_1s": r_mid.target.target_id if r_mid.target else None,
           "final": final.target.target_id if final.target else None,
           "switches": h.p.selector.switches})


def test_identity_change() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="a0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r1 = h.step(t=1000.1, seq=1, frame_id="a1",
                dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    old_id = r1.target.target_id
    r2 = h.step(t=1000.2, seq=0, frame_id="b0", session="s2",
                dets=[(_bbox(0.30, 0.60), 0.85, "fish")])
    r3 = h.step(t=1000.3, seq=1, frame_id="b1", session="s2",
                dets=[(_bbox(0.31, 0.60), 0.85, "fish")])
    check("p11_identity_change_resets_tracks",
          r2.tracks and r2.tracks[0].track_id != old_id
          and r2.selection_status == SelectionStatus.ABSTAINED
          and r3.target is not None
          and r3.target.target_id != old_id
          and r3.target.frame.session_id == "s2",
          {"old": old_id,
           "new": r3.target.target_id if r3.target else None})
    # Geometry/epoch changes use the same reset path.
    r4 = h.step(t=1000.4, seq=2, frame_id="g0", session="s3",
                geometry="800x600", epoch="e2",
                dets=[(_bbox(0.30, 0.60), 0.85, "fish")])
    r5 = h.step(t=1000.5, seq=3, frame_id="g1", session="s3",
                geometry="800x600", epoch="e2",
                dets=[(_bbox(0.31, 0.60), 0.85, "fish")])
    check("p11_geometry_epoch_change_resets_tracks",
          r4.tracks and r4.tracks[0].track_id not in (old_id,
                                                      r3.target.target_id if r3.target else old_id)
          and r5.target is not None
          and r5.target.frame.geometry_id == "800x600"
          and r5.target.frame.epoch_id == "e2",
          {"new": r5.target.target_id if r5.target else None,
           "geometry": r5.target.frame.geometry_id if r5.target else None})


def test_contract() -> None:
    h = Harness()
    h.step(t=1000.0, seq=0, frame_id="c0",
           dets=[(_bbox(0.50, 0.50), 0.85, "fish")])
    r = h.step(t=1000.1, seq=1, frame_id="c1",
               dets=[(_bbox(0.51, 0.50), 0.85, "fish")])
    target = r.target
    payload = target.as_dict() if target else {}
    required = ("target_id", "frame", "position_norm", "bbox_norm",
                "confidence", "track_state", "prediction", "uncertainty_norm",
                "status", "reason", "evidence")
    check("p11_contract_has_required_fields",
          target is not None and all(k in payload for k in required),
          sorted(payload.keys()))
    check("p11_contract_separates_observed_and_estimated",
          target is not None
          and target.evidence.value == "observed"
          and target.prediction.evidence.value == "estimated",
          {"target": target.evidence.value if target else None,
           "prediction": target.prediction.evidence.value if target else None})
    check("p11_contract_does_not_invent_range",
          target is not None
          and target.extra.get("range_model") == "unavailable"
          and target.extra.get("throwable") == "unknown"
          and "meters" not in json.dumps(payload).lower(),
          target.extra if target else None)
    check("p11_contract_preserves_frame_identity",
          target is not None
          and target.frame.session_id == "s"
          and target.frame.geometry_id == "1024x640"
          and target.frame.epoch_id == "e"
          and target.frame.frame_id == "c1",
          target.frame.as_dict() if target else None)
    bbox = target.bbox_norm if target else (0, 0, 0, 0)
    check("p11_contract_bbox_is_normalised",
          all(0.0 <= v <= 1.0 for v in bbox),
          bbox)


def test_live_contract() -> None:
    class Packet:
        def __init__(self, i: int) -> None:
            self.frame_id = f"live:{i}"
            self.seq = i
            self.session_id = "live-s"
            self.geometry_id = "1024x640"
            self.epoch_id = "live-e"
            self.decode_mono = 2000.0 + i * 0.1
            self.width = 1024
            self.height = 640
            self.time_valid = True
            self.geometry_valid = True
            self.stream_state = "live"

    frames = {
        f"live:{i}": [{"bbox_norm": (0.45 + i * 0.01, 0.45,
                                     0.55 + i * 0.01, 0.55),
                       "confidence": 0.85, "class": "fish"}]
        for i in range(3)
    }
    p = FishPerception(FixtureDetector(frames))
    img = np.zeros((640, 1024, 3), np.uint8)
    results = [p.process(img, Packet(i), now_mono=2000.0 + i * 0.1)
               for i in range(3)]
    check("p11_live_pts_frame_is_actionable",
          results[1].frame.temporal_provenance == "pts_verified"
          and results[1].live is True
          and results[1].actionable is True
          and results[1].target is not None
          and results[1].target.status == SelectionStatus.SELECTED,
          {"actionable": results[1].actionable,
           "status": results[1].selection_status.value,
           "provenance": results[1].frame.temporal_provenance})
    # A live frame without PTS must never be actionable.
    broken = Packet(3)
    broken.time_valid = False
    r = p.process(img, broken, now_mono=2000.3)
    check("p11_live_missing_pts_is_not_actionable",
          r.frame_status == FrameStatus.INVALID_TIME
          and r.actionable is False,
          {"status": r.frame_status.value, "actionable": r.actionable})


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for fn in (test_confirm_duplicate, test_out_of_order, test_lost_reacquire,
               test_definitive_loss, test_stale_frame, test_no_flapping,
               test_hysteresis_switch, test_identity_change, test_contract,
               test_live_contract):
        fn()
    failed = [r for r in _RESULTS if not r["ok"]]
    report = {
        "schema": "petit.p11.verify.v1",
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
    print(f"\nP11 semantics: {report['passed']}/{len(_RESULTS)} checks, "
          f"verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())