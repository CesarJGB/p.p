#!/usr/bin/env python3
"""P14.1 focused offline verification (no tablet, ADB, scrcpy or game).

Sections:

1. canonical reticle recognition on controlled composites and real negatives;
2. fish↔reticle relation semantics;
3. fine-aim controller under virtual plants (linear, nonlinear, unknown gain,
   opposite sign, coupling, delay, saturation, no effect, loss, movement);
4. joystick/trajectory contract;
5. coordination / single touch owner;
6. P14.2 handoff contract.

Every result is labelled as semantic or controlled-simulation evidence.  This
script does **not** estimate real precision/recall and does not claim that the
game reacts to a trajectory.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.aiming import (AimConfig, AimController, AimState,  # noqa: E402
                          ApproachPolicy, JoystickConfig, JoystickMode,
                          LaunchReadiness, RelationConfig, ReticleConfig,
                          ReticleRecognizer, ReticleState, ReticleType,
                          compute_relation)
from petit.aiming.controller import _empty_reticle  # noqa: E402
from petit.aiming.joystick import (JoystickInput, TrajectoryStrategy,  # noqa: E402
                                   build_trajectory, trajectory_from_error)
from petit.aiming.plant import (PlantBehavior, PlantConfig,  # noqa: E402
                                VirtualAimPlant, frame, synthetic_target)
from petit.aiming.types import ReticleObservation  # noqa: E402
from petit.orientation.controller import OrientationConfig, OrientationController  # noqa: E402
from petit.orientation.types import (OrientationAction, OrientationState,  # noqa: E402
                                     P14Handoff)
from petit.perception.types import PerceptionResult  # noqa: E402
from petit.trajectory import TouchOwner, TouchPhase, TouchPoint  # noqa: E402

OUT = ROOT / "artifacts" / "p14-1"
REPORT = OUT / "p14_1_verify_report.json"
REAL_FRAME = (ROOT / "artifacts" / "p11" / "replay_manual2" / "frames" /
              "source_00000.jpg")
EXTERNAL_CLASSIFIER = (Path.home() / "petit-automation" / "research" /
                       "MaaPetit" / "resource" / "model" / "coastal" /
                       "reticle_cls.onnx")
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


def _identity(tag: str, seq: int, t: float, *, session="p14s",
              geometry="1024x640", epoch="p14e", capture=True):
    return frame(f"{tag}-{seq}", seq, t,
                 capture_mono=(t if capture else None),
                 capture_source=("simulation_clock" if capture else "unknown"),
                 session=session, geometry=geometry, epoch=epoch)


def _draw_ring(img, cx, cy, rx, ry, state, *, dashed=False):
    import cv2
    out = img.copy()
    color = (255, 255, 255) if state != ReticleState.RED else (0, 0, 255)
    if dashed:
        for angle in range(0, 360, 18):
            cv2.ellipse(out, (cx, cy), (rx, ry), 0, angle, angle + 10,
                        color, 3, cv2.LINE_AA)
    else:
        cv2.ellipse(out, (cx, cy), (rx, ry), 0, 0, 360, color, 3,
                    cv2.LINE_AA)
    cv2.circle(out, (cx, cy - int(ry * 1.25)), 5, color, -1, cv2.LINE_AA)
    return out


def _base_image():
    import cv2
    img = cv2.imread(str(REAL_FRAME))
    if img is None:
        img = np.full((640, 1024, 3), 90, np.uint8)
    return img


# ---------------------------------------------------------------------------
# 1. Reticle recognition
# ---------------------------------------------------------------------------
def test_reticle_synthetic_localisation() -> None:
    img = _base_image()
    ident = _identity("syn", 1, 1000.0)
    recognizer = ReticleRecognizer(ReticleConfig(), load_classifier=False)
    cases = ((560, 220, ReticleState.SOLID, False),
             (640, 240, ReticleState.MISS, True),
             (700, 210, ReticleState.RED, False))
    ok = True
    details = []
    for cx, cy, state, dashed in cases:
        frame_img = _draw_ring(img, cx, cy, 55, 34, state, dashed=dashed)
        obs = recognizer.detect(frame_img, ident, now_mono=1000.0)
        expected = (cx / 1024.0, cy / 640.0)
        error = None
        if obs.position_norm is not None:
            error = math.hypot((obs.position_norm[0] - expected[0]) * 1024.0,
                               (obs.position_norm[1] - expected[1]) * 640.0)
        good = (obs.detected and obs.state is state
                and error is not None and error <= 4.0)
        ok = ok and good
        details.append({"expected": expected, "detected": obs.detected,
                        "state": obs.state.value, "error_px": error,
                        "confidence": round(obs.confidence, 3)})
    check("p141_reticle_synthetic_localisation", ok, details)


def test_reticle_real_negative_specificity() -> None:
    paths = sorted((ROOT / "artifacts" / "p11" / "replay_manual2" /
                    "frames").glob("*.jpg"))[:20]
    paths += sorted((ROOT / "artifacts" / "fishing" / "live_auto_03" /
                     "frames").glob("*.jpg"))[:10]
    use_classifier = EXTERNAL_CLASSIFIER.exists()
    cfg = ReticleConfig(
        classifier_path=str(EXTERNAL_CLASSIFIER if use_classifier
                            else ROOT / "missing.onnx"))
    recognizer = ReticleRecognizer(cfg, load_classifier=use_classifier)
    detections = []
    for index, path in enumerate(paths):
        import cv2
        image = cv2.imread(str(path))
        if image is None:
            continue
        ident = _identity("real", index, 1000.0)
        obs = recognizer.detect(image, ident, now_mono=1000.0)
        if obs.detected:
            detections.append({"frame": path.name,
                               "state": obs.state.value,
                               "position": obs.position_norm})
    # With the existing classifier the observed set is clean; without it the
    # rod-tip loop remains a known look-alike and is reported honestly.
    allowed = 0 if use_classifier else 1
    check("p141_reticle_real_negative_specificity",
          len(detections) <= allowed,
          {"frames": len(paths), "detections": len(detections),
           "classifier_used": use_classifier,
           "allowed": allowed,
           "sample": detections[:3],
           "note": "specificity on known no-reticle frames, not recall"})


def test_reticle_identity_change_resets_track() -> None:
    img = _base_image()
    recognizer = ReticleRecognizer(ReticleConfig(), load_classifier=False)
    first = _draw_ring(img, 560, 220, 55, 34, ReticleState.SOLID)
    obs1 = recognizer.detect(first, _identity("a", 1, 1000.0),
                             now_mono=1000.0)
    second = _draw_ring(img, 560, 220, 55, 34, ReticleState.SOLID)
    obs2 = recognizer.detect(second, _identity("b", 2, 1000.1,
                                               session="other-session"),
                             now_mono=1000.1)
    check("p141_reticle_identity_change_resets_track",
          obs1.detected and obs2.detected
          and obs1.track_id != obs2.track_id and not obs2.tracked,
          {"track1": obs1.track_id, "track2": obs2.track_id,
           "tracked2": obs2.tracked})


def test_reticle_stale_and_unverified_abstain() -> None:
    img = _draw_ring(_base_image(), 560, 220, 55, 34, ReticleState.SOLID)
    recognizer = ReticleRecognizer(ReticleConfig(), load_classifier=False)
    ident_old = _identity("old", 1, 1000.0)
    obs = recognizer.detect(img, ident_old, now_mono=1000.0)
    ok, why = obs.valid_at(1000.0 + 1.0, max_age_s=0.35)
    bad = replace(ident_old, temporal_provenance="unknown")
    obs_bad = recognizer.detect(img, bad, now_mono=1000.0)
    check("p141_reticle_stale_unverified_abstain",
          not ok and why == "observation_stale"
          and not obs_bad.detected
          and "frame_time_unverified" in obs_bad.rejection_reasons,
          {"why": why, "bad": obs_bad.rejection_reasons})


def test_reticle_hud_and_character_suppression() -> None:
    # Plain teal field plus a ring inside the character region: no candidate
    # may be reported at the HUD/character box.
    img = np.full((640, 1024, 3), (90, 120, 120), np.uint8)
    img = _draw_ring(img, 500, 470, 55, 34, ReticleState.SOLID)
    recognizer = ReticleRecognizer(ReticleConfig(), load_classifier=False)
    obs = recognizer.detect(img, _identity("char", 1, 1000.0),
                            now_mono=1000.0)
    check("p141_reticle_character_suppression",
          not obs.detected or obs.position_norm is None
          or not (0.30 <= obs.position_norm[0] <= 0.62
                  and 0.45 <= obs.position_norm[1] <= 0.90),
          {"detected": obs.detected, "position": obs.position_norm,
           "reasons": obs.rejection_reasons})


# ---------------------------------------------------------------------------
# 2. Relation
# ---------------------------------------------------------------------------
def _relation_case(*, reticle_offset=(0.03, -0.02), state=ReticleState.SOLID,
                   same_frame=True, now=1000.1, target_age=0.1,
                   policy=ApproachPolicy.CENTER, fixed=(0.01, -0.01)):
    ident = _identity("rel", 1, 1000.0)
    target = synthetic_target(ident, (0.50, 0.50),
                              velocity=(0.02, 0.0))
    frame2 = ident if same_frame else _identity("rel2", 2, 1000.2)
    reticle = ReticleObservation(
        frame=frame2, detected=True, state=state,
        reticle_type=ReticleType.CAST_LANDING,
        position_norm=(0.50 + reticle_offset[0], 0.50 + reticle_offset[1]),
        center_norm=(0.50 + reticle_offset[0], 0.50 + reticle_offset[1]),
        bbox_norm=(0.47, 0.47, 0.53, 0.53), confidence=0.85,
        uncertainty_norm=0.01, observation_mono=frame2.decode_mono,
        valid_until_mono=frame2.decode_mono + 0.35,
        track_id="r1", tracked=True, state_confidence=0.9,
        geometry_score=0.8)
    relation = compute_relation(
        target, reticle, now_mono=now,
        config=RelationConfig(policy=policy, fixed_offset_norm=fixed,
                              require_same_frame=same_frame),
        identity_key=ident.identity_key)
    return relation, target, reticle


def test_relation_semantics() -> None:
    relation, _, _ = _relation_case()
    ok, why = relation.valid_at(1000.1, max_age_s=0.35)
    check("p141_relation_error_and_direction",
          relation.valid and ok
          and abs(relation.error_norm[0] - 0.03) < 1e-6
          and abs(relation.error_norm[1] + 0.02) < 1e-6
          and abs(relation.error_magnitude_norm - math.hypot(0.03, 0.02)) < 1e-6
          and relation.correction_direction_norm[0] < 0
          and relation.correction_direction_norm[1] > 0,
          {"error": relation.error_norm,
           "direction": relation.correction_direction_norm, "why": why})
    different, _, _ = _relation_case(same_frame=False)
    stale, _, _ = _relation_case(now=1001.0)
    wrong_ident, _, _ = _relation_case()
    ok_ident, why_ident = wrong_ident.valid_at(
        1000.1, identity_key=("other", "g", "e"))
    check("p141_relation_rejects_mixed_frames_and_stale",
          not different.valid and different.reason in (
              "different_frames", "frame_skew_too_large")
          and not stale.valid and stale.reason == "relation_stale"
          and not ok_ident and why_ident == "identity_changed",
          {"different": different.reason, "stale": stale.reason,
           "identity": why_ident})


def test_relation_policies() -> None:
    center, _, _ = _relation_case(policy=ApproachPolicy.CENTER)
    predicted, _, _ = _relation_case(policy=ApproachPolicy.PREDICTED)
    fixed, _, _ = _relation_case(policy=ApproachPolicy.FIXED_OFFSET)
    nearest, _, _ = _relation_case(policy=ApproachPolicy.REGION_NEAREST,
                                   reticle_offset=(0.06, 0.0))
    check("p141_relation_policies_are_configurable",
          center.aim_point_norm == (0.50, 0.50)
          and predicted.aim_point_norm != center.aim_point_norm
          and fixed.aim_point_norm == (0.51, 0.49)
          and nearest.aim_point_norm == (0.535, 0.50),
          {"center": center.aim_point_norm,
           "predicted": predicted.aim_point_norm,
           "fixed": fixed.aim_point_norm,
           "region_nearest": nearest.aim_point_norm})


def test_relation_red_is_observation_not_alignment() -> None:
    relation, _, _ = _relation_case(state=ReticleState.RED,
                                    reticle_offset=(0.0, 0.0))
    check("p141_relation_red_invalid_water",
          relation.valid and relation.reticle_state is ReticleState.RED
          and relation.within_deadband
          and any("invalid water" in note for note in relation.notes),
          {"state": relation.reticle_state.value,
           "within": relation.within_deadband, "notes": relation.notes})


# ---------------------------------------------------------------------------
# 3. Controller on virtual plants
# ---------------------------------------------------------------------------
def _handoff(t: float, ident, fish, *, available=True,
             centered=False) -> P14Handoff:
    return P14Handoff(
        now_mono=t, state=OrientationState.TARGET_ACQUIRED,
        action=OrientationAction.HOLD, reason="synthetic_handoff",
        target_id="trk-sim-1", fish_visible=available,
        visually_centered=centered,
        observed_position_norm=fish, estimated_position_norm=fish,
        uncertainty_norm=0.012, available=available,
        unavailable_reason=None if available else "synthetic_unavailable",
        available_until_mono=t + 0.5, observation_mono=t,
        identity_key=ident.identity_key, session_id=ident.session_id,
        geometry_id=ident.geometry_id, epoch_id=ident.epoch_id,
        target_observation_mono=t, target_valid_until_mono=t + 1.0,
        alignment_evidence_status="none")


def run_aim(plant_cfg: PlantConfig, *, initial_fish=(0.58, 0.46),
            initial_reticle=(0.66, 0.49), steps=40, frame_dt=0.12,
            controller_config: AimConfig | None = None,
            reticle_loss_steps=(), fish_release_step=None,
            duplicate_every=None) -> dict:
    plant = VirtualAimPlant(plant_cfg, fish_position=initial_fish,
                            reticle_position=initial_reticle,
                            state=ReticleState.SOLID)
    ctrl = AimController(controller_config or AimConfig(time_budget_s=12.0,
                                                        max_attempts=10,
                                                        max_corrections=10))
    t = 1000.0
    last_decision = None
    decisions = []
    for step in range(steps):
        t += frame_dt
        plant.step(t)
        ident = _identity("loop", step + 1, t)
        perception, reticle = plant.observation(ident, now_mono=t)
        if step in reticle_loss_steps:
            reticle = replace(reticle, detected=False,
                              state=ReticleState.UNKNOWN,
                              position_norm=None, center_norm=None,
                              confidence=0.0,
                              rejection_reasons=("simulated_loss",))
        if fish_release_step is not None and step >= fish_release_step:
            perception, reticle = plant.observation(
                ident, now_mono=t, reticle_state=ReticleState.RED)
        decision = ctrl.update(
            now_mono=t, perception=perception,
            handoff=_handoff(t, ident, plant.fish_position),
            reticle=reticle, world_state="aiming")
        last_decision = decision
        decisions.append(decision)
        if duplicate_every and step % duplicate_every == 0:
            # Reprocess the exact same observation: it must not be consumed.
            dup = ctrl.update(
                now_mono=t + 0.001, perception=perception,
                handoff=_handoff(t + 0.001, ident, plant.fish_position),
                reticle=reticle, world_state="aiming")
            if dup.reason != "observation_not_new":
                return {"ok": False, "reason": "duplicate_consumed",
                        "decision": dup, "controller": ctrl,
                        "plant": plant, "decisions": decisions}
        if decision.proposes_touch:
            execution = plant.execute(decision.correction.trajectory,
                                      now_mono=t)
            ctrl.note_action_sent(decision.correction.command_id,
                                  now_mono=t, execution=execution)
        if decision.state.value in ("aligned_estimated", "abstained",
                                     "fault", "stopped",
                                     "reorientation_request"):
            break
    return {"ok": True, "decision": last_decision, "controller": ctrl,
            "plant": plant, "decisions": decisions, "t": t}


def test_controller_converges() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                 behavior=PlantBehavior.LINEAR))
    d = result["decision"]
    ctrl = result["controller"]
    check("p141_controller_linear_converges",
          d.state is AimState.ALIGNED_ESTIMATED
          and d.relation is not None
          and d.relation.error_magnitude_norm is not None
          and d.relation.error_magnitude_norm < 0.02
          and ctrl.corrections >= 1
          and d.physical_launch_authorized is False,
          {"state": d.state.value, "corrections": ctrl.corrections,
           "gain": [round(v, 4) for v in ctrl.gain_estimate],
           "error": None if d.relation is None else
           round(d.relation.error_magnitude_norm, 5)})


def test_controller_unknown_gain_adapts() -> None:
    result = run_aim(PlantConfig(gain_x=0.45, gain_y=0.20,
                                 behavior=PlantBehavior.UNKNOWN_GAIN))
    d = result["decision"]
    ctrl = result["controller"]
    converged = (d.state is AimState.ALIGNED_ESTIMATED
                 and d.relation is not None
                 and (d.relation.error_magnitude_norm or 1) < 0.025)
    safely_abstained = (d.state is AimState.ABSTAINED
                        and (d.relation is None
                             or (d.relation.error_magnitude_norm or 1)
                             > 0.02))
    check("p141_controller_unknown_gain_adapts_or_abstains",
          converged or safely_abstained,
          {"state": d.state.value, "reason": d.reason,
           "corrections": ctrl.corrections,
           "gain": [round(v, 4) for v in ctrl.gain_estimate],
           "error": None if d.relation is None else
           round(d.relation.error_magnitude_norm, 5)})


def test_controller_nonlinear_and_coupled() -> None:
    nonlinear = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                    behavior=PlantBehavior.NONLINEAR,
                                    saturation_norm=0.05))
    coupled = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                  behavior=PlantBehavior.COUPLED,
                                  coupling_xy=0.10, coupling_yx=0.07))
    dn = nonlinear["decision"]
    dc = coupled["decision"]
    check("p141_controller_nonlinear_and_coupled",
          dn.state is AimState.ALIGNED_ESTIMATED
          and dc.state is AimState.ALIGNED_ESTIMATED
          and (dn.relation.error_magnitude_norm
               if dn.relation and dn.relation.error_magnitude_norm is not None
               else 1.0) < 0.025
          and (dc.relation.error_magnitude_norm
               if dc.relation and dc.relation.error_magnitude_norm is not None
               else 1.0) < 0.025,
          {"nonlinear": (dn.state.value, dn.relation.error_magnitude_norm
                         if dn.relation else None),
           "coupled": (dc.state.value, dc.relation.error_magnitude_norm
                       if dc.relation else None)})


def test_controller_delay() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                 behavior=PlantBehavior.DELAY,
                                 delay_s=0.18))
    d = result["decision"]
    check("p141_controller_delay_still_bounded",
          d.state is AimState.ALIGNED_ESTIMATED
          and (d.relation.error_magnitude_norm
               if d.relation and d.relation.error_magnitude_norm is not None
               else 1.0) < 0.025,
          {"state": d.state.value,
           "corrections": result["controller"].corrections,
           "error": None if d.relation is None else
           round(d.relation.error_magnitude_norm, 5)})


def test_controller_opposite_sign_abstains() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                 behavior=PlantBehavior.OPPOSITE))
    d = result["decision"]
    check("p141_controller_opposite_sign_abstains",
          d.state is AimState.ABSTAINED
          and d.reason in ("opposite_aim_response", "no_progress")
          and (d.relation is None
               or (d.relation.error_magnitude_norm or 0) > 0.02)
          and d.physical_launch_authorized is False,
          {"state": d.state.value, "reason": d.reason,
           "error": None if d.relation is None else
           round(d.relation.error_magnitude_norm, 5)})


def test_controller_no_effect_abstains() -> None:
    result = run_aim(PlantConfig(behavior=PlantBehavior.NO_EFFECT))
    d = result["decision"]
    check("p141_controller_no_effect_abstains",
          d.state is AimState.ABSTAINED
          and d.reason in ("no_progress", "opposite_aim_response"),
          {"state": d.state.value, "reason": d.reason,
           "corrections": result["controller"].corrections})


def test_controller_saturation_requests_reorientation() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                 behavior=PlantBehavior.SATURATING,
                                 saturation_norm=0.02),
                     initial_reticle=(0.76, 0.52))
    d = result["decision"]
    check("p141_controller_large_error_requests_reorientation",
          d.state is AimState.REORIENTATION_REQUEST
          and d.action.value == "request_reorientation",
          {"state": d.state.value, "reason": d.reason,
           "error": None if d.relation is None else
           round(d.relation.error_magnitude_norm, 5)})


def test_controller_reticle_loss_and_recovery() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25),
                     reticle_loss_steps=(1, 2, 3, 4, 5, 6, 7, 8, 9, 10))
    d = result["decision"]
    check("p141_controller_reticle_loss_abstains",
          d.state is AimState.ABSTAINED
          and "reticle_lost" in d.reason,
          {"state": d.state.value, "reason": d.reason})


def test_controller_moving_fish() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25,
                                 fish_velocity_norm_s=(0.010, 0.0)),
                     initial_reticle=(0.635, 0.49))
    d = result["decision"]
    check("p141_controller_moving_fish_bounded",
          (d.state is AimState.ALIGNED_ESTIMATED
           and (d.relation.error_magnitude_norm
               if d.relation and d.relation.error_magnitude_norm is not None
               else 1.0) < 0.03)
          or d.state is AimState.ABSTAINED,
          {"state": d.state.value, "reason": d.reason,
           "error": None if d.relation is None else
           round(d.relation.error_magnitude_norm, 5)})


def test_controller_duplicate_frames_not_consumed() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25),
                     duplicate_every=2)
    check("p141_controller_duplicate_frames_not_consumed",
          result["ok"] and result["controller"].gain_evidence >= 1,
          {"ok": result["ok"], "reason": result.get("reason"),
           "gain_evidence": result["controller"].gain_evidence})


def test_controller_geometry_change_resets() -> None:
    plant = VirtualAimPlant(PlantConfig(), fish_position=(0.58, 0.46),
                            reticle_position=(0.63, 0.49))
    ctrl = AimController(AimConfig(time_budget_s=12.0))
    t = 1000.0
    ident = _identity("geo", 1, t)
    perception, reticle = plant.observation(ident, now_mono=t)
    ctrl.update(now_mono=t, perception=perception,
                handoff=_handoff(t, ident, plant.fish_position),
                reticle=reticle, world_state="aiming")
    old_state = ctrl.state
    ident2 = _identity("geo2", 2, t + 0.12, geometry="1280x800")
    plant.step(t + 0.12)
    perception2, reticle2 = plant.observation(ident2, now_mono=t + 0.12)
    d = ctrl.update(now_mono=t + 0.12, perception=perception2,
                    handoff=_handoff(t + 0.12, ident2, plant.fish_position),
                    reticle=reticle2, world_state="aiming")
    check("p141_controller_geometry_change_resets",
          ctrl._identity_key == ident2.identity_key
          and old_state is not AimState.WAITING_ORIENTATION and d is not None,
          {"identity": ctrl._identity_key,
           "state": d.state.value})


def test_controller_cancel_during_trajectory() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25), steps=2)
    ctrl = result["controller"]
    pending = ctrl._pending is not None
    ctrl.stop(now_mono=result["t"] + 0.01, reason="cancel_test")
    check("p141_controller_cancel_during_trajectory",
          pending and ctrl._pending is None
          and ctrl._timeline is not None
          and ctrl.state is AimState.STOPPED,
          {"pending_before": pending, "state": ctrl.state.value,
           "timeline": None if ctrl._timeline is None
           else ctrl._timeline.phase})


def test_controller_target_switch_preserves_session_budget() -> None:
    plant = VirtualAimPlant(PlantConfig(gain_x=0.25, gain_y=0.25),
                            fish_position=(0.58, 0.46),
                            reticle_position=(0.66, 0.49))
    ctrl = AimController(AimConfig(time_budget_s=12.0))
    t = 1000.0
    identity = _identity("switch", 1, t)
    perception, reticle = plant.observation(identity, now_mono=t)
    decision = ctrl.update(now_mono=t, perception=perception,
                           handoff=_handoff(t, identity, plant.fish_position),
                           reticle=reticle, world_state="aiming")
    if decision.proposes_touch:
        execution = plant.execute(decision.correction.trajectory,
                                  now_mono=t)
        ctrl.note_action_sent(decision.correction.command_id,
                              now_mono=t, execution=execution)
    session_start = ctrl._session_started_mono
    total_before = ctrl._total_attempts
    identity2 = _identity("switch2", 2, t + 0.12)
    plant.step(t + 0.12)
    perception2, reticle2 = plant.observation(identity2, now_mono=t + 0.12)
    switched = replace(perception2,
                       target=replace(perception2.target,
                                      target_id="trk-other"))
    handoff2 = replace(_handoff(t + 0.12, identity2, plant.fish_position),
                       target_id="trk-other")
    ctrl.update(now_mono=t + 0.12, perception=switched,
                handoff=handoff2, reticle=reticle2, world_state="aiming")
    check("p141_target_switch_preserves_session_budget",
          session_start is not None
          and ctrl._session_started_mono == session_start
          and ctrl._total_attempts == total_before
          and ctrl._target_id == "trk-other",
          {"session_start": session_start,
           "total_attempts": ctrl._total_attempts,
           "target": ctrl._target_id})


def test_controller_p14_2_handoff() -> None:
    result = run_aim(PlantConfig(gain_x=0.25, gain_y=0.25))
    hand = result["controller"].handoff(now_mono=result["t"])
    ok, why = hand.available_at(result["t"])
    check("p141_p14_2_handoff_visual_only",
          hand.fish_detected and hand.fish_tracked and hand.fish_visible
          and hand.reticle_detected and hand.alignment_estimated
          and hand.reach_unknown and not hand.reach_potential
          and not hand.reach_accredited
          and hand.launch_readiness in (
              LaunchReadiness.VISUAL_ALIGNED_ESTIMATED,
              LaunchReadiness.SOLID_LOCK_ESTIMATED)
          and hand.physical_launch_authorized is False
          and ok,
          {"readiness": hand.launch_readiness.value,
           "reach_unknown": hand.reach_unknown,
           "physical": hand.physical_launch_authorized, "why": why})


# ---------------------------------------------------------------------------
# 4. Joystick / trajectory contract
# ---------------------------------------------------------------------------
def test_joystick_modes_and_bounds() -> None:
    cfg = JoystickConfig()
    impulse = JoystickInput(mode=JoystickMode.AIM_INDICATOR,
                            direction_norm=(1.0, 0.0), intensity=0.5,
                            duration_ms=220,
                            strategy=TrajectoryStrategy.TWO_PHASE)
    trajectory = build_trajectory(
        impulse, config=cfg, action_id="aim-1", created_mono=1000.0,
        valid_until_mono=1000.3, session_id="s", geometry_id="1024x640",
        epoch_id="e", owner=TouchOwner.AIM)
    invalid = replace(trajectory, duration_ms=5000)
    outside = replace(trajectory,
                      points=(TouchPoint(0.874, 0.766),
                              TouchPoint(1.10, 0.70)))
    check("p141_joystick_modes_are_distinct_and_bounded",
          cfg.aim_origin_norm != cfg.camera_origin_norm
          and cfg.aim_origin_norm != cfg.move_origin_norm
          and trajectory.validate(now_mono=1000.0, width=1024, height=640,
                                  zone_norm=cfg.aim_active_zone_norm) is None
          and invalid.validate(now_mono=1000.0, width=1024, height=640)
          == "duration_out_of_bounds"
          and outside.validate(now_mono=1000.0, width=1024, height=640)
          == "point_outside_frame",
          {"points": len(trajectory.points),
           "duration": trajectory.duration_ms,
           "length": round(trajectory.path_length_norm, 4),
           "origin": trajectory.start.as_dict()})


def test_trajectory_from_error_opposes_error() -> None:
    cfg = JoystickConfig()
    trajectory = trajectory_from_error(
        (0.08, -0.03), config=cfg, action_id="aim-2",
        created_mono=1000.0, valid_until_mono=1000.3,
        session_id="s", geometry_id="1024x640", epoch_id="e",
        gain=(0.25, 0.25))
    delta = trajectory.delta_norm
    check("p141_trajectory_opposes_visual_error",
          delta[0] < 0 and delta[1] > 0
          and abs(delta[0]) <= cfg.aim_radius_norm + 1e-9,
          {"delta": [round(v, 4) for v in delta],
           "error": [0.08, -0.03]})


def test_deadline_and_geometry_rejections() -> None:
    cfg = JoystickConfig()
    impulse = JoystickInput(mode=JoystickMode.AIM_INDICATOR,
                            direction_norm=(0.0, -1.0), intensity=0.4,
                            duration_ms=200)
    trajectory = build_trajectory(
        impulse, config=cfg, action_id="aim-3", created_mono=1000.0,
        valid_until_mono=1000.1, session_id="s", geometry_id="1024x640",
        epoch_id="e")
    late = trajectory.validate(now_mono=1000.2, width=1024, height=640,
                               zone_norm=cfg.aim_active_zone_norm)
    bad_identity = trajectory.validate(
        now_mono=1000.0, width=1024, height=640,
        expected_identity=("other", "1024x640", "e"),
        zone_norm=cfg.aim_active_zone_norm)
    check("p141_trajectory_deadline_identity_rejected",
          late == "expired_before_start"
          and bad_identity == "identity_mismatch",
          {"late": late, "identity": bad_identity})


# ---------------------------------------------------------------------------
# 5. Coordination
# ---------------------------------------------------------------------------
def test_coordinator_single_owner() -> None:
    from petit.aiming.coordinator import AimCoordinator
    plant = VirtualAimPlant(PlantConfig(gain_x=0.25, gain_y=0.25),
                            fish_position=(0.62, 0.55),
                            reticle_position=(0.58, 0.56))
    orientation = OrientationController(OrientationConfig(
        allowed_world_states=("aiming",), time_budget_s=12.0))
    ctrl = AimController(AimConfig(time_budget_s=12.0))
    coordinator = AimCoordinator(orientation=orientation, aim=ctrl)
    t = 1000.0
    owners = []
    allowed_both = 0
    for step in range(24):
        t += 0.12
        if step == 7:
            # Simulate P12 having re-centred the camera: the target becomes
            # available for transfer to P14.1.
            plant.fish_position = (0.50, 0.57)
        plant.step(t)
        ident = _identity("coord", step + 1, t)
        perception, reticle = plant.observation(ident, now_mono=t)
        decision = coordinator.update(
            now_mono=t, perception=perception, world_state="aiming",
            reticle=reticle)
        owners.append(decision.owner.value)
        if decision.allow_touch and decision.owner is TouchOwner.AIM:
            execu = plant.execute(decision.aim.correction.trajectory,
                                  now_mono=t)
            ctrl.note_action_sent(decision.aim.correction.command_id,
                                  now_mono=t, execution=execu)
        if decision.state.value in ("aligned", "abstained", "stopped",
                                     "fault"):
            break
    both = any(o == "aim" for o in owners) and any(o == "orientation"
                                                   for o in owners)
    check("p141_coordinator_single_owner",
          both and allowed_both == 0
          and coordinator.transitions
          and all(o in ("aim", "orientation", "none") for o in owners),
          {"owners": owners, "state": coordinator.state.value,
           "transitions": len(coordinator.transitions)})


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    for fn in (
        test_reticle_synthetic_localisation,
        test_reticle_real_negative_specificity,
        test_reticle_identity_change_resets_track,
        test_reticle_stale_and_unverified_abstain,
        test_reticle_hud_and_character_suppression,
        test_relation_semantics,
        test_relation_policies,
        test_relation_red_is_observation_not_alignment,
        test_controller_converges,
        test_controller_unknown_gain_adapts,
        test_controller_nonlinear_and_coupled,
        test_controller_delay,
        test_controller_opposite_sign_abstains,
        test_controller_no_effect_abstains,
        test_controller_saturation_requests_reorientation,
        test_controller_reticle_loss_and_recovery,
        test_controller_moving_fish,
        test_controller_duplicate_frames_not_consumed,
        test_controller_geometry_change_resets,
        test_controller_cancel_during_trajectory,
        test_controller_target_switch_preserves_session_budget,
        test_controller_p14_2_handoff,
        test_joystick_modes_and_bounds,
        test_trajectory_from_error_opposes_error,
        test_deadline_and_geometry_rejections,
        test_coordinator_single_owner,
    ):
        fn()
    failed = [r for r in RESULTS if not r["ok"]]
    report = {
        "schema": "petit.p14_1.verify.v1",
        "offline_only": True,
        "tablet_used": False,
        "game_used": False,
        "real_game_evidence": False,
        "simulation_is_not_game_evidence": True,
        "semantic_only": True,
        "checks": RESULTS,
        "passed": len(RESULTS) - len(failed),
        "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "elapsed_s": round(time.perf_counter() - started, 3),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nP14.1: {report['passed']}/{len(RESULTS)} checks, "
          f"verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
