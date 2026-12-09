#!/usr/bin/env python3
"""P14.1 offline replay: reticle recognition + fine-aim closed loop.

Two explicit modes:

``controlled``
    A synthetic landing ring is composited onto an existing real water frame;
    the recogniser localises it and a virtual plant responds to each proposed
    trajectory.  This validates the mathematics and the integrated loop.  It is
    **not** evidence that the game renders or reacts to the indicator.

``recorded``
    The same real frames are shown unchanged.  No reticle is present; the
    recogniser should abstain and the controller must not fabricate alignment.

No ADB, tablet, scrcpy or game process is used.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.aiming import (AimConfig, AimController, ReticleConfig,  # noqa: E402
                          ReticleRecognizer, ReticleState)
from petit.aiming.plant import (PlantBehavior, PlantConfig,  # noqa: E402
                                VirtualAimPlant, frame)
from petit.orientation.types import (OrientationAction, OrientationState,  # noqa: E402
                                     P14Handoff)
from petit.perception.types import (DetectionBatch, DetectionContext,  # noqa: E402
                                    DetectorDescriptor, FrameStatus,
                                    PerceptionResult)

DEFAULT_SOURCE = (ROOT / "artifacts" / "p11" / "replay_manual2" / "frames" /
                  "source_00000.jpg")
DEFAULT_OUT = ROOT / "artifacts" / "p14-1"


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
    return out


def synthetic_perception(identity, fish_position, *, target_id="trk-replay"):
    from petit.perception.types import (AimTarget, Evidence, FishClass,
                                        Prediction, SelectionStatus,
                                        TrackState)
    target = AimTarget(
        target_id=target_id, fish_class=FishClass.FISH, frame=identity,
        position_norm=fish_position,
        bbox_norm=(fish_position[0] - 0.035, fish_position[1] - 0.025,
                   fish_position[0] + 0.035, fish_position[1] + 0.025),
        confidence=0.88, track_confidence=0.88,
        track_state=TrackState.CONFIRMED, track_age_s=1.0,
        observation_age_s=0.0,
        prediction=Prediction(center_norm=fish_position, horizon_s=0.25,
                              uncertainty_norm=0.012),
        velocity_norm_s=(0.0, 0.0), uncertainty_norm=0.012,
        status=SelectionStatus.SELECTED, reason="replay_synthetic",
        selection_reason="controlled_replay",
        valid_until_mono=identity.decode_mono + 1.0,
        evidence=Evidence.OBSERVED)
    batch = DetectionBatch(
        frame=identity, detections=(), rejected=(),
        descriptor=DetectorDescriptor(detector_id="synthetic-replay"),
        status=FrameStatus.OK, context=DetectionContext(source="replay"))
    return PerceptionResult(
        frame=identity, frame_status=FrameStatus.OK, batch=batch, tracks=(),
        target=target, selection_status=SelectionStatus.SELECTED,
        selection_reason="controlled_replay", abstain_reason=None,
        live=False, actionable=True,
        diagnostics={"controlled_replay": True})


def handoff(now, identity, fish):
    return P14Handoff(
        now_mono=now, state=OrientationState.TARGET_ACQUIRED,
        action=OrientationAction.HOLD, reason="replay_handoff",
        target_id="trk-replay", fish_visible=True, visually_centered=False,
        observed_position_norm=fish, estimated_position_norm=fish,
        uncertainty_norm=0.012, available=True, available_until_mono=now + 0.5,
        observation_mono=now, identity_key=identity.identity_key,
        session_id=identity.session_id, geometry_id=identity.geometry_id,
        epoch_id=identity.epoch_id, target_observation_mono=now,
        target_valid_until_mono=now + 1.0, alignment_evidence_status="none")


def annotate(image, *, identity, fish, reticle_obs, decision, trajectory=None,
             frame_index=0):
    out = image.copy()
    h, w = out.shape[:2]
    fx, fy = fish
    cv2.rectangle(out, (int((fx - 0.035) * w), int((fy - 0.025) * h)),
                  (int((fx + 0.035) * w), int((fy + 0.025) * h)),
                  (0, 255, 0), 2)
    cv2.drawMarker(out, (int(fx * w), int(fy * h)), (0, 255, 255),
                   cv2.MARKER_CROSS, 14, 2)
    if reticle_obs is not None and reticle_obs.detected:
        rx, ry = reticle_obs.position_norm
        cv2.circle(out, (int(rx * w), int(ry * h)), 6, (255, 0, 0), 2)
        if reticle_obs.bbox_norm is not None:
            x1, y1, x2, y2 = reticle_obs.bbox_norm
            cv2.rectangle(out, (int(x1 * w), int(y1 * h)),
                          (int(x2 * w), int(y2 * h)), (255, 0, 0), 1)
        relation = decision.relation if decision is not None else None
        if relation is not None and relation.error_norm is not None:
            ex, ey = relation.error_norm
            cv2.arrowedLine(out, (int(rx * w), int(ry * h)),
                            (int((rx - ex) * w), int((ry - ey) * h)),
                            (0, 0, 255), 2, tipLength=0.15)
            cv2.putText(out, f"err=({ex:+.3f},{ey:+.3f})",
                        (20, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                        (0, 0, 255), 1, cv2.LINE_AA)
    if trajectory is not None:
        points = [(int(p.x_norm * w), int(p.y_norm * h))
                  for p in trajectory.points]
        for a, b in zip(points, points[1:]):
            cv2.line(out, a, b, (0, 128, 255), 2)
        for point in points:
            cv2.circle(out, point, 2, (0, 128, 255), -1)
    state = decision.state.value if decision is not None else "none"
    reason = decision.reason if decision is not None else "none"
    cv2.putText(out, f"f{frame_index:03d} {state}", (20, 54),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1,
                cv2.LINE_AA)
    cv2.putText(out, f"{reason}", (20, 76),
                cv2.FONT_HERSHEY_SIMPLEX, 0.50, (220, 220, 220), 1,
                cv2.LINE_AA)
    if decision is not None:
        cv2.putText(out, f"gain={decision.gain_estimate[0]:+.3f} "
                         f"corr={decision.corrections_applied} "
                         f"ready={decision.launch_readiness.value}",
                    (20, 98), cv2.FONT_HERSHEY_SIMPLEX, 0.46,
                    (220, 220, 220), 1, cv2.LINE_AA)
    return out


def mask_uid(image):
    h, w = image.shape[:2]
    out = image.copy()
    cv2.rectangle(out, (int(0.895 * w), int(0.945 * h)), (w - 1, h - 1),
                  (0, 0, 0), -1)
    return out


def make_sheet(frames, out_path, *, cols=4):
    if not frames:
        return
    thumb_w, thumb_h = 320, 200
    rows = (len(frames) + cols - 1) // cols
    sheet = np.full((rows * thumb_h, cols * thumb_w, 3), 255, np.uint8)
    for index, image in enumerate(frames):
        r, c = divmod(index, cols)
        sheet[r * thumb_h:(r + 1) * thumb_h,
              c * thumb_w:(c + 1) * thumb_w] = cv2.resize(
            image, (thumb_w, thumb_h))
    cv2.imwrite(str(out_path), sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])


def run_controlled(source: Path, out: Path, *, steps: int = 28,
                   max_frames: int = 28) -> dict:
    base = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if base is None:
        raise SystemExit(f"cannot read source: {source}")
    h, w = base.shape[:2]
    plant = VirtualAimPlant(
        PlantConfig(gain_x=0.25, gain_y=0.25,
                    behavior=PlantBehavior.LINEAR),
        fish_position=(0.66, 0.38), reticle_position=(0.74, 0.42),
        state=ReticleState.SOLID)
    recognizer = ReticleRecognizer(ReticleConfig(), load_classifier=False)
    controller = AimController(AimConfig(time_budget_s=12.0,
                                         max_attempts=10,
                                         max_corrections=10))
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    trace = []
    annotated = []
    t = 1000.0
    reticle_errors = []
    detection_ms = []
    aligned = False
    for index in range(min(steps, max_frames)):
        t += 0.12
        plant.step(t)
        identity = frame(f"replay-{index}", index + 1, t)
        perception = synthetic_perception(identity, plant.fish_position)
        cx = int(round(plant.reticle_position[0] * (w - 1)))
        cy = int(round(plant.reticle_position[1] * (h - 1)))
        rendered = draw_ring(base, cx, cy, 55, 34, plant.reticle_state)
        observed = recognizer.detect(rendered, identity, now_mono=t)
        detection_ms.append(0.0)  # recognizer exposes no per-call timing here
        if observed.detected and observed.position_norm is not None:
            reticle_errors.append(math.hypot(
                (observed.position_norm[0] - cx / (w - 1)) * w,
                (observed.position_norm[1] - cy / (h - 1)) * h))
        decision = controller.update(
            now_mono=t, perception=perception,
            handoff=handoff(t, identity, plant.fish_position),
            reticle=observed, world_state="aiming")
        trajectory = None
        execution = None
        if decision.proposes_touch:
            trajectory = decision.correction.trajectory
            execution = plant.execute(trajectory, now_mono=t)
            controller.note_action_sent(decision.correction.command_id,
                                        now_mono=t, execution=execution)
        image = annotate(rendered, identity=identity,
                         fish=plant.fish_position, reticle_obs=observed,
                         decision=decision, trajectory=trajectory,
                         frame_index=index)
        image = mask_uid(image)
        path = frames_dir / f"{index:03d}.jpg"
        cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 92])
        annotated.append(image)
        trace.append({
            "frame": index, "mono": round(t, 6),
            "fish_norm": [round(v, 6) for v in plant.fish_position],
            "reticle_truth_norm": [round(v, 6)
                                   for v in plant.reticle_position],
            "reticle_observation": observed.as_dict(),
            "decision": decision.as_dict(),
            "execution": None if execution is None else {
                "status": str(getattr(execution.status, "value",
                                      execution.status)),
                "ended_mono": execution.ended_mono,
            },
            "plant_applied": plant.applied[-1] if plant.applied else None,
        })
        if decision.state.value in ("aligned_estimated", "abstained",
                                     "fault", "stopped"):
            aligned = decision.state.value == "aligned_estimated"
            break
    make_sheet(annotated, out / "contact_sheet.jpg")
    summary = {
        "mode": "controlled_composite",
        "source_frame": str(source.relative_to(ROOT)),
        "game_evidence": False,
        "simulation_only": True,
        "frames": len(trace),
        "final_state": trace[-1]["decision"]["state"] if trace else None,
        "final_reason": trace[-1]["decision"]["reason"] if trace else None,
        "aligned_estimated": aligned,
        "corrections": controller.corrections,
        "final_error_norm": (trace[-1]["decision"]["relation"]["error_magnitude_norm"]
                             if trace and trace[-1]["decision"]["relation"]
                             else None),
        "gain_estimate": [round(v, 4) for v in controller.gain_estimate],
        "gain_evidence": controller.gain_evidence,
        "reticle_localisation_error_px": {
            "n": len(reticle_errors),
            "max": round(max(reticle_errors), 3) if reticle_errors else None,
            "mean": round(sum(reticle_errors) / len(reticle_errors), 3)
            if reticle_errors else None,
        },
        "calibration": "provisional; synthetic plant and synthetic ring",
        "notes": ("real background frame; synthetic ring and plant response",
                  "visual alignment is not a valid cast",
                  "physical launch not authorised"),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2),
                                      encoding="utf-8")
    (out / "trace.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in trace) + "\n",
        encoding="utf-8")
    return summary


def run_recorded(source: Path, out: Path, *, max_frames: int = 8) -> dict:
    base = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if base is None:
        raise SystemExit(f"cannot read source: {source}")
    out.mkdir(parents=True, exist_ok=True)
    recognizer = ReticleRecognizer(
        ReticleConfig(classifier_path=str(ROOT / "missing.onnx")),
        load_classifier=False)
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    trace = []
    annotated = []
    for index in range(max_frames):
        t = 1000.0 + index * 0.12
        identity = frame(f"recorded-{index}", index + 1, t)
        perception = synthetic_perception(identity, (0.58, 0.46))
        observed = recognizer.detect(base, identity, now_mono=t)
        decision = AimController(AimConfig()).update(
            now_mono=t, perception=perception,
            handoff=handoff(t, identity, (0.58, 0.46)),
            reticle=observed, world_state="aiming")
        image = annotate(base, identity=identity, fish=(0.58, 0.46),
                         reticle_obs=observed, decision=decision,
                         trajectory=None, frame_index=index)
        image = mask_uid(image)
        cv2.imwrite(str(frames_dir / f"{index:03d}.jpg"), image,
                    [cv2.IMWRITE_JPEG_QUALITY, 92])
        annotated.append(image)
        trace.append({"frame": index, "observation": observed.as_dict(),
                      "decision": decision.as_dict()})
    make_sheet(annotated, out / "contact_sheet.jpg")
    summary = {
        "mode": "recorded",
        "source_frame": str(source.relative_to(ROOT)),
        "game_evidence": False,
        "frames": len(trace),
        "detections": sum(1 for item in trace
                          if item["observation"]["detected"]),
        "final_state": trace[-1]["decision"]["state"] if trace else None,
        "final_reason": trace[-1]["decision"]["reason"] if trace else None,
        "notes": ("no reticle present; recogniser should abstain",
                  "no fabricated alignment"),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2),
                                      encoding="utf-8")
    (out / "trace.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in trace) + "\n",
        encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT / "replay")
    parser.add_argument("--mode", choices=("controlled", "recorded", "both"),
                        default="both")
    parser.add_argument("--steps", type=int, default=28)
    args = parser.parse_args()
    summaries = {}
    if args.mode in ("controlled", "both"):
        summaries["controlled"] = run_controlled(
            args.source, args.out / "controlled", steps=args.steps)
    if args.mode in ("recorded", "both"):
        summaries["recorded"] = run_recorded(
            args.source, args.out / "recorded")
    print(json.dumps(summaries, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
