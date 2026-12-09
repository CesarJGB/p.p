#!/usr/bin/env python3
"""Generate portable P14.1 reference vectors for future Android equivalence.

The vectors are deliberately small and dependency-free where possible:

* reticle images + expected observations (for OpenCV/ONNX ports);
* relation math (float vectors);
* controller decisions for linear and opposite-sign plants;
* joystick trajectory points;
* actuator protocol expectations.

They are *reference vectors*, not game evidence.  Images are derived from an
existing real frame and have the UID masked; the reticle is a controlled
composite.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.aiming import (AimConfig, AimController, ApproachPolicy,  # noqa: E402
                          JoystickConfig, JoystickInput, JoystickMode,
                          RelationConfig, ReticleConfig, ReticleRecognizer,
                          ReticleState, TrajectoryStrategy,
                          build_trajectory, compute_relation,
                          trajectory_from_error)
from petit.aiming.plant import (PlantBehavior, PlantConfig,  # noqa: E402
                                VirtualAimPlant, frame, synthetic_target)
from petit.aiming.types import ReticleObservation, ReticleType  # noqa: E402
from petit.orientation.types import (OrientationAction,  # noqa: E402
                                     OrientationState, P14Handoff)
from petit.trajectory import TouchOwner  # noqa: E402

OUT = ROOT / "artifacts" / "p14-1" / "vectors"
IMAGES = OUT / "images"
BASE = (ROOT / "artifacts" / "p11" / "replay_manual2" / "frames" /
        "source_00000.jpg")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def mask_uid(image):
    h, w = image.shape[:2]
    out = image.copy()
    cv2.rectangle(out, (int(0.895 * w), int(0.945 * h)), (w - 1, h - 1),
                  (0, 0, 0), -1)
    return out


def draw_ring(image, cx, cy, rx, ry, state, *, dashed=False):
    out = image.copy()
    color = (255, 255, 255) if state is not ReticleState.RED else (0, 0, 255)
    if dashed:
        for angle in range(0, 360, 18):
            cv2.ellipse(out, (cx, cy), (rx, ry), 0, angle, angle + 10,
                        color, 3, cv2.LINE_AA)
    else:
        cv2.ellipse(out, (cx, cy), (rx, ry), 0, 0, 360, color, 3,
                    cv2.LINE_AA)
    cv2.circle(out, (cx, cy - int(ry * 1.25)), 5, color, -1, cv2.LINE_AA)
    return mask_uid(out)


def reticle_vectors() -> dict:
    IMAGES.mkdir(parents=True, exist_ok=True)
    base = cv2.imread(str(BASE))
    if base is None:
        raise SystemExit(f"missing base frame: {BASE}")
    recognizer = ReticleRecognizer(ReticleConfig(), load_classifier=False)
    identity = frame("vec-reticle", 1, 1000.0)
    cases = []
    for name, cx, cy, state, dashed in (
            ("solid", 560, 220, ReticleState.SOLID, False),
            ("miss", 640, 240, ReticleState.MISS, True),
            ("red", 700, 210, ReticleState.RED, False)):
        image = draw_ring(base, cx, cy, 55, 34, state, dashed=dashed)
        path = IMAGES / f"reticle_{name}.jpg"
        cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 94])
        obs = recognizer.detect(image, identity, now_mono=1000.0)
        cases.append({
            "name": name,
            "image": str(path.relative_to(OUT)),
            "image_sha256": sha256(path),
            "frame": identity.as_dict(),
            "expected": {
                "detected": True,
                "state": state.value,
                "position_norm": [cx / 1024.0, cy / 640.0],
                "position_tolerance_px": 5.0,
                "reticle_type": ReticleType.CAST_LANDING.value,
            },
            "baseline": {
                "detected": obs.detected,
                "state": obs.state.value,
                "position_norm": ([round(v, 6) for v in obs.position_norm]
                                  if obs.position_norm else None),
                "confidence": round(obs.confidence, 4),
                "uncertainty_norm": round(obs.uncertainty_norm, 6),
                "rejection_reasons": list(obs.rejection_reasons),
            },
        })
    return {
        "schema": "petit.p14_1.vectors.reticle.v1",
        "input": {"colour_order": "BGR", "normalised": True,
                  "classifier_used": False},
        "cases": cases,
        "abstention": {
            "no_reticle_frame": str(BASE.relative_to(ROOT)),
            "expected_detected": False,
        },
        "policy_digest": ReticleConfig().as_dict(),
    }


def relation_vectors() -> dict:
    identity = frame("vec-relation", 1, 1000.0)
    target = synthetic_target(identity, (0.50, 0.50), velocity=(0.02, 0.0))
    cases = []
    for policy in (ApproachPolicy.CENTER, ApproachPolicy.PREDICTED,
                   ApproachPolicy.FIXED_OFFSET, ApproachPolicy.REGION_NEAREST):
        for offset in ((0.03, -0.02), (0.0, 0.0), (0.08, 0.01)):
            reticle = ReticleObservation(
                frame=identity, detected=True, state=ReticleState.SOLID,
                reticle_type=ReticleType.CAST_LANDING,
                position_norm=(0.50 + offset[0], 0.50 + offset[1]),
                center_norm=(0.50 + offset[0], 0.50 + offset[1]),
                bbox_norm=(0.47, 0.47, 0.53, 0.53), confidence=0.85,
                uncertainty_norm=0.01, observation_mono=1000.0,
                valid_until_mono=1000.35, track_id="r1", tracked=True,
                state_confidence=0.9, geometry_score=0.8)
            config = RelationConfig(policy=policy,
                                    fixed_offset_norm=(0.01, -0.01))
            relation = compute_relation(target, reticle, now_mono=1000.1,
                                        config=config,
                                        identity_key=identity.identity_key)
            cases.append({
                "policy": policy.value,
                "reticle_offset_norm": list(offset),
                "expected": {
                    "valid": relation.valid,
                    "aim_point_norm": relation.aim_point_norm,
                    "error_norm": relation.error_norm,
                    "error_magnitude_norm": relation.error_magnitude_norm,
                    "correction_direction_norm":
                        relation.correction_direction_norm,
                    "within_deadband": relation.within_deadband,
                    "joint_uncertainty_norm": relation.joint_uncertainty_norm,
                },
            })
    return {
        "schema": "petit.p14_1.vectors.relation.v1",
        "target": target.as_dict(),
        "cases": cases,
        "abstention": {
            "different_frame": "frame_skew_too_large",
            "stale": "relation_stale",
            "identity": "identity_changed",
        },
        "policy_digest": RelationConfig().as_dict(),
    }


def _handoff(t, identity, fish):
    return P14Handoff(
        now_mono=t, state=OrientationState.TARGET_ACQUIRED,
        action=OrientationAction.HOLD, reason="vector_handoff",
        target_id="trk-sim-1", fish_visible=True, visually_centered=False,
        observed_position_norm=fish, estimated_position_norm=fish,
        uncertainty_norm=0.012, available=True,
        available_until_mono=t + 0.5, observation_mono=t,
        identity_key=identity.identity_key, session_id=identity.session_id,
        geometry_id=identity.geometry_id, epoch_id=identity.epoch_id,
        target_observation_mono=t, target_valid_until_mono=t + 1.0,
        alignment_evidence_status="none")


def controller_vectors() -> dict:
    scenarios = []
    for name, behavior in (("linear", PlantBehavior.LINEAR),
                           ("opposite", PlantBehavior.OPPOSITE)):
        plant = VirtualAimPlant(
            PlantConfig(gain_x=0.25, gain_y=0.25, behavior=behavior),
            fish_position=(0.58, 0.46), reticle_position=(0.66, 0.49),
            state=ReticleState.SOLID)
        controller = AimController(AimConfig(time_budget_s=12.0,
                                             max_attempts=10,
                                             max_corrections=10))
        t = 1000.0
        steps = []
        for index in range(20):
            t += 0.12
            plant.step(t)
            identity = frame(f"vec-ctl-{index}", index + 1, t)
            perception, reticle = plant.observation(identity, now_mono=t)
            decision = controller.update(
                now_mono=t, perception=perception,
                handoff=_handoff(t, identity, plant.fish_position),
                reticle=reticle, world_state="aiming")
            execution = None
            if decision.proposes_touch:
                execution = plant.execute(decision.correction.trajectory,
                                          now_mono=t)
                controller.note_action_sent(
                    decision.correction.command_id, now_mono=t,
                    execution=execution)
            steps.append({
                "step": index,
                "state": decision.state.value,
                "action": decision.action.value,
                "reason": decision.reason,
                "error_norm": (decision.relation.error_norm
                               if decision.relation else None),
                "gain_estimate": [round(v, 4)
                                  for v in decision.gain_estimate],
                "correction": (None if decision.correction is None else {
                    "direction_norm": [round(v, 6) for v in
                                       decision.correction.direction_norm],
                    "magnitude_norm": round(
                        decision.correction.magnitude_norm, 6),
                    "duration_ms": decision.correction.duration_ms,
                }),
                "execution": (None if execution is None else
                              str(getattr(execution.status, "value",
                                          execution.status))),
            })
            if decision.state.value in ("aligned_estimated", "abstained"):
                break
        scenarios.append({"name": name,
                          "plant": plant.config.as_dict(),
                          "steps": steps,
                          "final_state": steps[-1]["state"],
                          "final_error_norm": steps[-1]["error_norm"]})
    return {
        "schema": "petit.p14_1.vectors.controller.v1",
        "config": AimConfig(time_budget_s=12.0).as_dict(),
        "scenarios": scenarios,
        "notes": ("simulated plant; not game evidence",
                  "acceptance is not movement"),
    }


def joystick_vectors() -> dict:
    config = JoystickConfig()
    inputs = []
    for name, mode, direction, intensity, strategy in (
            ("aim_right", JoystickMode.AIM_INDICATOR, (1.0, 0.0), 0.5,
             TrajectoryStrategy.TWO_PHASE),
            ("aim_up", JoystickMode.AIM_INDICATOR, (0.0, -1.0), 0.3,
             TrajectoryStrategy.EASE_OUT),
            ("camera_left", JoystickMode.CAMERA_DRAG, (-1.0, 0.0), 0.7,
             TrajectoryStrategy.LINEAR),
            ("move_forward", JoystickMode.CHARACTER_MOVE, (0.0, -1.0), 1.0,
             TrajectoryStrategy.LINEAR),
            ("stationary", JoystickMode.STATIONARY, (0.0, 0.0), 0.0,
             TrajectoryStrategy.TWO_PHASE)):
        inp = JoystickInput(mode=mode, direction_norm=direction,
                            intensity=intensity, duration_ms=260,
                            strategy=strategy)
        trajectory = build_trajectory(
            inp, config=config, action_id=f"vec-{name}", created_mono=1000.0,
            valid_until_mono=1000.3, session_id="s", geometry_id="1024x640",
            epoch_id="e", owner=TouchOwner.AIM)
        inputs.append({
            "name": name,
            "input": inp.as_dict(),
            "expected": {
                "phase": trajectory.phase.value,
                "points_norm": [[round(p.x_norm, 6), round(p.y_norm, 6)]
                                for p in trajectory.points],
                "duration_ms": trajectory.duration_ms,
                "path_length_norm": round(trajectory.path_length_norm, 6),
                "start_norm": [round(trajectory.start.x_norm, 6),
                               round(trajectory.start.y_norm, 6)],
                "end_norm": [round(trajectory.end.x_norm, 6),
                             round(trajectory.end.y_norm, 6)],
            },
        })
    error_trajectory = trajectory_from_error(
        (0.08, -0.03), config=config, action_id="vec-error",
        created_mono=1000.0, valid_until_mono=1000.3, session_id="s",
        geometry_id="1024x640", epoch_id="e", gain=(0.25, 0.25))
    return {
        "schema": "petit.p14_1.vectors.joystick.v1",
        "config": config.as_dict(),
        "cases": inputs,
        "error_correction": {
            "error_norm": [0.08, -0.03],
            "gain": [0.25, 0.25],
            "expected_delta_norm": [round(v, 6)
                                    for v in error_trajectory.delta_norm],
            "tolerance_px": 3.0,
        },
        "rejections": {
            "duration_out_of_bounds": "duration > max_duration_ms",
            "point_outside_frame": "any point outside [0,1]",
            "expired_before_start": "now > valid_until_mono",
            "identity_mismatch": "identity_key differs",
        },
    }


def actuator_vectors() -> dict:
    return {
        "schema": "petit.p14_1.vectors.actuator.v1",
        "protocol_version": "3",
        "ready_example":
            "E04 READY <token> <max_x> <max_y> <max_pulse_ms> <pid> <sdk> "
            "3 <max_uncertainty_ms> <max_validity_lead_ms> "
            "<max_trajectory_ms> <max_points>",
        "pulse_v2_example":
            "PULSE <token> <id> <x> <y> <duration_ms> <expiry_uptime_ms> "
            "<clock_uncertainty_ms>",
        "trajectory_example":
            "TRAJECTORY <token> <id> <duration_ms> <expiry_uptime_ms> "
            "<clock_uncertainty_ms> <n> <x0> <y0> ... <xn-1> <yn-1>",
        "expected_ack_order": [
            "ACCEPTED <id> <uptime_ms> <duration_ms> <expiry_uptime_ms>",
            "DOWN <id> <down_uptime_ms> <ok> <duration_ms>",
            "MOVE <id> <uptime_ms> <x> <y> <ok>  (>=1, bounded)",
            "UP <id> <down_uptime_ms> <up_uptime_ms> <reason> <up_ok>",
        ],
        "rejections": {
            "expired": "REJECT <id> expired; no DOWN",
            "outside_geometry": "REJECT <id> point_outside_geometry",
            "point_count": "REJECT <id> invalid_point_count",
            "duration": "REJECT <id> bounds_or_duration",
            "busy": "BUSY <id>",
            "move_failure": "UP ... move_failed true; UP still attempted",
            "up_failure": "UP ... <up_ok=false>; host must report UNKNOWN",
        },
        "guarantees": [
            "single contact owner",
            "absolute start deadline checked before DOWN",
            "local MOVE/UP timing",
            "CANCEL/STOP/EOF/watchdog release",
            "no new contact while contact state is unknown",
            "PULSE v2 untouched",
        ],
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    payloads = {
        "reticle.json": reticle_vectors(),
        "relation.json": relation_vectors(),
        "controller.json": controller_vectors(),
        "joystick.json": joystick_vectors(),
        "actuator_protocol.json": actuator_vectors(),
    }
    for name, payload in payloads.items():
        (OUT / name).write_text(json.dumps(payload, indent=2,
                                           ensure_ascii=False) + "\n",
                                encoding="utf-8")
    manifest = {
        "schema": "petit.p14_1.vectors.manifest.v1",
        "offline_only": True,
        "game_evidence": False,
        "files": {name: sha256(OUT / name) for name in payloads},
        "notes": ("portable reference vectors for an Android implementation",
                  "images are controlled composites on a real masked frame",
                  "floating comparisons need tolerance; no runtime chosen"),
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                       encoding="utf-8")
    print(json.dumps({"out": str(OUT.relative_to(ROOT)),
                      "files": list(payloads) + ["manifest.json"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
