"""Canonical P14.1 contracts: reticle recognition, visual error and fine aiming.

Standard library only.  The detector, the controller and the touch backend
share this vocabulary but none of them imports the others at module import
time.  Coordinates are normalised to ``[0, 1]``; no physical angle, distance or
game reaction is invented here.

Separations preserved in this contract:

* *detecting* the landing indicator (position/region) is not the same as
  *classifying* its state (solid / dashed / red / none);
* a visual alignment is not a valid cast and is never a physical launch
  authorisation;
* a sampled observation is not a prediction, and a historical alignment is not
  current evidence;
* a touch trajectory is a proposal, not proof that the game moved.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..perception.types import FrameIdentity, _r
from ..trajectory import TouchOwner, TouchTrajectory

SCHEMA_RETICLE = "petit.p14.reticle_observation.v1"
SCHEMA_RELATION = "petit.p14.fish_reticle_relation.v1"
SCHEMA_CORRECTION = "petit.p14.aim_correction.v1"
SCHEMA_DECISION = "petit.p14.aim_decision.v1"
SCHEMA_HANDOFF = "petit.p14.p14_2_handoff.v1"


class ReticleType(StrEnum):
    CAST_LANDING = "cast_landing_indicator"
    RETICLE_RING = "reticle_ring"
    UNKNOWN = "unknown"


class ReticleState(StrEnum):
    SOLID = "solid"
    MISS = "miss"
    RED = "red"
    NONE = "none"
    UNKNOWN = "unknown"


class AimState(StrEnum):
    WAITING_ORIENTATION = "waiting_orientation"
    TARGET_ACQUISITION = "target_acquisition"
    RETICLE_SEARCH = "reticle_search"
    ERROR_EVALUATION = "error_evaluation"
    CORRECTION_READY = "correction_ready"
    ACTION_PENDING = "action_pending"
    AWAITING_OBSERVATION = "awaiting_observation"
    REEVALUATION = "reevaluation"
    TARGET_RECOVERY = "target_recovery"
    RETICLE_RECOVERY = "reticle_recovery"
    REORIENTATION_REQUEST = "reorientation_request"
    ALIGNED_ESTIMATED = "aligned_estimated"
    ABSTAINED = "abstained"
    STOPPED = "stopped"
    FAULT = "fault"


class AimAction(StrEnum):
    WAIT_ORIENTATION = "wait_orientation"
    ACQUIRE_TARGET = "acquire_target"
    SEARCH_RETICLE = "search_reticle"
    HOLD = "hold"
    TOUCH = "touch"
    WAIT_OBSERVATION = "wait_observation"
    RECOVER_TARGET = "recover_target"
    RECOVER_RETICLE = "recover_reticle"
    REQUEST_REORIENTATION = "request_reorientation"
    ALIGNED = "aligned"
    ABSTAIN = "abstain"
    STOP = "stop"
    FAULT = "fault"


class ApproachPolicy(StrEnum):
    CENTER = "bbox_center"
    PREDICTED = "predicted_center"
    FIXED_OFFSET = "fixed_offset"
    REGION_NEAREST = "region_nearest"


class LaunchReadiness(StrEnum):
    NOT_READY = "not_ready"
    VISUAL_ALIGNED_ESTIMATED = "visual_aligned_estimated"
    SOLID_LOCK_ESTIMATED = "solid_lock_estimated"
    CALIBRATION_PENDING = "calibration_pending"


@dataclass(frozen=True)
class ReticleObservation:
    """One observed (or explicitly unknown) cast landing indicator."""

    frame: FrameIdentity
    detected: bool
    state: ReticleState = ReticleState.UNKNOWN
    reticle_type: ReticleType = ReticleType.UNKNOWN
    position_norm: tuple[float, float] | None = None
    center_norm: tuple[float, float] | None = None
    bbox_norm: tuple[float, float, float, float] | None = None
    confidence: float = 0.0
    uncertainty_norm: float = 1.0
    observation_mono: float | None = None
    valid_until_mono: float | None = None
    provenance: tuple[str, ...] = ()
    rejection_reasons: tuple[str, ...] = ()
    candidate_count: int = 0
    track_id: str | None = None
    tracked: bool = False
    predicted_position_norm: tuple[float, float] | None = None
    state_confidence: float = 0.0
    geometry_score: float = 0.0
    classifier_label: str | None = None
    classifier_confidence: float = 0.0
    debug: dict[str, Any] = field(default_factory=dict)

    @property
    def identity_key(self) -> tuple[str, str, str]:
        return self.frame.identity_key

    @property
    def age_s(self) -> float:
        if self.observation_mono is None:
            return float("inf")
        return max(0.0, self.frame.decode_mono - self.observation_mono)

    @property
    def usable(self) -> bool:
        return bool(self.detected and self.position_norm is not None
                    and self.state is not ReticleState.UNKNOWN)

    def valid_at(self, now_mono: float, *, max_age_s: float = 0.35,
                 identity_key: tuple[str, str, str] | None = None
                 ) -> tuple[bool, str]:
        if not self.detected or self.position_norm is None:
            return False, "not_detected"
        if self.state is ReticleState.UNKNOWN:
            return False, "state_unknown"
        if identity_key is not None and self.frame.identity_key != identity_key:
            return False, "identity_changed"
        if not self.frame.tracking_time_allowed:
            return False, "frame_time_unverified"
        if now_mono + 1e-9 < self.frame.decode_mono:
            return False, "observation_from_future"
        if now_mono - self.frame.decode_mono > max_age_s:
            return False, "observation_stale"
        if (self.valid_until_mono is not None
                and now_mono > self.valid_until_mono):
            return False, "reticle_expired"
        return True, "ok"

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_RETICLE,
            "frame": self.frame.as_dict(),
            "detected": self.detected,
            "state": self.state.value,
            "reticle_type": self.reticle_type.value,
            "position_norm": (None if self.position_norm is None
                              else [_r(v) for v in self.position_norm]),
            "center_norm": (None if self.center_norm is None
                            else [_r(v) for v in self.center_norm]),
            "bbox_norm": (None if self.bbox_norm is None
                          else [_r(v) for v in self.bbox_norm]),
            "confidence": _r(self.confidence, 4),
            "state_confidence": _r(self.state_confidence, 4),
            "uncertainty_norm": _r(self.uncertainty_norm),
            "observation_mono": _r(self.observation_mono),
            "valid_until_mono": _r(self.valid_until_mono),
            "provenance": list(self.provenance),
            "rejection_reasons": list(self.rejection_reasons),
            "candidate_count": self.candidate_count,
            "track_id": self.track_id,
            "tracked": self.tracked,
            "predicted_position_norm": (
                None if self.predicted_position_norm is None
                else [_r(v) for v in self.predicted_position_norm]),
            "geometry_score": _r(self.geometry_score, 4),
            "classifier_label": self.classifier_label,
            "classifier_confidence": _r(self.classifier_confidence, 4),
            "debug": dict(self.debug),
            "age_s": _r(self.age_s),
            "usable": self.usable,
        }


@dataclass(frozen=True)
class AimRelation:
    """Fish↔reticle visual relation for one accredited joint observation."""

    valid: bool
    reason: str
    frame: FrameIdentity | None
    target_id: str | None
    reticle_state: ReticleState = ReticleState.UNKNOWN
    fish_position_norm: tuple[float, float] | None = None
    fish_bbox_norm: tuple[float, float, float, float] | None = None
    aim_point_norm: tuple[float, float] | None = None
    reticle_position_norm: tuple[float, float] | None = None
    error_norm: tuple[float, float] | None = None
    error_magnitude_norm: float | None = None
    correction_direction_norm: tuple[float, float] | None = None
    joint_uncertainty_norm: float | None = None
    alignment_quality: float = 0.0
    within_deadband: bool = False
    reticle_inside_target_region: bool = False
    policy: ApproachPolicy = ApproachPolicy.CENTER
    observation_mono: float | None = None
    valid_until_mono: float | None = None
    identity_key: tuple[str, str, str] | None = None
    notes: tuple[str, ...] = ()

    def valid_at(self, now_mono: float, *, max_age_s: float = 0.35,
                 identity_key: tuple[str, str, str] | None = None
                 ) -> tuple[bool, str]:
        if not self.valid:
            return False, self.reason
        if self.frame is None:
            return False, "no_frame"
        if identity_key is not None and self.identity_key != identity_key:
            return False, "identity_changed"
        if now_mono + 1e-9 < self.frame.decode_mono:
            return False, "observation_from_future"
        if now_mono - self.frame.decode_mono > max_age_s:
            return False, "relation_stale"
        if (self.valid_until_mono is not None
                and now_mono > self.valid_until_mono):
            return False, "relation_expired"
        return True, "ok"

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_RELATION,
            "valid": self.valid,
            "reason": self.reason,
            "frame_id": None if self.frame is None else self.frame.frame_id,
            "frame_seq": None if self.frame is None else self.frame.seq,
            "target_id": self.target_id,
            "reticle_state": self.reticle_state.value,
            "fish_position_norm": (None if self.fish_position_norm is None
                                   else [_r(v) for v in self.fish_position_norm]),
            "fish_bbox_norm": (None if self.fish_bbox_norm is None
                               else [_r(v) for v in self.fish_bbox_norm]),
            "aim_point_norm": (None if self.aim_point_norm is None
                               else [_r(v) for v in self.aim_point_norm]),
            "reticle_position_norm": (
                None if self.reticle_position_norm is None
                else [_r(v) for v in self.reticle_position_norm]),
            "error_norm": (None if self.error_norm is None
                           else [_r(v) for v in self.error_norm]),
            "error_magnitude_norm": _r(self.error_magnitude_norm),
            "correction_direction_norm": (
                None if self.correction_direction_norm is None
                else [_r(v) for v in self.correction_direction_norm]),
            "joint_uncertainty_norm": _r(self.joint_uncertainty_norm),
            "alignment_quality": _r(self.alignment_quality, 4),
            "within_deadband": self.within_deadband,
            "reticle_inside_target_region": self.reticle_inside_target_region,
            "policy": self.policy.value,
            "observation_mono": _r(self.observation_mono),
            "valid_until_mono": _r(self.valid_until_mono),
            "identity_key": (None if self.identity_key is None
                             else list(self.identity_key)),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class AimCorrection:
    """Declarative bounded correction (never an executed gesture)."""

    command_id: str
    direction_norm: tuple[float, float]
    magnitude_norm: float
    duration_ms: int
    trajectory: TouchTrajectory | None
    error_before_norm: tuple[float, float]
    expected_error_after_norm: tuple[float, float] | None = None
    confidence: float = 0.0
    valid_until_mono: float = 0.0
    reason: str = ""
    calibration: str = "provisional"
    gain_estimate: tuple[float, float] = (0.0, 0.0)
    attempt_index: int = 0

    @property
    def proposes_touch(self) -> bool:
        return self.trajectory is not None

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_CORRECTION,
            "command_id": self.command_id,
            "direction_norm": [_r(v) for v in self.direction_norm],
            "magnitude_norm": _r(self.magnitude_norm),
            "duration_ms": self.duration_ms,
            "trajectory": None if self.trajectory is None
            else self.trajectory.as_dict(),
            "error_before_norm": [_r(v) for v in self.error_before_norm],
            "expected_error_after_norm": (
                None if self.expected_error_after_norm is None
                else [_r(v) for v in self.expected_error_after_norm]),
            "confidence": _r(self.confidence, 4),
            "valid_until_mono": _r(self.valid_until_mono),
            "reason": self.reason,
            "calibration": self.calibration,
            "gain_estimate": [_r(v, 4) for v in self.gain_estimate],
            "attempt_index": self.attempt_index,
            "proposes_touch": self.proposes_touch,
            "means": "proposed_touch_trajectory",
        }


@dataclass(frozen=True)
class AimTimeline:
    """Lifecycle of one aiming touch (same F01 separation as P12.1)."""

    command_id: str
    phase: str
    proposed_mono: float
    sent_mono: float | None = None
    accepted_mono: float | None = None
    started_mono: float | None = None
    finished_mono: float | None = None
    finish_known: bool = False
    terminal_status: str = ""
    owner: TouchOwner = TouchOwner.AIM

    @property
    def active(self) -> bool:
        return self.phase in ("sent", "accepted", "started")

    def as_dict(self) -> dict:
        return {
            "command_id": self.command_id,
            "phase": self.phase,
            "proposed_mono": _r(self.proposed_mono),
            "sent_mono": _r(self.sent_mono),
            "accepted_mono": _r(self.accepted_mono),
            "started_mono": _r(self.started_mono),
            "finished_mono": _r(self.finished_mono),
            "finish_known": self.finish_known,
            "terminal_status": self.terminal_status,
            "active": self.active,
            "owner": self.owner.value,
        }


@dataclass(frozen=True)
class AimDecision:
    """Declarative output of the P14.1 controller for one evaluation."""

    state: AimState
    action: AimAction
    reason: str
    now_mono: float
    target_id: str | None = None
    frame_id: str | None = None
    relation: AimRelation | None = None
    correction: AimCorrection | None = None
    confidence: float = 0.0
    requires_new_observation: bool = True
    attempt_index: int = 0
    max_attempts: int = 0
    budget_remaining_s: float | None = None
    deadline_mono: float | None = None
    gain_estimate: tuple[float, float] = (0.0, 0.0)
    gain_evidence: int = 0
    corrections_applied: int = 0
    stable_observations: int = 0
    launch_readiness: LaunchReadiness = LaunchReadiness.NOT_READY
    physical_launch_authorized: bool = False
    timeline: AimTimeline | None = None
    transitions: tuple[dict, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def proposes_touch(self) -> bool:
        return self.action is AimAction.TOUCH and self.correction is not None

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_DECISION,
            "state": self.state.value,
            "action": self.action.value,
            "reason": self.reason,
            "now_mono": _r(self.now_mono),
            "target_id": self.target_id,
            "frame_id": self.frame_id,
            "relation": None if self.relation is None
            else self.relation.as_dict(),
            "correction": None if self.correction is None
            else self.correction.as_dict(),
            "confidence": _r(self.confidence, 4),
            "requires_new_observation": self.requires_new_observation,
            "attempt_index": self.attempt_index,
            "max_attempts": self.max_attempts,
            "budget_remaining_s": _r(self.budget_remaining_s, 3),
            "deadline_mono": _r(self.deadline_mono),
            "gain_estimate": [_r(v, 4) for v in self.gain_estimate],
            "gain_evidence": self.gain_evidence,
            "corrections_applied": self.corrections_applied,
            "stable_observations": self.stable_observations,
            "launch_readiness": self.launch_readiness.value,
            "physical_launch_authorized": self.physical_launch_authorized,
            "timeline": None if self.timeline is None
            else self.timeline.as_dict(),
            "transitions": list(self.transitions),
            "notes": list(self.notes),
            "proposes_touch": self.proposes_touch,
            "acceptance_is_movement_evidence": False,
        }


@dataclass(frozen=True)
class AimHandoff:
    """Stable output for P14.2 (launch phase).

    Visual preparation is represented, but a physical launch is never
    authorised while range/actuator calibration is pending.
    """

    now_mono: float
    available: bool
    frame: FrameIdentity | None
    target_id: str | None
    fish_detected: bool = False
    fish_tracked: bool = False
    fish_visible: bool = False
    reticle_detected: bool = False
    reticle_tracked: bool = False
    reticle_state: ReticleState = ReticleState.UNKNOWN
    residual_error_norm: tuple[float, float] | None = None
    residual_error_magnitude_norm: float | None = None
    alignment_estimated: bool = False
    stability: str = "unknown"
    uncertainty_norm: float | None = None
    reach_unknown: bool = True
    reach_potential: bool = False
    reach_accredited: bool = False
    actuator_state: str = "unknown"
    contact_state: str = "unknown"
    evidence_valid: bool = False
    evidence_age_s: float | None = None
    launch_readiness: LaunchReadiness = LaunchReadiness.NOT_READY
    physical_launch_authorized: bool = False
    valid_until_mono: float | None = None
    identity_key: tuple[str, str, str] | None = None
    unavailable_reason: str | None = None
    calibration_pending: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def available_at(self, now_mono: float, *, max_age_s: float = 0.35
                     ) -> tuple[bool, str]:
        if not self.available or not self.evidence_valid:
            return False, self.unavailable_reason or "not_available"
        if self.frame is None:
            return False, "no_frame"
        if now_mono + 1e-9 < self.frame.decode_mono:
            return False, "observation_from_future"
        if now_mono - self.frame.decode_mono > max_age_s:
            return False, "evidence_stale"
        if (self.valid_until_mono is not None
                and now_mono > self.valid_until_mono):
            return False, "handoff_expired"
        return True, "ok"

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_HANDOFF,
            "now_mono": _r(self.now_mono),
            "available": self.available,
            "available_at_consumption": self.available_at(self.now_mono)[0],
            "unavailable_reason": self.unavailable_reason,
            "frame": None if self.frame is None else self.frame.as_dict(),
            "target_id": self.target_id,
            "fish_detected": self.fish_detected,
            "fish_tracked": self.fish_tracked,
            "fish_visible": self.fish_visible,
            "reticle_detected": self.reticle_detected,
            "reticle_tracked": self.reticle_tracked,
            "reticle_state": self.reticle_state.value,
            "residual_error_norm": (
                None if self.residual_error_norm is None
                else [_r(v) for v in self.residual_error_norm]),
            "residual_error_magnitude_norm": _r(
                self.residual_error_magnitude_norm),
            "alignment_estimated": self.alignment_estimated,
            "stability": self.stability,
            "uncertainty_norm": _r(self.uncertainty_norm),
            "reach_unknown": self.reach_unknown,
            "reach_potential": self.reach_potential,
            "reach_accredited": self.reach_accredited,
            "actuator_state": self.actuator_state,
            "contact_state": self.contact_state,
            "evidence_valid": self.evidence_valid,
            "evidence_age_s": _r(self.evidence_age_s),
            "launch_readiness": self.launch_readiness.value,
            "physical_launch_authorized": self.physical_launch_authorized,
            "valid_until_mono": _r(self.valid_until_mono),
            "identity_key": (None if self.identity_key is None
                             else list(self.identity_key)),
            "calibration_pending": list(self.calibration_pending),
            "notes": list(self.notes),
            "diagnostics": dict(self.diagnostics),
        }


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def unit(v: tuple[float, float]) -> tuple[float, float]:
    mag = math.hypot(v[0], v[1])
    if mag <= 1e-12:
        return (0.0, 0.0)
    return (v[0] / mag, v[1] / mag)
