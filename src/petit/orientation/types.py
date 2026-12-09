"""Canonical P12 contract: camera motion, orientation decisions and P14 handoff.

Everything here is deliberately standard-library only.  The OpenCV estimator in
:mod:`petit.orientation.motion` produces :class:`CameraMotionEstimate`; the
controller consumes that plus a P11 ``PerceptionResult`` and emits declarative
:class:`OrientationDecision` objects.  Normalised frame coordinates are used
everywhere; there is no fixed screen resolution and no invented physical angle.

Distinctions preserved in this contract:

* a commanded/executed drag is **not** evidence that the camera moved;
* a target seen near the configured aim region is **not** proof of reachability;
* the desired aim region is a configured region, not a detected reticle;
* fish visibility, visual centring, potential reachability, actual reachability
  and reticle alignment are separate fields.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable

from ..perception.types import CameraMotionHint, _r

SCHEMA_MOTION = "petit.p12.camera_motion.v1"
SCHEMA_COMMAND = "petit.p12.drag_command.v1"
SCHEMA_EXECUTION = "petit.p12.drag_execution.v1"
SCHEMA_DECISION = "petit.p12.orientation_decision.v1"
SCHEMA_HANDOFF = "petit.p12.p14_handoff.v1"


class MotionStatus(StrEnum):
    VALID = "valid"
    DEGRADED = "degraded"
    UNKNOWN = "unknown"


class OrientationState(StrEnum):
    WAITING_TARGET = "waiting_target"
    TARGET_ACQUIRED = "target_acquired"
    EVALUATING = "evaluating"
    CORRECTION_READY = "correction_ready"
    ACTION_PENDING = "action_pending"
    AWAITING_OBSERVATION = "awaiting_observation"
    REEVALUATING = "reevaluating"
    ALIGNED = "aligned"
    RECOVERING = "recovering"
    ABSTAINED = "abstained"
    STOPPED = "stopped"
    FAULT = "fault"


class OrientationAction(StrEnum):
    WAIT_TARGET = "wait_target"
    MEASURE = "measure"
    DRAG = "drag"
    WAIT_OBSERVATION = "wait_observation"
    HOLD = "hold"
    ALIGNED = "aligned"
    ABSTAIN = "abstain"
    STOP = "stop"
    FAULT = "fault"


class DragStatus(StrEnum):
    ACCEPTED = "accepted"
    EXECUTED = "executed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    BUSY = "busy"
    STOPPED = "stopped"
    FAULT = "fault"


@dataclass(frozen=True)
class VisualSpace:
    """Normalised visual geometry of the orientation problem.

    ``desired_center_norm`` is the measured resting region of the cast marker
    in previous project work (``0.50, 0.57``), not a detected reticle.  It is
    still provisional for general play: the marker resting point may move with
    the camera pitch/state.
    """

    desired_center_norm: tuple[float, float] = (0.50, 0.57)
    deadband_norm: tuple[float, float] = (0.035, 0.030)
    exit_deadband_norm: tuple[float, float] = (0.070, 0.060)
    #: Safe region where a drag may start/end (provisional; avoids known HUD).
    drag_zone_norm: tuple[float, float, float, float] = (0.30, 0.24, 0.78, 0.68)
    drag_origin_norm: tuple[float, float] = (0.55, 0.44)

    def error(self, position_norm: tuple[float, float]) -> tuple[float, float]:
        """``position - desired`` in normalised coordinates."""
        return (position_norm[0] - self.desired_center_norm[0],
                position_norm[1] - self.desired_center_norm[1])

    def within(self, position_norm: tuple[float, float], *,
               exit_band: bool = False) -> bool:
        ex, ey = (self.exit_deadband_norm if exit_band
                  else self.deadband_norm)
        dx, dy = self.error(position_norm)
        return abs(dx) <= ex and abs(dy) <= ey

    def as_dict(self) -> dict:
        return {
            "desired_center_norm": [_r(v) for v in self.desired_center_norm],
            "deadband_norm": [_r(v) for v in self.deadband_norm],
            "exit_deadband_norm": [_r(v) for v in self.exit_deadband_norm],
            "drag_zone_norm": [_r(v) for v in self.drag_zone_norm],
            "drag_origin_norm": [_r(v) for v in self.drag_origin_norm],
            "calibration": "provisional",
        }


@dataclass(frozen=True)
class CameraMotionEstimate:
    """Robust background displacement between two observed frames."""

    status: MotionStatus
    dx_norm: float = 0.0
    dy_norm: float = 0.0
    rotation_rad: float = 0.0
    scale: float = 1.0
    model: str = "translation"
    n_features: int = 0
    n_inliers: int = 0
    inlier_ratio: float = 0.0
    rmse_norm: float = 0.0
    dx_std_norm: float = 0.0
    dy_std_norm: float = 0.0
    quality: float = 0.0
    valid: bool = False
    reason: str = "not_estimated"
    frame_from: str | None = None
    frame_to: str | None = None
    processing_ms: float = 0.0
    #: Interval between the two observed frames, when known.
    interval_s: float = 0.0
    coverage: float = 0.0
    excluded_fraction: float = 0.0
    config: dict = field(default_factory=dict)

    @property
    def comparable(self) -> bool:
        return self.valid and self.status in (MotionStatus.VALID,
                                              MotionStatus.DEGRADED)

    def hint(self) -> CameraMotionHint:
        return CameraMotionHint(
            dx_norm=self.dx_norm, dy_norm=self.dy_norm,
            quality=self.quality,
            status=self.status.value if self.valid else "unknown",
            model=self.model, interval_s=self.interval_s)

    @classmethod
    def unknown(cls, *, reason: str, frame_from: str | None = None,
                frame_to: str | None = None, **kwargs: Any
                ) -> "CameraMotionEstimate":
        return cls(status=MotionStatus.UNKNOWN, valid=False, reason=reason,
                   frame_from=frame_from, frame_to=frame_to, **kwargs)

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_MOTION,
            "status": self.status.value,
            "valid": self.valid,
            "comparable": self.comparable,
            "dx_norm": _r(self.dx_norm),
            "dy_norm": _r(self.dy_norm),
            "magnitude_norm": _r(math.hypot(self.dx_norm, self.dy_norm)),
            "rotation_rad": _r(self.rotation_rad, 6),
            "scale": _r(self.scale, 6),
            "model": self.model,
            "n_features": self.n_features,
            "n_inliers": self.n_inliers,
            "inlier_ratio": _r(self.inlier_ratio, 4),
            "rmse_norm": _r(self.rmse_norm, 6),
            "dx_std_norm": _r(self.dx_std_norm, 6),
            "dy_std_norm": _r(self.dy_std_norm, 6),
            "quality": _r(self.quality, 4),
            "reason": self.reason,
            "frame_from": self.frame_from,
            "frame_to": self.frame_to,
            "processing_ms": _r(self.processing_ms, 4),
            "interval_s": _r(self.interval_s),
            "coverage": _r(self.coverage, 4),
            "excluded_fraction": _r(self.excluded_fraction, 4),
            "config": self.config,
            "evidence": "estimated_from_background_flow",
        }


@dataclass(frozen=True)
class DragCommand:
    """Declarative request for one touch drag (not an executed action)."""

    command_id: str
    origin_norm: tuple[float, float]
    delta_norm: tuple[float, float]
    duration_ms: int
    created_mono: float
    valid_until_mono: float
    target_id: str
    frame_id: str
    frame_seq: int
    observation_mono: float
    identity_key: tuple[str, str, str]
    expected_scene_shift_norm: tuple[float, float]
    expected_gain: float
    attempt_index: int
    reason: str
    calibration: str = "provisional"

    @property
    def end_norm(self) -> tuple[float, float]:
        return (self.origin_norm[0] + self.delta_norm[0],
                self.origin_norm[1] + self.delta_norm[1])

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_COMMAND,
            "command_id": self.command_id,
            "origin_norm": [_r(v) for v in self.origin_norm],
            "delta_norm": [_r(v) for v in self.delta_norm],
            "end_norm": [_r(v) for v in self.end_norm],
            "duration_ms": self.duration_ms,
            "created_mono": _r(self.created_mono),
            "valid_until_mono": _r(self.valid_until_mono),
            "target_id": self.target_id,
            "frame_id": self.frame_id,
            "frame_seq": self.frame_seq,
            "observation_mono": _r(self.observation_mono),
            "identity_key": list(self.identity_key),
            "expected_scene_shift_norm": [_r(v)
                                          for v in self.expected_scene_shift_norm],
            "expected_gain": _r(self.expected_gain, 4),
            "attempt_index": self.attempt_index,
            "reason": self.reason,
            "calibration": self.calibration,
            "means": "proposed_finger_trajectory",
        }


@dataclass(frozen=True)
class DragExecutionResult:
    """Result reported by a drag backend.

    ``status="accepted"`` means the backend accepted the command; it does not
    mean a contact was created, and it is never treated as camera motion.
    """

    command_id: str
    status: DragStatus
    delivery: str = "virtual"
    contact_state: str = "up"
    started_mono: float | None = None
    ended_mono: float | None = None
    detail: str = ""
    simulated_scene_shift_norm: tuple[float, float] | None = None

    @property
    def moved_evidence(self) -> bool:
        # There is no field here that can prove camera movement.
        return False

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_EXECUTION,
            "command_id": self.command_id,
            "status": self.status.value,
            "delivery": self.delivery,
            "contact_state": self.contact_state,
            "started_mono": _r(self.started_mono),
            "ended_mono": _r(self.ended_mono),
            "detail": self.detail,
            "simulated_scene_shift_norm": (
                None if self.simulated_scene_shift_norm is None
                else [_r(v) for v in self.simulated_scene_shift_norm]),
            "movement_evidence": "none",
        }


@dataclass(frozen=True)
class AlignmentEvidence:
    status: str                       # none | not_aligned | estimated | insufficient
    residual_norm: float
    residual_vector_norm: tuple[float, float]
    consecutive_within: int
    required_consecutive: int
    within_deadband: bool
    within_exit_band: bool = False
    band: str = "none"                # deadband | exit_band | none
    method: str = "visual_residual_to_configured_region"
    reticle_confirmed: bool = False
    note: str = ""

    @property
    def visually_centered(self) -> bool:
        return bool(self.within_deadband and self.consecutive_within >= 1)

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "residual_norm": _r(self.residual_norm),
            "residual_vector_norm": [_r(v)
                                     for v in self.residual_vector_norm],
            "consecutive_within": self.consecutive_within,
            "required_consecutive": self.required_consecutive,
            "within_deadband": self.within_deadband,
            "within_exit_band": self.within_exit_band,
            "band": self.band,
            "visually_centered": self.visually_centered,
            "method": self.method,
            "reticle_confirmed": self.reticle_confirmed,
            "note": self.note,
        }


@dataclass(frozen=True)
class OrientationDecision:
    """Declarative output of the P12 controller for one evaluation."""

    state: OrientationState
    action: OrientationAction
    reason: str
    now_mono: float
    valid_until_mono: float
    target_id: str | None = None
    target_status: str | None = None
    observed_position_norm: tuple[float, float] | None = None
    predicted_position_norm: tuple[float, float] | None = None
    error_norm: tuple[float, float] | None = None
    error_magnitude_norm: float | None = None
    desired_center_norm: tuple[float, float] = (0.50, 0.57)
    uncertainty_norm: float | None = None
    confidence: float = 0.0
    requires_new_observation: bool = False
    attempt_index: int = 0
    max_attempts: int = 0
    budget_remaining_s: float | None = None
    gain_estimate: tuple[float, float] = (0.0, 0.0)
    gain_evidence: int = 0
    calibration: str = "provisional"
    command: DragCommand | None = None
    alignment: AlignmentEvidence | None = None
    motion: CameraMotionEstimate | None = None
    transitions: tuple[dict, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def proposes_touch(self) -> bool:
        return self.action == OrientationAction.DRAG and self.command is not None

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_DECISION,
            "state": self.state.value,
            "action": self.action.value,
            "reason": self.reason,
            "now_mono": _r(self.now_mono),
            "valid_until_mono": _r(self.valid_until_mono),
            "target_id": self.target_id,
            "target_status": self.target_status,
            "observed_position_norm": (
                None if self.observed_position_norm is None
                else [_r(v) for v in self.observed_position_norm]),
            "predicted_position_norm": (
                None if self.predicted_position_norm is None
                else [_r(v) for v in self.predicted_position_norm]),
            "error_norm": (None if self.error_norm is None
                           else [_r(v) for v in self.error_norm]),
            "error_magnitude_norm": _r(self.error_magnitude_norm),
            "desired_center_norm": [_r(v) for v in self.desired_center_norm],
            "uncertainty_norm": _r(self.uncertainty_norm),
            "confidence": _r(self.confidence, 4),
            "requires_new_observation": self.requires_new_observation,
            "attempt_index": self.attempt_index,
            "max_attempts": self.max_attempts,
            "budget_remaining_s": _r(self.budget_remaining_s, 3),
            "gain_estimate": [_r(v, 4) for v in self.gain_estimate],
            "gain_evidence": self.gain_evidence,
            "calibration": self.calibration,
            "command": None if self.command is None else self.command.as_dict(),
            "alignment": None if self.alignment is None
            else self.alignment.as_dict(),
            "motion": None if self.motion is None else self.motion.as_dict(),
            "transitions": list(self.transitions),
            "notes": list(self.notes),
            "proposes_touch": self.proposes_touch,
            "acceptance_is_movement_evidence": False,
        }


@dataclass(frozen=True)
class P14Handoff:
    """Stable package handed from P12 to the future fine-aim phase (P14).

    The booleans are intentionally not collapsed: a visible, centred fish is
    not necessarily reachable, and P12 has no calibrated cast-range model.
    """

    now_mono: float
    state: OrientationState
    action: OrientationAction
    reason: str
    target_id: str | None
    fish_visible: bool
    visually_centered: bool
    potentially_reachable: str = "unknown"
    actually_reachable: str = "unknown"
    reticle_aligned: str = "unknown"
    observed_position_norm: tuple[float, float] | None = None
    estimated_position_norm: tuple[float, float] | None = None
    uncertainty_norm: float | None = None
    residual_error_norm: tuple[float, float] | None = None
    residual_error_magnitude_norm: float | None = None
    stability: str = "unknown"
    aim_roi_norm: tuple[float, float, float, float] | None = None
    alignment: AlignmentEvidence | None = None
    identity: dict = field(default_factory=dict)
    abstain_reason: str | None = None
    calibration_pending: tuple[str, ...] = ()
    parameters: dict = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_HANDOFF,
            "now_mono": _r(self.now_mono),
            "state": self.state.value,
            "action": self.action.value,
            "reason": self.reason,
            "target_id": self.target_id,
            "fish_visible": self.fish_visible,
            "visually_centered": self.visually_centered,
            "potentially_reachable": self.potentially_reachable,
            "actually_reachable": self.actually_reachable,
            "reticle_aligned": self.reticle_aligned,
            "observed_position_norm": (
                None if self.observed_position_norm is None
                else [_r(v) for v in self.observed_position_norm]),
            "estimated_position_norm": (
                None if self.estimated_position_norm is None
                else [_r(v) for v in self.estimated_position_norm]),
            "uncertainty_norm": _r(self.uncertainty_norm),
            "residual_error_norm": (
                None if self.residual_error_norm is None
                else [_r(v) for v in self.residual_error_norm]),
            "residual_error_magnitude_norm": _r(
                self.residual_error_magnitude_norm),
            "stability": self.stability,
            "aim_roi_norm": (None if self.aim_roi_norm is None
                             else [_r(v) for v in self.aim_roi_norm]),
            "alignment": None if self.alignment is None
            else self.alignment.as_dict(),
            "identity": dict(self.identity),
            "abstain_reason": self.abstain_reason,
            "calibration_pending": list(self.calibration_pending),
            "parameters": dict(self.parameters),
            "notes": list(self.notes),
        }


def aim_roi(target_bbox_norm: tuple[float, float, float, float],
            position_norm: tuple[float, float],
            uncertainty_norm: float, *, margin_norm: float = 0.03
            ) -> tuple[float, float, float, float]:
    """Region of interest for P14: target bbox plus uncertainty margin."""
    x1, y1, x2, y2 = target_bbox_norm
    mx = max(margin_norm, uncertainty_norm, (x2 - x1) * 0.25)
    my = max(margin_norm, uncertainty_norm, (y2 - y1) * 0.25)
    return (max(0.0, min(x1, position_norm[0] - mx)),
            max(0.0, min(y1, position_norm[1] - my)),
            min(1.0, max(x2, position_norm[0] + mx)),
            min(1.0, max(y2, position_norm[1] + my)))


def clamp_norm(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def vector_norm(v: tuple[float, float]) -> float:
    return math.hypot(v[0], v[1])


def iter_transitions(items: Iterable[dict]) -> tuple[dict, ...]:
    return tuple(dict(item) for item in items)