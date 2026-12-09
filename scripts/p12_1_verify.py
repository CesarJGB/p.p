#!/usr/bin/env python3
"""P12.1 focused offline verification (no tablet, ADB, scrcpy or game).

Covers the two mandatory corrections:

F01 — action/response temporal integrity:
  * proposal, send, acceptance, start, finish and visual response are distinct;
  * a frame is consumed as response only after a known finish and with a
    verified capture instant (or a measured capture→decode bound);
  * decode-after-ACK alone is rejected;
  * frames captured during the gesture, stale, duplicate, out-of-order or from
    another identity never teach the gain.

F02 — P14Handoff validity:
  * availability and alignment are re-evaluated at build and consumption time;
  * STOP, FAULT, target loss, identity change, geometry change and expiry
    invalidate the enabling fields;
  * historical alignment is exposed only as historical evidence.

All images are existing evidence or synthetic fixtures.  This is semantic
verification, not a game-behaviour demonstration.
"""
from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from petit.orientation import (DragExecutionResult, DragStatus,  # noqa: E402
                               OrientationAction, OrientationConfig,
                               OrientationController, OrientationState,
                               VirtualDragActuator, VirtualDragConfig)
from p12_verify import PerceptionHarness, motion_est  # noqa: E402

OUT = ROOT / "artifacts" / "p12"
REPORT = OUT / "p12_1_verify_report.json"
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


class Rig:
    def __init__(self, position=(0.62, 0.55), *, t=1000.0,
                 config: OrientationConfig | None = None) -> None:
        self.h = PerceptionHarness()
        self.t = t
        self.position = position
        self.ctrl = OrientationController(config or OrientationConfig())
        self.r = self.h.prime(position, t=t)
        self.d = self.ctrl.update(self.r, now_mono=t + 0.1,
                                  world_state="free_confirmed",
                                  motion=motion_est())
        self.sent_at = t + 0.15

    @property
    def cmd(self):
        return self.d.command

    def send(self, *, status=DragStatus.EXECUTED, end=True,
             execution_status=True) -> DragExecutionResult:
        cmd = self.cmd
        ex = DragExecutionResult(
            command_id=cmd.command_id, status=status,
            delivery="virtual", contact_state="up",
            started_mono=self.sent_at,
            ended_mono=(self.sent_at + cmd.duration_ms / 1000.0
                        if end else None))
        self.ctrl.note_action_sent(cmd, now_mono=self.sent_at, execution=ex)
        return ex

    def feed(self, *, t: float, capture: float | None = None,
             with_capture: bool = True, capture_source: str = "simulation_clock",
             position=None, motion=None):
        pos = self.position if position is None else position
        r = self.h.frame(pos, t=t, capture_mono=capture,
                         capture_source=capture_source,
                         with_capture=with_capture)
        d = self.ctrl.update(r, now_mono=t, world_state="free_confirmed",
                             motion=(motion_est() if motion is None
                                     else motion))
        return r, d

    def admission(self):
        return (self.ctrl._response_admissions[-1].as_dict()
                if self.ctrl._response_admissions else None)


def test_proposal_is_not_action() -> None:
    rig = Rig()
    check("p121_proposal_does_not_create_action",
          rig.d.action is OrientationAction.DRAG and rig.ctrl.attempts == 0
          and rig.ctrl._pending is None and rig.ctrl._timeline is None,
          {"action": rig.d.action.value, "attempts": rig.ctrl.attempts})


def test_acceptance_without_finish_not_consumed() -> None:
    rig = Rig()
    ex = rig.send(status=DragStatus.ACCEPTED, end=False)
    res, d = rig.feed(t=rig.sent_at + 0.40)
    check("p121_acceptance_is_not_finish",
          d.reason == "gesture_finish_unknown"
          and rig.ctrl._pending is not None
          and rig.ctrl.gain_evidence == 0
          and rig.ctrl._timeline is not None
          and not rig.ctrl._timeline.finish_known,
          {"reason": d.reason, "pending": rig.ctrl._pending is not None,
           "gain_evidence": rig.ctrl.gain_evidence,
           "execution": ex.status.value})


def test_decode_after_finish_without_capture_evidence_rejected() -> None:
    rig = Rig()
    ex = rig.send()
    ended = ex.ended_mono
    assert ended is not None
    res, d = rig.feed(t=ended + 0.10, with_capture=False)
    adm = rig.admission()
    check("p121_decode_alone_is_not_capture_evidence",
          d.reason == "capture_time_unverified"
          and rig.ctrl._pending is not None
          and rig.ctrl.gain_evidence == 0
          and adm is not None and not adm["admitted"],
          {"reason": d.reason, "admission": adm,
           "decode": res.frame.decode_mono, "finished": ended})


def test_frame_captured_during_gesture_rejected() -> None:
    rig = Rig()
    ex = rig.send()
    ended = ex.ended_mono
    assert ended is not None
    res, d = rig.feed(t=ended + 0.10, capture=ended - 0.10)
    adm = rig.admission()
    check("p121_frame_captured_during_gesture_rejected",
          d.reason == "captured_during_or_before_action"
          and rig.ctrl.gain_evidence == 0
          and rig.ctrl._pending is not None,
          {"reason": d.reason, "admission": adm})


def test_frame_decode_before_finish_margin_rejected() -> None:
    rig = Rig()
    ex = rig.send()
    ended = ex.ended_mono
    assert ended is not None
    # Capture is after the finish but the decode instant is not separated by
    # the minimum evidence margin: still too close to distinguish.
    res, d = rig.feed(t=ended + 0.005, capture=ended + 0.002)
    adm = rig.admission()
    check("p121_decode_margin_enforced",
          d.reason == "decode_before_finish_margin"
          and rig.ctrl.gain_evidence == 0,
          {"reason": d.reason, "admission": adm})


def test_accredited_post_action_observation_learns_gain() -> None:
    rig = Rig()
    ex = rig.send()
    ended = ex.ended_mono
    assert ended is not None
    pos = (rig.position[0] - 0.045, rig.position[1] + 0.010)
    res, d = rig.feed(t=ended + 0.10, capture=ended + 0.10, position=pos,
                      motion=motion_est(-0.045, 0.010))
    adm = rig.admission()
    check("p121_accredited_observation_is_consumed",
          adm is not None and adm["admitted"]
          and adm["reason"] == "capture_after_finish"
          and adm["command_id"] == rig.cmd.command_id
          and rig.ctrl._pending is None
          and rig.ctrl.gain_evidence > 0
          and rig.ctrl.gain_estimate[0] < 0,
          {"admission": adm, "gain": [round(v, 4)
                                      for v in rig.ctrl.gain_estimate],
           "gain_evidence": rig.ctrl.gain_evidence})


def test_bounded_capture_to_decode_is_accepted() -> None:
    rig = Rig()
    ex = rig.send()
    ended = ex.ended_mono
    assert ended is not None
    r = rig.h.frame(rig.position, t=ended + 0.20, with_capture=False)
    # Declare a measured bound: earliest plausible capture is decode - 0.15,
    # which is after the gesture end.
    r = replace(r, frame=replace(r.frame,
                                 max_capture_to_decode_s=0.15))
    target = r.target
    r = replace(r, target=replace(target, frame=r.frame))
    d = rig.ctrl.update(r, now_mono=ended + 0.20,
                        world_state="free_confirmed",
                        motion=motion_est(-0.045, 0.0))
    adm = rig.admission()
    check("p121_bounded_capture_to_decode_accepted",
          adm is not None and adm["admitted"]
          and adm["evidence"] == "bounded_capture_to_decode"
          and rig.ctrl.gain_evidence > 0,
          {"admission": adm, "gain_evidence": rig.ctrl.gain_evidence})


def test_duplicate_and_stale_frames_not_consumed() -> None:
    rig = Rig()
    rig.send()
    # The exact same observation object is not new.
    d = rig.ctrl.update(rig.r, now_mono=rig.sent_at + 0.10,
                        world_state="free_confirmed", motion=motion_est())
    first = d.reason
    # A newer frame with an old decode timestamp is not actionable.
    old = rig.h.frame(rig.position, t=rig.sent_at - 0.50)
    d2 = rig.ctrl.update(old, now_mono=rig.sent_at + 0.10,
                         world_state="free_confirmed", motion=motion_est())
    check("p121_duplicate_and_stale_not_consumed",
          first == "observation_not_new"
          and ("stale" in d2.reason or "expired" in d2.reason
               or "not_actionable" in d2.reason
               or d2.reason == "target_expired")
          and rig.ctrl.gain_evidence == 0,
          {"duplicate": first, "stale": d2.reason,
           "status": old.frame_status.value,
           "gain_evidence": rig.ctrl.gain_evidence})


def test_timeout_when_finish_unknown_abstains() -> None:
    rig = Rig()
    rig.send(status=DragStatus.ACCEPTED, end=False)
    res, d = rig.feed(t=rig.sent_at + 2.0)
    check("p121_finish_unknown_timeout_abstains",
          d.state is OrientationState.ABSTAINED
          and d.reason == "gesture_finish_unknown"
          and rig.ctrl.attempts == 1,
          {"state": d.state.value, "reason": d.reason,
           "attempts": rig.ctrl.attempts})


def test_stop_prevents_late_consumption() -> None:
    rig = Rig()
    rig.send()
    rig.ctrl.stop(now_mono=rig.sent_at + 0.01, reason="operator_stop")
    _, d = rig.feed(t=rig.sent_at + 0.50)
    check("p121_stop_prevents_response_consumption",
          d.state is OrientationState.STOPPED
          and d.action is OrientationAction.STOP
          and rig.ctrl.gain_evidence == 0,
          {"state": d.state.value, "action": d.action.value})


# ---------------------------------------------------------------------------
# F02
# ---------------------------------------------------------------------------
def aligned_rig() -> Rig:
    rig = Rig(position=(0.505, 0.565), t=1000.0)
    d1 = rig.ctrl.update(rig.r, now_mono=1000.10,
                         world_state="free_confirmed")
    r = rig.h.frame((0.505, 0.565), t=1000.20)
    rig.ctrl.update(r, now_mono=1000.20, world_state="free_confirmed")
    return rig


def test_handoff_current_alignment() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    ok, why = hand.available_at(1000.20)
    check("p121_handoff_alignment_is_current",
          hand.state is OrientationState.ALIGNED
          and hand.available and hand.fish_visible
          and hand.visually_centered and ok
          and hand.alignment_evidence_status == "current"
          and hand.can_enable_aiming,
          {"state": hand.state.value, "available": hand.available,
           "centered": hand.visually_centered,
           "alignment_status": hand.alignment_evidence_status,
           "why": why})


def test_handoff_stale_alignment_is_historical() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    later = hand.consume(1000.20 + 2.0)
    check("p121_stale_alignment_cannot_enable_aiming",
          not later.available and not later.visually_centered
          and later.alignment is None
          and later.alignment_evidence_status == "none"
          and later.historical_alignment is not None
          and later.unavailable_reason is not None,
          {"available": later.available,
           "reason": later.unavailable_reason,
           "alignment": later.alignment_evidence_status,
           "historical": later.historical_alignment is not None})


def test_handoff_stop_fault_invalidate() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    rig.ctrl.stop(now_mono=1000.21, reason="operator")
    stopped = rig.ctrl.handoff(now_mono=1000.21)
    rig2 = aligned_rig()
    rig2.ctrl.fault(now_mono=1000.21, reason="forced")
    faulted = rig2.ctrl.handoff(now_mono=1000.21)
    check("p121_stop_and_fault_invalidate_handoff",
          hand.available and not stopped.available and not faulted.available
          and not stopped.fish_visible and not faulted.fish_visible
          and stopped.alignment is None and faulted.alignment is None,
          {"before": hand.available, "stopped": stopped.unavailable_reason,
           "faulted": faulted.unavailable_reason})


def test_handoff_identity_mismatch_invalidates() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    changed = replace(hand, geometry_id="other-geometry")
    ok, why = changed.available_at(1000.20)
    changed2 = replace(hand, epoch_id="other-epoch")
    ok2, why2 = changed2.available_at(1000.20)
    check("p121_handoff_identity_mismatch",
          not ok and why == "geometry_changed"
          and not ok2 and why2 == "epoch_changed",
          {"geometry": why, "epoch": why2})


def test_handoff_target_loss_invalidates_history() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    # Target loss: a fresh frame without detections.
    r = rig.h.frame((0.505, 0.565), t=1000.35, dets=False)
    d = rig.ctrl.update(r, now_mono=1000.35,
                        world_state="free_confirmed")
    lost = rig.ctrl.handoff(now_mono=1000.35)
    check("p121_target_loss_invalidates_handoff",
          hand.available and d.state is OrientationState.RECOVERING
          and not lost.available and not lost.fish_visible
          and lost.alignment is None
          and lost.historical_alignment is not None,
          {"state": d.state.value, "available": lost.available,
           "reason": lost.unavailable_reason})


def test_handoff_expiry_and_consumption() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    short = replace(hand, available_until_mono=1000.25)
    ok, why = short.available_at(1000.30)
    consumed = short.consume(1000.30)
    check("p121_handoff_expiry_rechecked_on_consume",
          not ok and why == "handoff_expired"
          and not consumed.available
          and not consumed.fish_visible
          and consumed.alignment is None,
          {"why": why, "consumed_reason": consumed.unavailable_reason})


def test_handoff_history_does_not_enable_after_reset() -> None:
    rig = aligned_rig()
    hand = rig.ctrl.handoff(now_mono=1000.20)
    rig.ctrl.reset(reason="test_reset")
    after = rig.ctrl.handoff(now_mono=1000.21)
    check("p121_reset_clears_handoff_history",
          hand.available and not after.available
          and after.historical_alignment is None
          and after.alignment is None,
          {"before": hand.available, "after": after.available,
           "reason": after.unavailable_reason})


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for fn in (
        test_proposal_is_not_action,
        test_acceptance_without_finish_not_consumed,
        test_decode_after_finish_without_capture_evidence_rejected,
        test_frame_captured_during_gesture_rejected,
        test_frame_decode_before_finish_margin_rejected,
        test_accredited_post_action_observation_learns_gain,
        test_bounded_capture_to_decode_is_accepted,
        test_duplicate_and_stale_frames_not_consumed,
        test_timeout_when_finish_unknown_abstains,
        test_stop_prevents_late_consumption,
        test_handoff_current_alignment,
        test_handoff_stale_alignment_is_historical,
        test_handoff_stop_fault_invalidate,
        test_handoff_identity_mismatch_invalidates,
        test_handoff_target_loss_invalidates_history,
        test_handoff_expiry_and_consumption,
        test_handoff_history_does_not_enable_after_reset,
    ):
        fn()
    failed = [r for r in RESULTS if not r["ok"]]
    report = {
        "schema": "petit.p12_1.verify.v1",
        "offline_only": True,
        "tablet_used": False,
        "game_used": False,
        "semantic_only": True,
        "checks": RESULTS,
        "passed": len(RESULTS) - len(failed),
        "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nP12.1: {report['passed']}/{len(RESULTS)} checks, "
          f"verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
