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
from dataclasses import dataclass, field, replace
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


class ActionPhase(StrEnum):
    PROPOSED = "proposed"
    SENT = "sent"
    ACCEPTED = "accepted"
    STARTED = "started"
    FINISHED = "finished"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    FAILED = "failed"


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
class ActionTimeline:
    """Explicit lifecycle of one touch gesture (P12.1 F01).

    The old controller collapsed "sent", "accepted" and "finished" into a
    single pending flag.  This record keeps them separate so a visual frame
    can only be treated as a *response* when the gesture is provably finished
    and the frame is provably later than that finish.

    ``finish_known`` is false until the backend reports a terminal result with
    an explicit ``ended_mono``.  Acceptance of a command is never a finish.
    """

    command_id: str
    phase: "ActionPhase"
    proposed_mono: float
    sent_mono: float | None = None
    accepted_mono: float | None = None
    started_mono: float | None = None
    finished_mono: float | None = None
    terminal_status: str = ""
    finish_known: bool = False
    source: str = "controller"

    @property
    def active(self) -> bool:
        return self.phase in (ActionPhase.SENT, ActionPhase.ACCEPTED,
                              ActionPhase.STARTED)

    @property
    def terminal(self) -> bool:
        return self.phase in (ActionPhase.FINISHED, ActionPhase.REJECTED,
                              ActionPhase.EXPIRED, ActionPhase.CANCELLED,
                              ActionPhase.FAILED)

    @property
    def completed_with_contact(self) -> bool:
        return (self.phase is ActionPhase.FINISHED
                and self.finish_known
                and self.terminal_status in ("executed", "completed"))

    def with_execution(self, execution: "DragExecutionResult",
                       *, now_mono: float) -> "ActionTimeline":
        status = execution.status
        if status in (DragStatus.REJECTED, DragStatus.EXPIRED,
                      DragStatus.BUSY):
            phase = (ActionPhase.EXPIRED if status is DragStatus.EXPIRED
                     else ActionPhase.REJECTED)
            return replace(self, phase=phase,
                           terminal_status=status.value,
                           accepted_mono=self.accepted_mono,
                           source=execution.delivery)
        if status is DragStatus.STOPPED:
            return replace(self, phase=ActionPhase.CANCELLED,
                           terminal_status=status.value,
                           finished_mono=execution.ended_mono,
                           finish_known=execution.ended_mono is not None,
                           source=execution.delivery)
        if status is DragStatus.FAULT:
            return replace(self, phase=ActionPhase.FAILED,
                           terminal_status=status.value,
                           finished_mono=execution.ended_mono,
                           finish_known=execution.ended_mono is not None,
                           source=execution.delivery)
        if status is DragStatus.ACCEPTED:
            # Acceptance is not start and definitely not finish.
            return replace(self, phase=ActionPhase.ACCEPTED,
                           accepted_mono=now_mono,
                           terminal_status=status.value,
                           source=execution.delivery)
        # EXECUTED (or a backend-specific terminal success): a finish is only
        # accredited when the backend supplied its end instant.
        return replace(
            self, phase=ActionPhase.FINISHED,
            accepted_mono=self.accepted_mono or now_mono,
            started_mono=(execution.started_mono
                          if execution.started_mono is not None
                          else self.started_mono),
            finished_mono=execution.ended_mono,
            finish_known=execution.ended_mono is not None,
            terminal_status=status.value, source=execution.delivery)

    def as_dict(self) -> dict:
        return {
            "command_id": self.command_id,
            "phase": self.phase.value,
            "proposed_mono": _r(self.proposed_mono),
            "sent_mono": _r(self.sent_mono),
            "accepted_mono": _r(self.accepted_mono),
            "started_mono": _r(self.started_mono),
            "finished_mono": _r(self.finished_mono),
            "terminal_status": self.terminal_status,
            "finish_known": self.finish_known,
            "active": self.active,
            "terminal": self.terminal,
            "completed_with_contact": self.completed_with_contact,
            "source": self.source,
        }


@dataclass(frozen=True)
class ResponseAdmission:
    """Result of the F01 temporal gate for one perceived frame."""

    admitted: bool
    reason: str
    command_id: str | None = None
    frame_id: str | None = None
    frame_seq: int | None = None
    decode_mono: float | None = None
    finished_mono: float | None = None
    capture_mono: float | None = None
    evidence: str = "unknown"
    offset_s: float | None = None

    def as_dict(self) -> dict:
        return {
            "admitted": self.admitted,
            "reason": self.reason,
            "command_id": self.command_id,
            "frame_id": self.frame_id,
            "frame_seq": self.frame_seq,
            "decode_mono": _r(self.decode_mono),
            "finished_mono": _r(self.finished_mono),
            "capture_mono": _r(self.capture_mono),
            "evidence": self.evidence,
            "offset_s": _r(self.offset_s),
        }


@dataclass(frozen=True)
class P14Handoff:
    """Package handed from P12 to P14 (fine aiming).

    P12.1 F02: visibility, centring and stability are **not** copied from
    history.  Every field that can enable P14 is re-evaluated both when the
    handoff is built (``OrientationController.handoff``) and when it is
    consumed (:meth:`available_at` / :meth:`consume`).  A historical ALIGNED
    state therefore cannot enable aiming after target loss, identity change,
    STOP, FAULT or expiry.

    The booleans remain distinct: a visible, centred fish is not necessarily
    reachable, and P12 has no calibrated cast-range model.  ``reticle_aligned``
    is always ``unknown`` in P12 (no reticle detector is used here); P14 owns
    that evidence.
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
    # -- P12.1 F02 explicit availability --------------------------------
    available: bool = False
    unavailable_reason: str | None = "not_evaluated"
    available_until_mono: float | None = None
    observation_mono: float | None = None
    identity_key: tuple[str, str, str] | None = None
    session_id: str | None = None
    geometry_id: str | None = None
    epoch_id: str | None = None
    target_observation_mono: float | None = None
    target_valid_until_mono: float | None = None
    alignment_evidence_status: str = "none"  # current | historical | none
    alignment_valid_until_mono: float | None = None
    alignment_frame_id: str | None = None
    alignment_frame_seq: int | None = None
    historical_alignment: AlignmentEvidence | None = None
    handoff_id: str | None = None

    @property
    def can_enable_aiming(self) -> bool:
        """Whether this *snapshot* may enable P14 (no re-evaluation)."""
        return bool(self.available and self.fish_visible
                    and self.target_id
                    and self.alignment_evidence_status == "current")

    def available_at(self, now_mono: float, *,
                     max_observation_age_s: float | None = None
                     ) -> tuple[bool, str]:
        """Re-evaluate availability at consumption time (P12.1 F02)."""
        try:
            now = float(now_mono)
        except (TypeError, ValueError):
            return False, "invalid_now"
        if not math.isfinite(now):
            return False, "invalid_now"
        if self.unavailable_reason and not self.available:
            return False, self.unavailable_reason
        if not self.available:
            return False, self.unavailable_reason or "unavailable"
        if self.state in (OrientationState.STOPPED, OrientationState.FAULT,
                          OrientationState.ABSTAINED,
                          OrientationState.RECOVERING,
                          OrientationState.WAITING_TARGET):
            return False, f"state_{self.state.value}"
        if self.identity_key is None:
            return False, "identity_missing"
        if (self.session_id is not None
                and self.identity_key[0] != self.session_id):
            return False, "session_changed"
        if (self.geometry_id is not None
                and self.identity_key[1] != self.geometry_id):
            return False, "geometry_changed"
        if (self.epoch_id is not None
                and self.identity_key[2] != self.epoch_id):
            return False, "epoch_changed"
        if self.target_id is None or not self.fish_visible:
            return False, "target_not_current"
        if self.available_until_mono is not None and now > self.available_until_mono:
            return False, "handoff_expired"
        if self.target_valid_until_mono is not None and now > self.target_valid_until_mono:
            return False, "target_expired"
        if self.observation_mono is not None:
            if now + 1e-9 < self.observation_mono:
                return False, "observation_from_future"
            if (max_observation_age_s is not None
                    and now - self.observation_mono > max_observation_age_s):
                return False, "observation_too_old"
        if (self.alignment_evidence_status == "current"
                and self.alignment_valid_until_mono is not None
                and now > self.alignment_valid_until_mono):
            return False, "alignment_expired"
        return True, "ok"

    def consume(self, now_mono: float, *,
                max_observation_age_s: float | None = None) -> "P14Handoff":
        """Return a copy whose enabling fields are valid *now* or cleared."""
        ok, reason = self.available_at(
            now_mono, max_observation_age_s=max_observation_age_s)
        if ok:
            return replace(self, now_mono=float(now_mono),
                           unavailable_reason=None)
        return replace(
            self, now_mono=float(now_mono), available=False,
            unavailable_reason=reason, fish_visible=False,
            visually_centered=False, stability="unknown",
            alignment=None, alignment_evidence_status="none",
            historical_alignment=self.alignment or self.historical_alignment,
            reticle_aligned="unknown",
            notes=tuple(self.notes) + (f"consumed_unavailable:{reason}",))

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
            "available": self.available,
            "available_at_consumption": self.available_at(self.now_mono)[0],
            "unavailable_reason": self.unavailable_reason,
            "can_enable_aiming": self.can_enable_aiming,
            "available_until_mono": _r(self.available_until_mono),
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
            "alignment_evidence_status": self.alignment_evidence_status,
            "alignment_valid_until_mono": _r(self.alignment_valid_until_mono),
            "alignment_frame_id": self.alignment_frame_id,
            "alignment_frame_seq": self.alignment_frame_seq,
            "historical_alignment": (
                None if self.historical_alignment is None
                else self.historical_alignment.as_dict()),
            "identity": dict(self.identity),
            "identity_key": (None if self.identity_key is None
                             else list(self.identity_key)),
            "session_id": self.session_id,
            "geometry_id": self.geometry_id,
            "epoch_id": self.epoch_id,
            "observation_mono": _r(self.observation_mono),
            "target_observation_mono": _r(self.target_observation_mono),
            "target_valid_until_mono": _r(self.target_valid_until_mono),
            "abstain_reason": self.abstain_reason,
            "calibration_pending": list(self.calibration_pending),
            "parameters": dict(self.parameters),
            "notes": list(self.notes),
            "handoff_id": self.handoff_id,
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