#!/usr/bin/env python3
"""P12 focused offline verification (no tablet, no game, no real touch).

Sections:

1. camera-motion estimation on controlled transformations of a real frame;
2. tracker integration: camera pan is not charged to the fish;
3. orientation controller: bounded incremental loop, alignment, loss,
   abstention, repeated/expired observations, STOP;
4. P14 contract distinctions.

Synthetic and controlled images only prove the mathematics of the controller.
They do not prove that Petit Planet rotates the camera in response to a drag.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.orientation import (CameraMotionConfig, CameraMotionEstimate,  # noqa: E402
                               DragStatus, MotionStatus, OrientationAction,
                               OrientationConfig, OrientationController,
                               OrientationState, VirtualDragActuator,
                               VirtualDragConfig, estimate_camera_motion,
                               shift_frame)
from petit.perception import (Detection, DetectionValidity, FishPerception,  # noqa: E402
                              FixtureDetector, FrameIdentity, PerceptionConfig)
from petit.perception.tracker import FishTracker  # noqa: E402
from petit.perception.types import CameraMotionHint, FishClass  # noqa: E402

OUT = ROOT / "artifacts" / "p12"
REPORT = OUT / "p12_verify_report.json"
FRAME = ROOT / "artifacts" / "p11" / "replay_manual2" / "frames" / "source_00000.jpg"
_RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    _RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


# ---------------------------------------------------------------------------
# Motion estimation
# ---------------------------------------------------------------------------
def _base_frame() -> np.ndarray:
    import cv2
    img = cv2.imread(str(FRAME))
    if img is None:
        rs = np.random.RandomState(7)
        img = (rs.rand(480, 768, 3) * 255).astype(np.uint8)
    return img


def _plain_cfg(**kwargs) -> CameraMotionConfig:
    base = dict(exclusion_norm=(), fish_exclusion_margin_norm=0.0,
                reticle_exclusion_norm=0.0, min_features=15, min_inliers=10)
    base.update(kwargs)
    return CameraMotionConfig(**base)


def test_motion_known_shift() -> None:
    img = _base_frame()
    shifted = shift_frame(img, 0.030, -0.020)
    est = estimate_camera_motion(img, shifted, frame_from="a", frame_to="b",
                                 config=_plain_cfg())
    check("p12_motion_recovers_known_shift",
          est.valid and abs(est.dx_norm - 0.030) < 0.006
          and abs(est.dy_norm + 0.020) < 0.006,
          {"dx": round(est.dx_norm, 5), "dy": round(est.dy_norm, 5),
           "inliers": est.n_inliers, "rmse": round(est.rmse_norm, 6)})


def test_motion_static() -> None:
    img = _base_frame()
    est = estimate_camera_motion(img, img.copy(), config=_plain_cfg())
    check("p12_motion_static_is_zero",
          est.valid and abs(est.dx_norm) < 0.002
          and abs(est.dy_norm) < 0.002,
          {"dx": round(est.dx_norm, 6), "dy": round(est.dy_norm, 6),
           "status": est.status.value})


def test_motion_featureless() -> None:
    img = np.full((240, 320, 3), 127, np.uint8)
    est = estimate_camera_motion(img, img.copy(), config=_plain_cfg())
    check("p12_motion_featureless_abstains",
          est.valid is False and est.status is MotionStatus.UNKNOWN
          and est.dx_norm == 0.0 and est.dy_norm == 0.0,
          {"status": est.status.value, "reason": est.reason})


def test_motion_fish_excluded() -> None:
    import cv2
    rs = np.random.RandomState(3)
    base = (rs.rand(300, 400, 3) * 255).astype(np.uint8)
    # A textured bright patch (the "fish") moves, background is static.
    patch = (rs.rand(60, 80, 3) * 255).astype(np.uint8)
    prev = base.copy()
    curr = base.copy()
    prev[100:160, 80:160] = patch
    curr[100:160, 200:280] = patch
    est = estimate_camera_motion(
        prev, curr, fish_bboxes_norm=((0.20, 0.33, 0.40, 0.53),
                                       (0.50, 0.33, 0.70, 0.53)),
        config=_plain_cfg(fish_exclusion_margin_norm=0.01))
    check("p12_motion_excludes_moving_fish",
          (est.valid and abs(est.dx_norm) < 0.006
           and abs(est.dy_norm) < 0.006)
          or not est.valid,
          {"dx": round(est.dx_norm, 5), "dy": round(est.dy_norm, 5),
           "status": est.status.value, "reason": est.reason})


def test_motion_rotation_abstains() -> None:
    import cv2
    img = _base_frame()
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), 6.0, 1.12)
    warped = cv2.warpAffine(img, matrix, (w, h))
    est = estimate_camera_motion(img, warped, config=_plain_cfg())
    check("p12_motion_non_translational_abstains",
          (not est.valid)
          and est.reason in ("non_translational_global_motion",
                             "similarity_rejected_translation_fallback",
                             "no_robust_model"),
          {"status": est.status.value, "reason": est.reason,
           "rotation": round(est.rotation_rad, 4),
           "scale": round(est.scale, 4)})


def test_motion_hud_excluded() -> None:
    rs = np.random.RandomState(4)
    base = (rs.rand(300, 400, 3) * 255).astype(np.uint8)
    prev, curr = base.copy(), base.copy()
    pattern = (rs.rand(20, 60, 3) * 255).astype(np.uint8)
    prev[10:30, 20:80] = pattern
    curr[10:30, 250:310] = pattern
    est = estimate_camera_motion(
        prev, curr, config=CameraMotionConfig(
            exclusion_norm=((0.0, 0.0, 1.0, 0.14),),
            fish_exclusion_margin_norm=0.0, reticle_exclusion_norm=0.0,
            min_features=15, min_inliers=10))
    check("p12_motion_ignores_excluded_hud_motion",
          (est.valid and abs(est.dx_norm) < 0.006)
          or not est.valid,
          {"dx": round(est.dx_norm, 5), "status": est.status.value})


# ---------------------------------------------------------------------------
# Tracker integration
# ---------------------------------------------------------------------------
def _ident(frame_id: str, seq: int, t: float, session: str = "s"):
    return FrameIdentity.replay_frame(
        frame_id=frame_id, seq=seq, decode_mono=t, width=1024, height=640,
        session_id=session, geometry_id="g", epoch_id="e")


def _det(identity, center: tuple[float, float], *, observed: float | None = None
         ) -> Detection:
    w, h = 0.06, 0.07
    bbox = (center[0] - w / 2, center[1] - h / 2,
            center[0] + w / 2, center[1] + h / 2)
    return Detection(
        detection_id=f"d:{identity.frame_id}", frame=identity,
        observed_mono=(identity.decode_mono if observed is None else observed),
        bbox_norm=bbox, center_norm=center, aim_point_norm=center,
        confidence=0.9, fish_class=FishClass.FISH,
        validity=DetectionValidity.VALID, source="test")


def test_tracker_camera_compensation() -> None:
    tr = FishTracker()
    i0 = _ident("t0", 0, 1000.0)
    tr.update(i0, [_det(i0, (0.50, 0.50))], now_mono=1000.0)
    # The camera pans +0.10; a static fish appears at +0.10.
    i1 = _ident("t1", 1, 1000.2)
    hint = CameraMotionHint(dx_norm=0.10, dy_norm=0.0, quality=0.9,
                            status="valid", model="similarity")
    upd = tr.update(i1, [_det(i1, (0.60, 0.50))], now_mono=1000.2,
                    motion=hint)
    trk = upd.tracks[0]
    check("p12_tracker_compensates_camera_pan",
          len(upd.tracks) == 1
          and abs(trk.velocity_norm_s[0]) < 0.05
          and trk.velocity_comparable is True,
          {"vx": round(trk.velocity_norm_s[0], 5),
           "tracks": len(upd.tracks)})
    # Without compensation the same apparent move would be charged to the fish.
    tr2 = FishTracker()
    tr2.update(i0, [_det(i0, (0.50, 0.50))], now_mono=1000.0)
    upd2 = tr2.update(i1, [_det(i1, (0.60, 0.50))], now_mono=1000.2)
    check("p12_tracker_legacy_without_motion_charges_fish",
          upd2.tracks[0].velocity_norm_s[0] > 0.15,
          {"vx": round(upd2.tracks[0].velocity_norm_s[0], 5)})
    # Unknown camera motion must suppress velocity rather than invent it.
    tr3 = FishTracker()
    tr3.update(i0, [_det(i0, (0.50, 0.50))], now_mono=1000.0)
    upd3 = tr3.update(i1, [_det(i1, (0.60, 0.50))], now_mono=1000.2,
                      motion=CameraMotionHint.unknown())
    check("p12_tracker_unknown_motion_suppresses_velocity",
          upd3.tracks[0].velocity_norm_s[0] == 0.0
          and upd3.tracks[0].velocity_comparable is False,
          {"vx": upd3.tracks[0].velocity_norm_s[0],
           "comparable": upd3.tracks[0].velocity_comparable})


def test_tracker_motion_interval_mismatch() -> None:
    tr = FishTracker()
    i0 = _ident("m0", 0, 1000.0)
    tr.update(i0, [_det(i0, (0.50, 0.50))], now_mono=1000.0)
    i1 = _ident("m1", 1, 1000.6)
    hint = CameraMotionHint(dx_norm=0.10, status="valid", quality=0.9,
                            interval_s=0.10)
    upd = tr.update(i1, [_det(i1, (0.60, 0.50))], now_mono=1000.6,
                    motion=hint)
    check("p12_tracker_rejects_motion_across_long_gap",
          upd.tracks[0].velocity_comparable is False
          and upd.tracks[0].velocity_norm_s[0] == 0.0,
          {"vx": upd.tracks[0].velocity_norm_s[0],
           "comparable": upd.tracks[0].velocity_comparable})


def test_tracker_pan_keeps_identity() -> None:
    tr = FishTracker()
    i0 = _ident("p0", 0, 1000.0)
    tr.update(i0, [_det(i0, (0.40, 0.50))], now_mono=1000.0)
    i1 = _ident("p1", 1, 1000.2)
    # 0.26 exceeds the maximum association gate without compensation.
    hint = CameraMotionHint(dx_norm=0.26, status="valid", quality=0.9)
    upd = tr.update(i1, [_det(i1, (0.66, 0.50))], now_mono=1000.2,
                    motion=hint)
    check("p12_tracker_pan_keeps_identity",
          len(upd.tracks) == 1 and upd.tracks[0].track_id == "trk-0001",
          {"tracks": [(t.track_id, t.center_norm) for t in upd.tracks]})


# ---------------------------------------------------------------------------
# Controller fixtures
# ---------------------------------------------------------------------------
class PerceptionHarness:
    def __init__(self) -> None:
        self.det = FixtureDetector({})
        self.p = FishPerception(self.det,
                                config=PerceptionConfig(live=True))
        self.width, self.height = 1024, 640
        self.img = np.zeros((self.height, self.width, 3), np.uint8)
        self.seq = 0
        self.session = "s"
        self.geometry = "1024x640"
        self.epoch = "e"

    def frame(self, position: tuple[float, float], *, t: float,
              dets: bool = True, capture_mono: float | None = None,
              capture_source: str = "simulation_clock",
              with_capture: bool = True) -> object:
        self.seq += 1
        fid = f"f{self.seq}"
        if dets:
            self.det._by_frame[fid] = [{
                "bbox_norm": (position[0] - 0.03, position[1] - 0.035,
                              position[0] + 0.03, position[1] + 0.035),
                "confidence": 0.86, "class": "fish"}]
        identity = FrameIdentity(
            frame_id=fid, seq=self.seq, session_id=self.session,
            geometry_id=self.geometry, epoch_id=self.epoch,
            decode_mono=t, width=self.width, height=self.height,
            time_valid=True, geometry_valid=True, stream_state="live",
            temporal_provenance="pts_verified", replay=False,
            capture_mono=((t if capture_mono is None else capture_mono)
                          if with_capture else None),
            capture_time_source=(capture_source if with_capture
                                 else "unknown"))
        return self.p.process(self.img, identity=identity, now_mono=t)

    def prime(self, position: tuple[float, float], *,
              t: float = 1000.0) -> object:
        self.frame(position, t=t)
        return self.frame(position, t=t + 0.1)


def motion_est(dx: float = 0.0, dy: float = 0.0, *,
               valid: bool = True, quality: float = 0.9
               ) -> CameraMotionEstimate:
    return CameraMotionEstimate(
        status=MotionStatus.VALID if valid else MotionStatus.UNKNOWN,
        dx_norm=dx if valid else 0.0, dy_norm=dy if valid else 0.0,
        quality=quality if valid else 0.0, valid=valid,
        model="similarity" if valid else "none",
        n_features=120 if valid else 0, n_inliers=80 if valid else 0,
        inlier_ratio=0.66 if valid else 0.0, reason="ok" if valid else "weak")


def test_controller_proposes_bounded_drag() -> None:
    h = PerceptionHarness()
    r = h.prime((0.62, 0.55))
    ctrl = OrientationController()
    d = ctrl.update(r, now_mono=1000.1, world_state="free_confirmed",
                    motion=motion_est())
    check("p12_controller_proposes_bounded_drag",
          d.action is OrientationAction.DRAG and d.command is not None
          and d.state is OrientationState.CORRECTION_READY
          and math.hypot(*d.command.delta_norm) <= 0.161
          and abs(d.error_norm[0] - 0.12) < 0.01
          and d.command.valid_until_mono > 1000.1,
          {"action": d.action.value, "dx": d.command.delta_norm[0]
           if d.command else None, "error": d.error_norm})
    check("p12_controller_marks_gain_unverified",
          d.calibration == "unverified" and d.gain_evidence == 0
          and d.reason == "probe_unverified_gain",
          {"calibration": d.calibration, "reason": d.reason})


def test_controller_converges() -> None:
    h = PerceptionHarness()
    pos = (0.62, 0.55)
    t = 1000.0
    r = h.prime(pos, t=t)
    ctrl = OrientationController(config=OrientationConfig(time_budget_s=10.0))
    act = VirtualDragActuator(VirtualDragConfig(gain_x=-0.85, gain_y=-0.85))
    d = ctrl.update(r, now_mono=t + 0.1, world_state="free_confirmed",
                    motion=motion_est())
    residuals = []
    actions = 0
    for i in range(1, 14):
        if d.proposes_touch:
            cmd = d.command
            sent_at = t + 0.1 + i * 0.02
            ex = act.execute(cmd, now_mono=sent_at)
            ctrl.note_action_sent(cmd, now_mono=sent_at, execution=ex)
            shift = ex.simulated_scene_shift_norm or (0.0, 0.0)
            pos = (pos[0] + shift[0], pos[1] + shift[1])
            actions += 1
            # The observation must be captured after the simulated gesture end.
            t_next = max(sent_at + 0.12, (ex.ended_mono or sent_at) + 0.05)
            r = h.frame(pos, t=t_next)
            d = ctrl.update(r, now_mono=t_next,
                            world_state="free_confirmed",
                            motion=motion_est(*shift))
        else:
            t_next = t + 0.1 + i * 0.12
            r = h.frame(pos, t=t_next)
            d = ctrl.update(r, now_mono=t_next,
                            world_state="free_confirmed", motion=motion_est())
        residuals.append(round(d.error_magnitude_norm or 0.0, 4))
        if d.state is OrientationState.ALIGNED:
            break
    check("p12_controller_closed_loop_converges",
          d.state is OrientationState.ALIGNED and actions >= 1
          and ctrl.gain_estimate[0] < 0
          and (d.alignment is not None and d.alignment.within_deadband),
          {"state": d.state.value, "actions": actions,
           "gain": [round(v, 3) for v in ctrl.gain_estimate],
           "residuals": residuals})
    hand = ctrl.handoff(now_mono=t_next)
    check("p12_controller_alignment_does_not_claim_reachability",
          hand.fish_visible is True and hand.visually_centered is True
          and hand.potentially_reachable == "unknown"
          and hand.actually_reachable == "unknown"
          and hand.reticle_aligned == "unknown",
          {"visible": hand.fish_visible,
           "centered": hand.visually_centered,
           "reachable": hand.actually_reachable})


def test_controller_alignment_requires_fresh_confirmation() -> None:
    h = PerceptionHarness()
    r = h.prime((0.505, 0.565))
    ctrl = OrientationController()
    d1 = ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    d2_id = ctrl.update(r, now_mono=1000.2, world_state="free_confirmed")
    r2 = h.frame((0.505, 0.565), t=1000.3)
    d2 = ctrl.update(r2, now_mono=1000.3, world_state="free_confirmed")
    check("p12_alignment_requires_fresh_observation",
          d1.action is OrientationAction.HOLD
          and d1.requires_new_observation is True
          and d2_id.reason == "observation_not_new"
          and d2.state is OrientationState.ALIGNED,
          {"first": d1.action.value, "repeat": d2_id.reason,
           "second": d2.state.value})


def test_controller_no_progress_abstains() -> None:
    h = PerceptionHarness()
    pos = (0.68, 0.55)
    t = 1000.0
    r = h.prime(pos, t=t)
    ctrl = OrientationController()
    act = VirtualDragActuator(VirtualDragConfig(behavior="no_effect"))
    d = ctrl.update(r, now_mono=t + 0.1, world_state="free_confirmed",
                    motion=motion_est())
    clock = t + 0.1
    for _ in range(12):
        clock += 0.12
        if d.proposes_touch:
            cmd = d.command
            ex = act.execute(cmd, now_mono=clock)
            ctrl.note_action_sent(cmd, now_mono=clock, execution=ex)
            clock = max(clock + 0.05, (ex.ended_mono or clock) + 0.05)
        r = h.frame(pos, t=clock)
        d = ctrl.update(r, now_mono=clock, world_state="free_confirmed",
                        motion=motion_est())
        if d.state is OrientationState.ABSTAINED:
            break
    check("p12_controller_no_progress_abstains",
          d.state is OrientationState.ABSTAINED
          and d.reason == "no_progress",
          {"state": d.state.value, "reason": d.reason,
           "attempts": ctrl.attempts})


def test_controller_opposite_response_abstains() -> None:
    h = PerceptionHarness()
    pos = (0.70, 0.55)
    t = 1000.0
    r = h.prime(pos, t=t)
    ctrl = OrientationController()
    act = VirtualDragActuator(VirtualDragConfig(gain_x=-0.85, gain_y=-0.85))
    d = ctrl.update(r, now_mono=t + 0.1, world_state="free_confirmed",
                    motion=motion_est())
    clock = t + 0.1
    for _ in range(14):
        clock += 0.12
        if d.proposes_touch:
            cmd = d.command
            ex = act.execute(cmd, now_mono=clock)
            ctrl.note_action_sent(cmd, now_mono=clock, execution=ex)
            opposite = (-cmd.expected_scene_shift_norm[0],
                        -cmd.expected_scene_shift_norm[1])
            clock = max(clock + 0.05, (ex.ended_mono or clock) + 0.05)
            r = h.frame(pos, t=clock)
            d = ctrl.update(r, now_mono=clock,
                            world_state="free_confirmed",
                            motion=motion_est(*opposite))
        else:
            r = h.frame(pos, t=clock)
            d = ctrl.update(r, now_mono=clock,
                            world_state="free_confirmed",
                            motion=motion_est())
        if d.state is OrientationState.ABSTAINED:
            break
    check("p12_controller_opposite_response_abstains",
          d.state is OrientationState.ABSTAINED
          and d.reason in ("opposite_camera_response", "no_progress"),
          {"state": d.state.value, "reason": d.reason,
           "attempts": ctrl.attempts})


def test_controller_acceptance_is_not_movement() -> None:
    h = PerceptionHarness()
    r = h.prime((0.60, 0.55))
    ctrl = OrientationController()
    d = ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    cmd = d.command
    at = 1000.15
    ex = VirtualDragActuator().execute(cmd, now_mono=at)
    wait = ctrl.note_action_sent(cmd, now_mono=at, execution=ex)
    attempts_after = ctrl.attempts
    repeat = ctrl.update(r, now_mono=1000.2, world_state="free_confirmed")
    check("p12_acceptance_is_not_movement_evidence",
          ex.status is DragStatus.EXECUTED
          and ex.moved_evidence is False
          and wait.action is OrientationAction.WAIT_OBSERVATION
          and wait.reason == "awaiting_new_observation"
          and repeat.reason == "observation_not_new"
          and ctrl.attempts == attempts_after == 1,
          {"execution": ex.status.value, "wait": wait.reason,
           "repeat": repeat.reason, "attempts": ctrl.attempts})


def test_controller_expired_command() -> None:
    h = PerceptionHarness()
    r = h.prime((0.60, 0.55))
    ctrl = OrientationController()
    d = ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    cmd = d.command
    late = cmd.valid_until_mono + 0.1
    out = ctrl.note_action_sent(cmd, now_mono=late)
    ex = VirtualDragActuator().execute(cmd, now_mono=late)
    check("p12_expired_command_never_creates_contact",
          out.reason == "command_expired_before_send"
          and ex.status is DragStatus.EXPIRED
          and ex.contact_state == "up",
          {"controller": out.reason, "actuator": ex.status.value,
           "contact": ex.contact_state})


def test_controller_timeout_and_stop() -> None:
    h = PerceptionHarness()
    r = h.prime((0.62, 0.55))
    ctrl = OrientationController()
    d = ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    cmd = d.command
    at = 1000.15
    ex = VirtualDragActuator().execute(cmd, now_mono=at)
    ctrl.note_action_sent(cmd, now_mono=at, execution=ex)
    late = ctrl.tick(now_mono=at + 2.0)
    check("p12_observation_timeout_abstains",
          late.state is OrientationState.ABSTAINED
          and late.reason == "observation_timeout",
          {"state": late.state.value, "reason": late.reason})
    stopped = ctrl.stop(now_mono=at + 2.1)
    after = ctrl.update(r, now_mono=at + 2.2,
                        world_state="free_confirmed")
    check("p12_stop_is_terminal",
          stopped.state is OrientationState.STOPPED
          and after.action is OrientationAction.STOP,
          {"stopped": stopped.state.value, "after": after.action.value})


def test_controller_world_state_blocks() -> None:
    h = PerceptionHarness()
    r = h.prime((0.62, 0.55))
    ctrl = OrientationController()
    d = ctrl.update(r, now_mono=1000.1, world_state="bite")
    check("p12_world_state_blocks_orientation",
          d.state is OrientationState.ABSTAINED
          and d.reason == "state_not_orientable"
          and d.command is None,
          {"state": d.state.value, "reason": d.reason})


def test_controller_loss_recovery() -> None:
    h = PerceptionHarness()
    r = h.prime((0.62, 0.55))
    ctrl = OrientationController()
    ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    missing = h.frame((0.62, 0.55), t=1000.3, dets=False)
    d1 = ctrl.update(missing, now_mono=1000.3, world_state="free_confirmed")
    late = h.frame((0.62, 0.55), t=1001.6, dets=False)
    d2 = ctrl.update(late, now_mono=1001.6, world_state="free_confirmed")
    check("p12_target_loss_recovers_then_abstains",
          d1.state is OrientationState.RECOVERING
          and d1.action is OrientationAction.WAIT_OBSERVATION
          and d2.state is OrientationState.ABSTAINED
          and (d2.reason or "").startswith("target_lost"),
          {"first": d1.state.value, "second": d2.state.value,
           "reason": d2.reason})


def test_controller_recovery_reconfirms_alignment() -> None:
    h = PerceptionHarness()
    pos = (0.505, 0.565)
    r = h.prime(pos, t=1000.0)
    ctrl = OrientationController()
    ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    r2 = h.frame(pos, t=1000.2)
    aligned = ctrl.update(r2, now_mono=1000.2, world_state="free_confirmed")
    missing = h.frame(pos, t=1000.3, dets=False)
    rec = ctrl.update(missing, now_mono=1000.3, world_state="free_confirmed")
    back = h.frame(pos, t=1000.4)
    after = ctrl.update(back, now_mono=1000.4, world_state="free_confirmed")
    check("p12_recovery_reconfirms_alignment",
          aligned.state is OrientationState.ALIGNED
          and rec.state is OrientationState.RECOVERING
          and after.state is not OrientationState.ALIGNED
          and after.action is OrientationAction.HOLD,
          {"aligned": aligned.state.value, "loss": rec.state.value,
           "after": after.state.value, "action": after.action.value})


def test_controller_identity_change_resets() -> None:
    h = PerceptionHarness()
    r = h.prime((0.62, 0.55))
    ctrl = OrientationController()
    ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    h.session = "s2"
    h.seq = 0
    n0 = h.frame((0.62, 0.55), t=1000.2)
    n1 = h.frame((0.62, 0.55), t=1000.3)
    d = ctrl.update(n1, now_mono=1000.3, world_state="free_confirmed")
    check("p12_identity_change_restarts_episode",
          d.target_id is not None and d.attempt_index == 0
          and ctrl.transitions
          and any(t["reason"] == "identity_changed"
                  for t in ctrl.transitions),
          {"state": d.state.value, "target": d.target_id,
           "attempts": d.attempt_index})


def test_p14_handoff_not_aligned() -> None:
    h = PerceptionHarness()
    r = h.prime((0.75, 0.50))
    ctrl = OrientationController()
    ctrl.update(r, now_mono=1000.1, world_state="free_confirmed")
    hand = ctrl.handoff(now_mono=1000.1)
    payload = hand.as_dict()
    required = ("fish_visible", "visually_centered",
                "potentially_reachable", "actually_reachable",
                "reticle_aligned", "observed_position_norm",
                "estimated_position_norm", "uncertainty_norm",
                "residual_error_norm", "state", "stability", "identity",
                "aim_roi_norm",
                "alignment", "abstain_reason", "calibration_pending")
    check("p12_p14_handoff_has_stable_fields",
          all(k in payload for k in required)
          and hand.visually_centered is False
          and hand.actually_reachable == "unknown"
          and hand.aim_roi_norm is not None,
          sorted(payload.keys()))
    check("p12_p14_handoff_lists_pending_calibration",
          "touch_to_scene_gain_x" in hand.calibration_pending
          and "cast_range_model" in hand.calibration_pending,
          list(hand.calibration_pending))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for fn in (test_motion_known_shift, test_motion_static,
               test_motion_featureless, test_motion_fish_excluded,
               test_motion_rotation_abstains, test_motion_hud_excluded,
               test_tracker_camera_compensation,
               test_tracker_motion_interval_mismatch,
               test_tracker_pan_keeps_identity,
               test_controller_proposes_bounded_drag,
               test_controller_converges,
               test_controller_alignment_requires_fresh_confirmation,
               test_controller_no_progress_abstains,
               test_controller_opposite_response_abstains,
               test_controller_acceptance_is_not_movement,
               test_controller_expired_command,
               test_controller_timeout_and_stop,
               test_controller_world_state_blocks,
               test_controller_loss_recovery,
               test_controller_recovery_reconfirms_alignment,
               test_controller_identity_change_resets,
               test_p14_handoff_not_aligned):
        fn()
    failed = [r for r in _RESULTS if not r["ok"]]
    report = {
        "schema": "petit.p12.verify.v1",
        "offline_only": True,
        "tablet_used": False,
        "game_used": False,
        "fixtures_are_semantic_only": True,
        "controlled_images_are_not_game_evidence": True,
        "checks": _RESULTS,
        "passed": len(_RESULTS) - len(failed),
        "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nP12 semantics: {report['passed']}/{len(_RESULTS)} checks, "
          f"verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())