#!/usr/bin/env python3
"""P12 offline replay: motion estimation + closed-loop orientation.

Sources are **existing** frame directories (bursts) or video files.  No ADB,
scrcpy, tablet or game process is used.

Two explicit modes:

``recorded``
    The source frames are shown unchanged.  The virtual actuator records the
    proposed drag but the scene does not respond.  This is the honest way to
    show that P12 cannot claim the game reacts; the controller should end in a
    justified abstention (no progress) rather than fabricate convergence.

``controlled``
    The source frames are translated by the virtual plant response to each
    executed drag.  This is a *controlled image transformation* used to check
    the mathematics of the closed loop; it is not game evidence.  The plant
    gain is a labelled simulation parameter.

Perception can run with local ONNX weights (``--model``) or with a published
P11 detection cache (``--detections``).  The cache is shifted by the controlled
offset, which is exact for a pure translation.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.orientation import (CameraMotionConfig, OrientationConfig,  # noqa: E402
                               OrientationController, OrientationState,
                               VirtualDragActuator, VirtualDragConfig,
                               estimate_camera_motion, shift_frame)
from petit.perception import (CachedDetections, DetectionConfig,  # noqa: E402
                              FishPerception, FrameIdentity, OnnxFishDetector,
                              PerceptionConfig)
from petit.perception.detector import InferenceRun  # noqa: E402
from petit.perception.types import (FrameStatus, RawDetection,  # noqa: E402
                                    SelectionStatus, TrackState)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
UID_MASK = (0.86, 0.93)


@dataclass(frozen=True)
class Item:
    index: int
    path: Path
    label: str
    time_mono: float


def _numeric_key(path: Path) -> tuple[int, str]:
    match = re.search(r"(\d+)", path.stem)
    return (int(match.group(1)) if match else 10**9, path.name)


def load_items(path: Path, *, stride: int = 1, limit: int | None = None,
               uniform_ms: float = 125.0, time_mode: str = "uniform"
               ) -> list[Item]:
    if path.is_dir():
        paths = [p for p in sorted(path.iterdir(), key=_numeric_key)
                 if p.suffix.lower() in IMAGE_SUFFIXES]
    else:
        paths = [path]
    paths = paths[::max(1, stride)]
    if limit:
        paths = paths[:limit]
    if time_mode == "mtime" and path.is_dir():
        raw = [p.stat().st_mtime for p in paths]
        base = min(raw) if raw else 0.0
        times = [1000.0 + max(0.0, v - base) for v in raw]
    else:
        times = [1000.0 + i * max(0.001, uniform_ms / 1000.0)
                 for i in range(len(paths))]
    return [Item(i, p, p.stem, times[i]) for i, p in enumerate(paths)]


class VideoItems:
    """Sequential reader for an existing video file (never a live capture)."""

    def __init__(self, path: Path, *, stride: int = 1,
                 limit: int | None = None, fps: float | None = None) -> None:
        self.cap = cv2.VideoCapture(str(path))
        if not self.cap.isOpened():
            raise SystemExit(f"cannot open video: {path}")
        native = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.fps = float(fps or native)
        self.stride = max(1, int(stride))
        self.limit = limit
        self.index = 0
        self.emitted = 0

    def __iter__(self):
        return self

    def __next__(self) -> tuple[Item, np.ndarray]:
        while True:
            ok, frame = self.cap.read()
            if not ok:
                self.cap.release()
                raise StopIteration
            if self.index % self.stride == 0:
                item = Item(self.emitted, Path(f"video:{self.index}"),
                            f"v{self.index}",
                            1000.0 + self.emitted / max(1.0, self.fps))
                self.index += 1
                self.emitted += 1
                if self.limit and self.emitted > self.limit:
                    self.cap.release()
                    raise StopIteration
                return item, frame
            self.index += 1


class OffsetDetector:
    """P11 detector whose boxes are translated by a controlled camera offset."""

    def __init__(self, base: Any,
                 offset_fn: Callable[[], tuple[float, float]]) -> None:
        self.base = base
        self.offset_fn = offset_fn
        self.shifted_frames = 0

    def descriptor(self):
        return self.base.descriptor()

    def infer(self, frame, identity, context, **kwargs) -> InferenceRun:
        run = self.base.infer(frame, identity, context, **kwargs)
        dx, dy = self.offset_fn()
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return run
        w = max(1, identity.width)
        h = max(1, identity.height)
        raw = tuple(
            RawDetection(
                bbox_px=(item.bbox_px[0] + dx * w,
                         item.bbox_px[1] + dy * h,
                         item.bbox_px[2] + dx * w,
                         item.bbox_px[3] + dy * h),
                confidence=item.confidence, class_id=item.class_id,
                class_name=item.class_name, source=item.source,
                raw_index=item.raw_index)
            for item in run.raw)
        self.shifted_frames += 1
        return InferenceRun(raw, stage_ms=dict(run.stage_ms),
                            detail=f"{run.detail}; shifted={dx:.4f},{dy:.4f}",
                            descriptor=run.descriptor or self.descriptor())


def mask_uid(img: np.ndarray) -> np.ndarray:
    out = img.copy()
    h, w = out.shape[:2]
    cv2.rectangle(out, (int(UID_MASK[0] * w), int(UID_MASK[1] * h)),
                  (w - 1, h - 1), (0, 0, 0), -1)
    return out


def simulation_result(result, *, now_mono: float):
    """Promote an offline result for the virtual loop only.

    P11 deliberately marks replay results ``actionable=False``.  P12's replay
    uses a virtual actuator, so it needs the controller to run; the promotion
    is recorded in diagnostics and the trace and can never be mistaken for a
    live actionable frame.  A result without a fresh selected/confirmed target
    is never promoted.
    """
    if result.actionable:
        return result
    target = result.target
    ok = (target is not None
          and target.status == SelectionStatus.SELECTED
          and target.track_state == TrackState.CONFIRMED
          and result.frame_status == FrameStatus.OK
          and result.frame.age_s(now_mono) <= 1.0
          and (target.valid_until_mono is None
               or now_mono <= target.valid_until_mono))
    if not ok:
        return result
    diagnostics = dict(result.diagnostics)
    diagnostics["simulation_actionable"] = True
    diagnostics["offline_only"] = True
    return replace(result, actionable=True, live=False,
                   diagnostics=diagnostics)


def _pct(values, q):
    data = sorted(float(v) for v in values)
    if not data:
        return None
    pos = min(len(data) - 1, max(0, int(round(q * (len(data) - 1)))))
    return data[pos]


def _annotate(frame: np.ndarray, result, decision, space, motion) -> np.ndarray:
    out = mask_uid(frame)
    h, w = out.shape[:2]
    dx = int(space.desired_center_norm[0] * w)
    dy = int(space.desired_center_norm[1] * h)
    cv2.drawMarker(out, (dx, dy), (0, 255, 255), cv2.MARKER_CROSS, 22, 2)
    x1, y1 = int((space.desired_center_norm[0]
                  - space.deadband_norm[0]) * w), int(
        (space.desired_center_norm[1] - space.deadband_norm[1]) * h)
    x2, y2 = int((space.desired_center_norm[0]
                  + space.deadband_norm[0]) * w), int(
        (space.desired_center_norm[1] + space.deadband_norm[1]) * h)
    cv2.rectangle(out, (x1, y1), (x2, y2), (0, 255, 255), 1)
    target = result.target if result is not None else None
    if target is not None:
        bx1, by1, bx2, by2 = (int(target.bbox_norm[0] * w),
                              int(target.bbox_norm[1] * h),
                              int(target.bbox_norm[2] * w),
                              int(target.bbox_norm[3] * h))
        cv2.rectangle(out, (bx1, by1), (bx2, by2), (0, 255, 0), 2)
        tx, ty = int(target.position_norm[0] * w), int(
            target.position_norm[1] * h)
        cv2.circle(out, (tx, ty), 4, (0, 255, 0), -1)
        cv2.arrowedLine(out, (tx, ty), (dx, dy), (0, 200, 255), 2,
                        tipLength=0.08)
    if motion is not None and motion.valid:
        cv2.putText(out, f"cam dx={motion.dx_norm:+.3f} "
                         f"dy={motion.dy_norm:+.3f} "
                         f"q={motion.quality:.2f}", (8, 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1,
                    cv2.LINE_AA)
    if decision is not None:
        cv2.putText(out, f"{decision.state.value}/{decision.action.value} "
                         f"{decision.reason}", (8, 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1,
                    cv2.LINE_AA)
    return out


def run(args) -> dict:
    out_dir = Path(args.out)
    (out_dir / "frames").mkdir(parents=True, exist_ok=True)
    items = load_items(Path(args.source), stride=args.stride,
                       limit=args.max_frames,
                       uniform_ms=args.interval_ms,
                       time_mode=args.timestamps)
    if args.video:
        video_iter = iter(VideoItems(Path(args.video), stride=args.stride,
                                     limit=args.max_frames,
                                     fps=args.video_fps))
        items = []

    plant_offset = [float(args.initial_offset[0]),
                    float(args.initial_offset[1])]
    prev_display_offset = [0.0, 0.0]

    def offset_fn() -> tuple[float, float]:
        return (plant_offset[0], plant_offset[1])

    if args.detections:
        # The cache stores detections from the unshifted frames; a controlled
        # translation is applied to its boxes (exact for pure translation).
        base_det = CachedDetections(args.detections)
        detector = OffsetDetector(base_det, offset_fn)
    else:
        # ONNX sees the already-warped frame; its boxes must not be shifted
        # again.
        detector = OnnxFishDetector(Path(args.model), DetectionConfig(
            threads=args.threads))
    perception = FishPerception(
        detector, config=PerceptionConfig(live=False),
        detection_config=DetectionConfig(threads=args.threads))
    controller = OrientationController(OrientationConfig(
        max_attempts=args.max_attempts,
        time_budget_s=args.time_budget_s,
        initial_gain_x=args.initial_gain,
        initial_gain_y=args.initial_gain))
    actuator = VirtualDragActuator(VirtualDragConfig(
        gain_x=args.gain[0], gain_y=args.gain[1],
        behavior=args.behavior))
    motion_cfg = CameraMotionConfig()
    space = controller.space

    trace_path = out_dir / "trace.jsonl"
    trace = trace_path.open("w", encoding="utf-8")
    motion_estimates = []
    truth_errors: list[float] = []
    perception_ms = []
    actions = 0
    action_reasons: dict[str, int] = {}
    states: dict[str, int] = {}
    abstentions: dict[str, int] = {}
    losses = 0
    acquisitions = 0
    acquired = False
    alignments = 0
    final_residual = None
    initial_residual = None
    prev_gray = None
    prev_item = None
    prev_result = None
    last_decision = None
    first_handoff = None
    frames = 0
    comparable_tracks = 0
    noncomparable_tracks = 0

    def iter_frames():
        if args.video:
            for item, frame in video_iter:
                yield item, frame
        else:
            for item in items:
                frame = cv2.imread(str(item.path))
                if frame is None:
                    continue
                yield item, frame

    for item, source_frame in iter_frames():
        if args.max_frames and frames >= args.max_frames:
            break
        frames += 1
        display_offset = (plant_offset[0], plant_offset[1])
        applied_shift = (display_offset[0] - prev_display_offset[0],
                         display_offset[1] - prev_display_offset[1])
        if args.mode == "controlled":
            shown = shift_frame(source_frame, display_offset[0],
                                display_offset[1])
        else:
            shown = source_frame.copy()
        h, w = shown.shape[:2]
        match = re.search(r"(\d+)", item.label)
        source_index = int(match.group(1)) if match else item.index
        identity = FrameIdentity.replay_frame(
            frame_id=f"{Path(args.source).name}:{source_index}:{item.label}",
            seq=item.index, decode_mono=item.time_mono,
            width=w, height=h, session_id=args.session,
            geometry_id=f"{w}x{h}", epoch_id=f"{args.session}:e1",
            temporal_provenance="replay_clock", stream_state="live")
        if args.mode == "controlled":
            # Controlled image transformation: the frame instant is the
            # simulated capture instant.  This is explicit simulation
            # evidence, never a live capture claim.  Recorded mode deliberately
            # leaves capture time unverified so F01 must abstain.
            identity = replace(identity, capture_mono=item.time_mono,
                               capture_time_source="simulation_clock")
        gray = cv2.cvtColor(shown, cv2.COLOR_BGR2GRAY)

        motion = None
        if prev_gray is not None:
            fish_boxes = ()
            if prev_result is not None:
                fish_boxes = tuple(t.bbox_norm for t in prev_result.tracks)
            motion = estimate_camera_motion(
                prev_gray, gray, frame_from=prev_item.label,
                frame_to=item.label, fish_bboxes_norm=fish_boxes,
                config=motion_cfg)
            motion = replace(motion,
                             interval_s=max(0.0,
                                            item.time_mono
                                            - prev_item.time_mono))
            motion_estimates.append(motion)
            if args.mode == "controlled" and motion.valid:
                motion_truth_err = math.hypot(
                    motion.dx_norm - applied_shift[0],
                    motion.dy_norm - applied_shift[1])
                truth_errors.append(motion_truth_err)
            else:
                motion_truth_err = None
        else:
            motion_truth_err = None

        now = item.time_mono + args.latency_ms / 1000.0
        result = perception.process(
            shown, identity=identity, now_mono=now,
            motion=(motion.hint() if motion is not None
                    and motion.valid else
                    motion.hint() if motion is not None else None))
        result = simulation_result(result, now_mono=now)
        perception_ms.append(result.timings_ms.get("total", 0.0))
        comparable_tracks += sum(1 for t in result.tracks
                                 if t.velocity_comparable)
        noncomparable_tracks += sum(1 for t in result.tracks
                                    if not t.velocity_comparable)

        decision = None
        if args.controller == "on":
            decision = controller.update(
                result, now_mono=now, motion=motion,
                world_state=args.world_state)
        execution = None
        if decision is not None and decision.proposes_touch:
            command = decision.command
            execution = actuator.execute(command, now_mono=now)
            controller.note_action_sent(command, now_mono=now,
                                        execution=execution)
            actions += 1
            action_reasons[decision.reason] = action_reasons.get(
                decision.reason, 0) + 1
            if (args.mode == "controlled"
                    and execution.status.value == "executed"
                    and execution.simulated_scene_shift_norm is not None):
                shift = execution.simulated_scene_shift_norm
                plant_offset[0] += shift[0]
                plant_offset[1] += shift[1]
        elif decision is not None and decision.state is OrientationState.ABSTAINED:
            abstentions[decision.reason] = abstentions.get(
                decision.reason, 0) + 1
        if decision is not None:
            states[decision.state.value] = states.get(
                decision.state.value, 0) + 1
            if decision.state is OrientationState.ALIGNED:
                alignments += 1
            if "recovering" in decision.reason:
                losses += 1
            if (result.target is not None
                    and result.target.status == SelectionStatus.SELECTED):
                if initial_residual is None:
                    initial_residual = decision.error_magnitude_norm
                final_residual = decision.error_magnitude_norm
            if not acquired and decision.target_id is not None:
                acquired = True
                acquisitions += 1

        if first_handoff is None and frames >= 2:
            first_handoff = controller.handoff(now_mono=now)

        trace.write(json.dumps({
            "schema": "petit.p12.replay_trace.v1",
            "offline_only": True,
            "mode": args.mode,
            "index": item.index,
            "time_mono": round(item.time_mono, 6),
            "frame_id": identity.frame_id,
            "display_offset_norm": [round(v, 6) for v in display_offset],
            "next_offset_norm": [round(v, 6) for v in plant_offset],
            "motion": None if motion is None else motion.as_dict(),
            "motion_truth_error_norm": (None if motion_truth_err is None
                                        else round(motion_truth_err, 6)),
            "simulation_actionable": bool(
                result.diagnostics.get("simulation_actionable")),
            "tracks": [
                {"track_id": t.track_id,
                 "state": t.state.value,
                 "center_norm": [round(v, 6) for v in t.center_norm],
                 "velocity_norm_s": [round(v, 6)
                                     for v in t.velocity_norm_s],
                 "velocity_comparable": t.velocity_comparable,
                 "observation_age_s": round(t.observation_age_s, 6)}
                for t in result.tracks],
            "perception": {
                "frame_status": result.frame_status.value,
                "actionable": result.actionable,
                "target_id": (None if result.target is None
                              else result.target.target_id),
                "target_status": (None if result.target is None
                                  else result.target.status.value),
                "position_norm": (None if result.target is None
                                  else list(result.target.position_norm)),
                "observation_age_s": (None if result.target is None
                                      else result.target.observation_age_s),
                "timings_ms": result.timings_ms,
            },
            "decision": None if decision is None else decision.as_dict(),
            "execution": None if execution is None else execution.as_dict(),
        }) + "\n")

        if args.annotate_every and frames % args.annotate_every == 0:
            annotated = _annotate(shown, result, decision, space, motion)
            cv2.imwrite(str(out_dir / "frames" /
                            f"{frames:05d}_{item.label}.jpg"), annotated)

        prev_gray = gray
        prev_display_offset = [display_offset[0], display_offset[1]]
        prev_item = item
        prev_result = result
        last_decision = decision
        if (args.controller == "on"
                and controller.state in (OrientationState.STOPPED,
                                         OrientationState.FAULT,
                                         OrientationState.ABSTAINED)):
            break

    trace.close()
    handoff = controller.handoff(now_mono=(prev_item.time_mono
                                           if prev_item is not None else 1000.0))
    motion_valid = [m for m in motion_estimates if m.valid]
    summary = {
        "schema": "petit.p12.replay.v1",
        "offline_only": True,
        "tablet_used": False,
        "game_used": False,
        "source": {
            "path": str(args.source),
            "video": str(args.video) if args.video else None,
            "frames": frames,
            "mode": args.mode,
            "stride": args.stride,
            "timestamps": args.timestamps,
            "interval_ms": args.interval_ms,
        },
        "config": {
            "controller": controller.config.as_dict(),
            "visual_space": space.as_dict(),
            "motion": motion_cfg.as_dict(),
            "virtual_actuator": actuator.config.as_dict(),
            "initial_offset": list(args.initial_offset),
            "latency_ms": args.latency_ms,
            "world_state": args.world_state,
            "detections": ("cache" if args.detections else "onnx"),
            "model": None if args.detections else str(args.model),
        },
        "motion": {
            "estimates": len(motion_estimates),
            "valid": len(motion_valid),
            "unknown": len(motion_estimates) - len(motion_valid),
            "mean_quality": round(statistics.fmean(
                [m.quality for m in motion_valid]), 4) if motion_valid else None,
            "mean_processing_ms": round(statistics.fmean(
                [m.processing_ms for m in motion_estimates]), 3)
            if motion_estimates else None,
            "p95_processing_ms": round(_pct(
                [m.processing_ms for m in motion_estimates], 0.95), 3)
            if motion_estimates else None,
            "median_abs_dx_norm": round(statistics.median(
                [abs(m.dx_norm) for m in motion_valid]), 6)
            if motion_valid else None,
            "mean_truth_error_norm": round(statistics.fmean(truth_errors), 6)
            if truth_errors else None,
        },
        "tracker": {
            "velocity_comparable_observations": comparable_tracks,
            "velocity_unavailable_observations": noncomparable_tracks,
        },
        "perception": {
            "mean_total_ms": round(statistics.fmean(perception_ms), 3)
            if perception_ms else None,
            "p95_total_ms": round(_pct(perception_ms, 0.95), 3)
            if perception_ms else None,
        },
        "controller": {
            "final_state": controller.state.value,
            "final_reason": (last_decision.reason
                             if last_decision is not None else None),
            "actions": actions,
            "action_reasons": action_reasons,
            "abstentions": abstentions,
            "states": states,
            "alignments": alignments,
            "losses": losses,
            "attempts": controller.attempts,
            "gain_estimate": [round(v, 4) for v in controller.gain_estimate],
            "gain_evidence": controller.gain_evidence,
            "initial_residual_norm": initial_residual,
            "final_residual_norm": final_residual,
            "transitions": list(controller.transitions),
        },
        "actuator": actuator.health(),
        "handoff": handoff.as_dict(),
        "limitations": [
            "controlled mode is an image transformation, not game evidence",
            "recorded mode cannot prove the game rotates the camera",
            "no physical calibration of touch-to-rotation gain",
            "no reachability or reticle alignment is claimed",
        ],
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8")
    write_report(out_dir, summary)
    return summary


def write_report(out_dir: Path, summary: dict) -> None:
    c = summary["controller"]
    m = summary["motion"]
    p = summary["perception"]
    a = summary["actuator"]
    lines = [
        "# P12 offline replay",
        "",
        "**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.",
        "",
        f"- Source: `{summary['source']['path']}` "
        f"({summary['source']['frames']} frames, mode "
        f"`{summary['source']['mode']}`)",
        f"- Final state: `{c['final_state']}` / reason `{c['final_reason']}`",
        f"- Actions: **{c['actions']}**, attempts {c['attempts']}, "
        f"alignments {c['alignments']}, losses {c['losses']}",
        f"- Residual: {c['initial_residual_norm']} -> "
        f"{c['final_residual_norm']} (normalised)",
        f"- Learned gain: {c['gain_estimate']} "
        f"(evidence {c['gain_evidence']})",
        "",
        "## Motion estimation",
        "",
        f"- Estimates: {m['estimates']} (valid {m['valid']}, "
        f"unknown {m['unknown']})",
        f"- Mean quality: {m['mean_quality']}; mean cost "
        f"{m['mean_processing_ms']} ms, p95 {m['p95_processing_ms']} ms",
        f"- Median |dx|: {m['median_abs_dx_norm']}",
        "",
        "## Perception",
        "",
        f"- Mean total: {p['mean_total_ms']} ms; p95 {p['p95_total_ms']} ms",
        "",
        "## Actuator",
        "",
        f"- Backend: `{a['backend']}`; device used: {a['device_used']}; "
        f"accepted {a['accepted']}, rejected {a['rejected']}, "
        f"expired {a['expired']}",
        "",
        "## Limitations",
        "",
    ]
    for item in summary["limitations"]:
        lines.append(f"- {item}")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n",
                                      encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", required=True,
                    help="directory of existing frames")
    ap.add_argument("--video", default=None, help="existing video file")
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", choices=("recorded", "controlled"),
                    default="controlled")
    ap.add_argument("--model", default=str(
        ROOT / "research/MaaPetit/resource/model/fish/fish_det.onnx"))
    ap.add_argument("--detections", default=None,
                    help="P11 JSON detection cache (no weights)")
    ap.add_argument("--max-frames", type=int, default=200)
    ap.add_argument("--stride", type=int, default=1)
    ap.add_argument("--interval-ms", type=float, default=125.0)
    ap.add_argument("--timestamps", choices=("uniform", "mtime"),
                    default="uniform")
    ap.add_argument("--latency-ms", type=float, default=0.0)
    ap.add_argument("--initial-offset", type=float, nargs=2,
                    default=(0.0, 0.0))
    ap.add_argument("--gain", type=float, nargs=2, default=(-0.85, -0.85))
    ap.add_argument("--initial-gain", type=float, default=-1.0)
    ap.add_argument("--behavior", choices=("normal", "no_effect", "reject",
                                           "expire", "opposite"),
                    default="normal")
    ap.add_argument("--world-state", default="free_confirmed")
    ap.add_argument("--controller", choices=("on", "off"), default="on")
    ap.add_argument("--max-attempts", type=int, default=6)
    ap.add_argument("--time-budget-s", type=float, default=8.0)
    ap.add_argument("--session", default="p12-replay")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--video-fps", type=float, default=None)
    ap.add_argument("--annotate-every", type=int, default=0)
    args = ap.parse_args()
    if args.video:
        args.source = args.video
    summary = run(args)
    print(json.dumps({
        "controller": summary["controller"],
        "motion": summary["motion"],
        "perception": summary["perception"],
        "actuator": summary["actuator"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())