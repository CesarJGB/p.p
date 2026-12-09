"""Canonical P14.1 fine-aiming controller.

The controller is independent of the detector and of the Android actuator.  It
consumes a valid P12 ``P14Handoff``, a P11 ``PerceptionResult`` and one reticle
observation, and emits a declarative :class:`AimDecision` with a bounded touch
trajectory.  It never injects touch.

The loop is closed and bounded:

    acquire target -> confirm orientation -> locate reticle -> measure error
    -> propose correction -> wait for a *finished* gesture -> wait for an
    accredited post-gesture observation -> re-evaluate -> align or abstain.

It deliberately does not use PID/MPC: the plant is unknown, saturating and
possibly sign-inverted, so a bounded incremental controller with lightweight
signed-gain learning is the defensible starting point.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from typing import Any

from ..perception.types import AimTarget, PerceptionResult, SelectionStatus, TrackState
from ..trajectory import TouchOwner, TouchTrajectory
from ..orientation.types import (ActionPhase, ActionTimeline, P14Handoff,
                                 ResponseAdmission, vector_norm)
from .joystick import (JoystickConfig, TrajectoryStrategy,
                       trajectory_from_error)
from .relation import RelationConfig, compute_relation
from .types import (AimAction, AimCorrection, AimDecision, AimHandoff,
                    AimRelation, AimState, AimTimeline, LaunchReadiness,
                    ReticleObservation, ReticleState, clamp01)


@dataclass(frozen=True)
class AimConfig:
    # -- loop bounds -------------------------------------------------------
    max_attempts: int = 8
    max_corrections: int = 8
    time_budget_s: float = 8.0
    command_ttl_s: float = 0.35
    observation_timeout_s: float = 0.70
    recovery_grace_s: float = 0.60
    max_target_age_s: float = 0.35
    max_reticle_age_s: float = 0.35
    min_target_confidence: float = 0.32
    min_reticle_confidence: float = 0.32

    # -- alignment ---------------------------------------------------------
    deadband_norm: tuple[float, float] = (0.018, 0.016)
    exit_band_norm: tuple[float, float] = (0.038, 0.032)
    min_stable_observations: int = 2

    # -- correction shaping (provisional) ---------------------------------
    initial_gain_x: float = 0.25
    initial_gain_y: float = 0.25
    gain_alpha: float = 0.40
    min_abs_gain: float = 0.04
    max_abs_gain: float = 1.20
    gain_min_finger_norm: float = 0.008
    gain_min_shift_norm: float = 0.002
    max_step_norm: float = 0.12
    min_step_norm: float = 0.010
    probe_step_norm: float = 0.035
    correction_duration_ms: int = 260

    # -- failure / oscillation --------------------------------------------
    progress_epsilon_norm: float = 0.005
    no_progress_patience: int = 2
    opposite_patience: int = 2
    opposite_min_shift_norm: float = 0.003
    oscillation_window: int = 3
    oscillation_min_reversals: int = 2
    reorient_error_norm: float = 0.16
    max_target_misses: int = 2
    max_reticle_misses: int = 2

    # -- capture evidence (F01 analogue) ----------------------------------
    require_capture_evidence: bool = True
    capture_to_decode_bound_s: float | None = None
    min_post_action_evidence_s: float = 0.02
    max_handoff_age_s: float = 0.50

    #: P14 only acts while the caller explicitly reports this game state.
    allowed_world_states: tuple[str, ...] = ("aiming",)

    PROVISIONAL = (
        "initial_gain_x", "initial_gain_y", "max_step_norm",
        "probe_step_norm", "correction_duration_ms", "deadband_norm",
        "exit_band_norm", "reorient_error_norm", "time_budget_s",
        "observation_timeout_s")

    def as_dict(self) -> dict:
        return {
            "max_attempts": self.max_attempts,
            "max_corrections": self.max_corrections,
            "time_budget_s": self.time_budget_s,
            "command_ttl_s": self.command_ttl_s,
            "observation_timeout_s": self.observation_timeout_s,
            "recovery_grace_s": self.recovery_grace_s,
            "max_target_age_s": self.max_target_age_s,
            "max_reticle_age_s": self.max_reticle_age_s,
            "min_target_confidence": self.min_target_confidence,
            "min_reticle_confidence": self.min_reticle_confidence,
            "deadband_norm": list(self.deadband_norm),
            "exit_band_norm": list(self.exit_band_norm),
            "min_stable_observations": self.min_stable_observations,
            "initial_gain_x": self.initial_gain_x,
            "initial_gain_y": self.initial_gain_y,
            "gain_alpha": self.gain_alpha,
            "min_abs_gain": self.min_abs_gain,
            "max_abs_gain": self.max_abs_gain,
            "gain_min_finger_norm": self.gain_min_finger_norm,
            "gain_min_shift_norm": self.gain_min_shift_norm,
            "max_step_norm": self.max_step_norm,
            "min_step_norm": self.min_step_norm,
            "probe_step_norm": self.probe_step_norm,
            "correction_duration_ms": self.correction_duration_ms,
            "progress_epsilon_norm": self.progress_epsilon_norm,
            "no_progress_patience": self.no_progress_patience,
            "opposite_patience": self.opposite_patience,
            "opposite_min_shift_norm": self.opposite_min_shift_norm,
            "oscillation_window": self.oscillation_window,
            "oscillation_min_reversals": self.oscillation_min_reversals,
            "reorient_error_norm": self.reorient_error_norm,
            "max_target_misses": self.max_target_misses,
            "max_reticle_misses": self.max_reticle_misses,
            "require_capture_evidence": self.require_capture_evidence,
            "capture_to_decode_bound_s": self.capture_to_decode_bound_s,
            "min_post_action_evidence_s": self.min_post_action_evidence_s,
            "max_handoff_age_s": self.max_handoff_age_s,
            "allowed_world_states": list(self.allowed_world_states),
            "provisional": list(self.PROVISIONAL),
        }


class AimController:
    def __init__(self, config: AimConfig | None = None, *,
                 relation_config: RelationConfig | None = None,
                 joystick_config: JoystickConfig | None = None) -> None:
        self.config = config or AimConfig()
        self.relation_config = relation_config or RelationConfig(
            deadband_norm=self.config.deadband_norm,
            max_age_s=self.config.max_target_age_s,
            min_target_confidence=self.config.min_target_confidence,
            min_reticle_confidence=self.config.min_reticle_confidence)
        self.joystick = joystick_config or JoystickConfig(
            default_duration_ms=self.config.correction_duration_ms)
        self.state = AimState.WAITING_ORIENTATION
        self._stop_reason: str | None = None
        self._fault_reason: str | None = None
        self._started_mono: float | None = None
        #: Session-level budget: target switches may reset local progress but
        #: must not reset the whole aiming budget (otherwise switching targets
        #: could hide repeated failures indefinitely).
        self._session_started_mono: float | None = None
        self._total_attempts = 0
        self._total_corrections = 0
        self._target_id: str | None = None
        self._identity_key: tuple[str, str, str] | None = None
        self._attempts = 0
        self._corrections = 0
        self._gain = [self.config.initial_gain_x, self.config.initial_gain_y]
        self._gain_evidence = 0
        self._within_count = 0
        self._aligned = False
        self._no_progress = 0
        self._opposite = 0
        self._last_progress: bool | None = None
        self._target_misses = 0
        self._reticle_misses = 0
        self._recovering_since: float | None = None
        self._command_counter = 0
        self._proposed: AimCorrection | None = None
        self._pending: AimCorrection | None = None
        self._timeline: AimTimeline | None = None
        self._pre_action_seq: int | None = None
        self._pre_action_observation_mono: float | None = None
        self._pending_error_mag: float | None = None
        self._pending_required_shift: tuple[float, float] | None = None
        self._last_relation: AimRelation | None = None
        self._last_reticle: ReticleObservation | None = None
        self._last_perception: PerceptionResult | None = None
        self._last_handoff: P14Handoff | None = None
        self._last_decision: AimDecision | None = None
        self._last_error: tuple[float, float] | None = None
        self._error_history: list[tuple[float, float, float]] = []
        self._response_admissions: list[ResponseAdmission] = []
        self._transitions: list[dict] = []
        self._notes: list[str] = []
        self._actuator_state = "idle"
        self._contact_state = "up"
        self._last_now: float | None = None
        self._aligned_frame_id: str | None = None
        self._aligned_frame_seq: int | None = None
        self._aligned_observation_mono: float | None = None
        self._last_frame_id: str | None = None
        self._last_frame_seq: int | None = None
        self._last_observation_mono: float | None = None

    # -- lifecycle ---------------------------------------------------------
    def reset(self, *, reason: str = "reset") -> None:
        old = self.state
        self.state = AimState.WAITING_ORIENTATION
        self._stop_reason = None
        self._fault_reason = None
        self._started_mono = None
        self._session_started_mono = None
        self._total_attempts = 0
        self._total_corrections = 0
        self._target_id = None
        self._identity_key = None
        self._attempts = 0
        self._corrections = 0
        self._gain = [self.config.initial_gain_x, self.config.initial_gain_y]
        self._gain_evidence = 0
        self._within_count = 0
        self._aligned = False
        self._no_progress = 0
        self._opposite = 0
        self._last_progress = None
        self._target_misses = 0
        self._reticle_misses = 0
        self._recovering_since = None
        self._command_counter = 0
        self._proposed = None
        self._pending = None
        self._timeline = None
        self._pre_action_seq = None
        self._pre_action_observation_mono = None
        self._pending_error_mag = None
        self._pending_required_shift = None
        self._last_relation = None
        self._last_reticle = None
        self._last_perception = None
        self._last_handoff = None
        self._last_decision = None
        self._last_error = None
        self._error_history.clear()
        self._response_admissions.clear()
        self._transitions.clear()
        self._notes.clear()
        self._actuator_state = "idle"
        self._contact_state = "up"
        self._last_now = None
        self._aligned_frame_id = None
        self._aligned_frame_seq = None
        self._aligned_observation_mono = None
        self._last_frame_id = None
        self._last_frame_seq = None
        self._last_observation_mono = None
        self._record_transition(self.state, reason, 0.0, old=old)

    def stop(self, *, now_mono: float, reason: str = "stop_requested"
             ) -> AimDecision:
        self._stop_reason = reason
        self._cancel_pending(reason)
        self._set_state(AimState.STOPPED, reason, now_mono)
        return self._decision(AimAction.STOP, reason, now_mono,
                              requires_new=False)

    def fault(self, *, now_mono: float, reason: str) -> AimDecision:
        self._fault_reason = reason
        self._cancel_pending(reason)
        self._set_state(AimState.FAULT, reason, now_mono)
        return self._decision(AimAction.FAULT, reason, now_mono,
                              requires_new=False)

    def abstain(self, *, now_mono: float, reason: str) -> AimDecision:
        self._cancel_pending(reason)
        self._set_state(AimState.ABSTAINED, reason, now_mono)
        return self._decision(AimAction.ABSTAIN, reason, now_mono,
                              requires_new=True)

    def resume(self, *, now_mono: float, reason: str = "orientation_realigned"
               ) -> None:
        """Resume after P12 reoriented; all prior alignment is invalidated."""
        self._cancel_pending(reason)
        self._aligned = False
        self._within_count = 0
        self._recovering_since = None
        self._target_misses = 0
        self._reticle_misses = 0
        if self.state in (AimState.REORIENTATION_REQUEST,
                          AimState.WAITING_ORIENTATION,
                          AimState.RETICLE_RECOVERY,
                          AimState.TARGET_RECOVERY,
                          AimState.REEVALUATION):
            self._set_state(AimState.WAITING_ORIENTATION, reason, now_mono)

    # -- main entry --------------------------------------------------------
    def update(self, *, now_mono: float | None = None,
               perception: PerceptionResult | None = None,
               handoff: P14Handoff | None = None,
               reticle: ReticleObservation | None = None,
               world_state: Any = "unknown",
               stop: bool = False) -> AimDecision:
        now = float(now_mono if now_mono is not None else time.monotonic())
        self._last_now = now
        if stop:
            return self.stop(now_mono=now, reason="stop_requested")
        if self.state is AimState.STOPPED:
            return self._decision(AimAction.STOP,
                                  self._stop_reason or "stopped", now)
        if self.state is AimState.FAULT:
            return self._decision(AimAction.FAULT,
                                  self._fault_reason or "fault", now)
        if self.state is AimState.ABSTAINED:
            return self._decision(AimAction.ABSTAIN,
                                  self._last_decision.reason
                                  if self._last_decision else "abstained",
                                  now)
        if self.state is AimState.REORIENTATION_REQUEST:
            return self._decision(AimAction.REQUEST_REORIENTATION,
                                  "awaiting_p12_reorientation", now,
                                  relation=self._last_relation,
                                  requires_new=True)
        state_value = str(getattr(world_state, "value", world_state))
        if state_value not in self.config.allowed_world_states:
            return self.abstain(now_mono=now,
                                reason=f"state_not_aimable:{state_value}")
        self._last_perception = perception
        self._last_handoff = handoff
        self._last_reticle = reticle

        # -- P12 handoff must be valid *now* ------------------------------
        if handoff is None:
            self._set_state(AimState.WAITING_ORIENTATION,
                            "no_handoff", now)
            return self._decision(AimAction.WAIT_ORIENTATION,
                                  "no_handoff", now, requires_new=True)
        if (self._identity_key is not None
                and handoff.identity_key is not None
                and handoff.identity_key != self._identity_key):
            self.reset(reason="identity_changed")
            self._identity_key = handoff.identity_key
        if self._identity_key is None and handoff.identity_key is not None:
            self._identity_key = handoff.identity_key
        valid_handoff = handoff.consume(
            now, max_observation_age_s=self.config.max_handoff_age_s)
        if not valid_handoff.available:
            return self._handle_handoff_unavailable(valid_handoff, now)
        if valid_handoff.target_id is None:
            return self._handle_handoff_unavailable(valid_handoff, now)
        if perception is None or perception.target is None:
            return self._handle_target_missing(now, "no_perception_target")
        target = perception.target
        if target.target_id != valid_handoff.target_id:
            return self._handle_target_missing(now, "handoff_target_mismatch")

        # -- target episode ----------------------------------------------
        if self._target_id is None:
            self._target_id = target.target_id
            self._started_mono = now
            if self._session_started_mono is None:
                self._session_started_mono = now
            self._set_state(AimState.TARGET_ACQUISITION,
                            "target_acquired", now)
        elif target.target_id != self._target_id:
            self._target_id = target.target_id
            self._attempts = 0
            self._corrections = 0
            self._no_progress = 0
            self._opposite = 0
            self._within_count = 0
            self._aligned = False
            self._pending = None
            self._proposed = None
            # The new target gets its own local progress window, but the
            # session time/attempts/corrections budgets are preserved.
            self._started_mono = now
            self._set_state(AimState.TARGET_ACQUISITION,
                            "target_switched", now)

        # -- reticle presence --------------------------------------------
        if reticle is None or not reticle.detected:
            return self._handle_reticle_missing(now, "reticle_not_detected")
        ok, why = reticle.valid_at(
            now, max_age_s=self.config.max_reticle_age_s,
            identity_key=target.frame.identity_key)
        if not ok:
            return self._handle_reticle_missing(now, why)
        self._reticle_misses = 0
        frame = reticle.frame
        if (self._last_frame_id == frame.frame_id
                or (self._last_frame_seq is not None
                    and frame.seq <= self._last_frame_seq)):
            return self._decision(
                AimAction.WAIT_OBSERVATION, "observation_not_new", now,
                relation=self._last_relation, requires_new=True,
                notes=(f"frame={frame.frame_id}", f"seq={frame.seq}"))
        if (self._last_observation_mono is not None
                and frame.decode_mono <= self._last_observation_mono + 1e-9):
            return self._decision(
                AimAction.WAIT_OBSERVATION, "observation_out_of_order", now,
                relation=self._last_relation, requires_new=True)
        self._last_frame_id = frame.frame_id
        self._last_frame_seq = frame.seq
        self._last_observation_mono = frame.decode_mono

        # -- joint relation ----------------------------------------------
        relation = compute_relation(
            target, reticle, now_mono=now, config=self.relation_config,
            identity_key=self._identity_key)
        self._last_relation = relation
        if not relation.valid:
            return self._handle_relation_invalid(relation, now)
        if relation.error_norm is None:
            return self._handle_relation_invalid(relation, now)
        self._last_error = relation.error_norm
        self._error_history.append((now, relation.error_norm[0],
                                    relation.error_norm[1]))
        if len(self._error_history) > 12:
            del self._error_history[:-12]

        # -- pending gesture: consume only accredited responses ----------
        if self._pending is not None:
            outcome = self._consume_pending(relation, reticle, now)
            if outcome is not None:
                return outcome

        # -- alignment with hysteresis -----------------------------------
        if self._aligned and self._inside_exit_band(relation):
            return self._emit_aligned(relation, now, stable=True)
        if self._aligned:
            self._aligned = False
            self._within_count = 0
            self._started_mono = now
            self._set_state(AimState.ERROR_EVALUATION,
                            "left_alignment_band", now)

        if self._inside_deadband(relation):
            self._within_count += 1
            if self._within_count >= self.config.min_stable_observations:
                self._aligned = True
                self._attempts = 0
                self._no_progress = 0
                self._opposite = 0
                self._started_mono = now
                self._aligned_frame_id = relation.frame.frame_id \
                    if relation.frame is not None else None
                self._aligned_frame_seq = relation.frame.seq \
                    if relation.frame is not None else None
                self._aligned_observation_mono = relation.observation_mono
                self._set_state(AimState.ALIGNED_ESTIMATED,
                                "alignment_stabilized", now)
                return self._emit_aligned(relation, now, stable=True)
            self._set_state(AimState.ERROR_EVALUATION,
                            "alignment_candidate", now)
            return self._decision(
                AimAction.HOLD, "confirm_alignment", now,
                relation=relation, requires_new=True,
                notes=(f"within={self._within_count}/"
                       f"{self.config.min_stable_observations}",))
        self._within_count = 0

        # -- bounded abandonment -----------------------------------------
        session_ref = self._session_started_mono or self._started_mono
        if session_ref is not None and (
                now - session_ref > self.config.time_budget_s):
            return self.abstain(now_mono=now, reason="time_budget_exhausted")
        if self._total_attempts >= self.config.max_attempts:
            return self.abstain(now_mono=now, reason="max_attempts")
        if self._total_corrections >= self.config.max_corrections:
            return self.abstain(now_mono=now, reason="max_corrections")
        if self._opposite >= self.config.opposite_patience:
            return self.abstain(now_mono=now,
                                reason="opposite_aim_response")
        if self._no_progress >= self.config.no_progress_patience:
            return self.abstain(now_mono=now, reason="no_progress")
        if self._oscillating():
            return self.abstain(now_mono=now, reason="oscillation_detected")

        # -- reorientation request ---------------------------------------
        if self._should_reorient(relation):
            self._set_state(AimState.REORIENTATION_REQUEST,
                            "correction_outside_fine_range", now)
            return self._decision(
                AimAction.REQUEST_REORIENTATION,
                "reorient_camera_for_coarse_error", now,
                relation=relation, requires_new=True,
                notes=(f"error={relation.error_magnitude_norm:.3f} > "
                       f"reorient_error_norm={self.config.reorient_error_norm}",
                       "P14 releases touch ownership; P12 must reorient"))
        if (reticle.state is ReticleState.RED
                and relation.error_magnitude_norm is not None
                and relation.error_magnitude_norm
                > max(self.config.deadband_norm) * 2):
            # Red means the landing point is invalid water; move it back
            # toward the fish rather than declaring alignment.
            pass

        # -- propose bounded correction ----------------------------------
        self._set_state(AimState.ERROR_EVALUATION,
                        "evaluating_visual_error", now)
        correction = self._build_correction(relation, reticle, now)
        self._proposed = correction
        self._set_state(AimState.CORRECTION_READY,
                        "correction_proposed", now)
        return self._decision(
            AimAction.TOUCH, correction.reason, now,
            relation=relation, correction=correction,
            requires_new=False,
            notes=("proposed finger trajectory; not executed",
                   "acceptance is not indicator movement"))

    # -- action bookkeeping ------------------------------------------------
    def note_action_sent(self, command_id: str, *, now_mono: float,
                         execution: Any = None) -> AimDecision:
        now = float(now_mono)
        if self.state in (AimState.STOPPED, AimState.FAULT,
                          AimState.ABSTAINED):
            return self._decision(
                AimAction.STOP if self.state is AimState.STOPPED
                else AimAction.FAULT if self.state is AimState.FAULT
                else AimAction.ABSTAIN,
                self._stop_reason or self._fault_reason or "not_acting", now)
        if self._proposed is None or self._proposed.command_id != command_id:
            return self._decision(
                AimAction.WAIT_OBSERVATION, "command_not_proposed", now,
                requires_new=True)
        command = self._proposed
        self._proposed = None
        if now > command.valid_until_mono:
            self._timeline = AimTimeline(
                command_id=command.command_id, phase="expired",
                proposed_mono=command.valid_until_mono
                - self.config.command_ttl_s,
                sent_mono=now, terminal_status="expired_before_send")
            self._actuator_state = "expired"
            return self._decision(
                AimAction.WAIT_OBSERVATION, "command_expired_before_send",
                now, requires_new=True,
                notes=("expired trajectory never creates contact",))
        phase = "sent"
        accepted = started = finished = None
        finish_known = False
        terminal = ""
        status = getattr(execution, "status", None)
        status_value = getattr(status, "value", status)
        if execution is not None:
            self._actuator_state = str(status_value)
            if hasattr(execution, "contact_state"):
                self._contact_state = str(getattr(execution, "contact_state"))
            if status_value in ("rejected", "expired", "busy"):
                self._timeline = AimTimeline(
                    command_id=command.command_id,
                    phase=("expired" if status_value == "expired"
                           else "rejected"),
                    proposed_mono=command.valid_until_mono
                    - self.config.command_ttl_s,
                    sent_mono=now, terminal_status=str(status_value))
                return self._decision(
                    AimAction.WAIT_OBSERVATION,
                    f"command_{status_value}", now, requires_new=True,
                    notes=("backend did not execute",))
            if status_value in ("stopped",):
                return self.stop(now_mono=now, reason="actuator_stopped")
            if status_value in ("fault",):
                return self.fault(now_mono=now, reason="actuator_fault")
            accepted = now
            started = getattr(execution, "started_mono", None)
            finished = getattr(execution, "ended_mono", None)
            finish_known = finished is not None
            terminal = str(status_value)
            phase = "finished" if finish_known else "accepted"
        self._timeline = AimTimeline(
            command_id=command.command_id, phase=phase,
            proposed_mono=now, sent_mono=now, accepted_mono=accepted,
            started_mono=started, finished_mono=finished,
            finish_known=finish_known, terminal_status=terminal,
            owner=TouchOwner.AIM)
        self._attempts += 1
        self._corrections += 1
        self._total_attempts += 1
        self._total_corrections += 1
        self._pending = command
        self._pending_error_mag = vector_norm(command.error_before_norm)
        self._pending_required_shift = (
            -command.error_before_norm[0], -command.error_before_norm[1])
        self._pre_action_seq = (self._last_relation.frame.seq
                                if self._last_relation is not None
                                and self._last_relation.frame is not None
                                else None)
        self._pre_action_observation_mono = (
            self._last_relation.observation_mono
            if self._last_relation is not None else None)
        self._set_state(AimState.ACTION_PENDING, "action_sent", now)
        self._set_state(AimState.AWAITING_OBSERVATION,
                        "waiting_for_finished_gesture", now)
        return self._decision(
            AimAction.WAIT_OBSERVATION, "awaiting_new_observation", now,
            requires_new=True,
            notes=("gesture finish is not inferred from acceptance"
                   if not finish_known else
                   "gesture finished; waiting for accredited observation",))

    def note_action_finished(self, command_id: str, *, now_mono: float,
                             status: str = "completed") -> None:
        if self._timeline is None or self._timeline.command_id != command_id:
            return
        if self._timeline.phase in ("sent", "accepted", "started"):
            self._timeline = replace(
                self._timeline, phase="finished",
                started_mono=self._timeline.started_mono or self._timeline.sent_mono,
                finished_mono=float(now_mono), finish_known=True,
                terminal_status=status)

    def note_action_result(self, result: Any, *, now_mono: float) -> None:
        """Merge a backend terminal result; no finish is invented."""
        status = getattr(result, "status", None)
        status_value = str(getattr(status, "value", status))
        self._actuator_state = status_value
        if hasattr(result, "contact_state"):
            self._contact_state = str(getattr(result, "contact_state"))
        if (self._timeline is not None
                and self._timeline.command_id == getattr(result,
                                                         "command_id", "")):
            if status_value in ("executed", "completed"):
                ended = getattr(result, "ended_mono", None)
                self._timeline = replace(
                    self._timeline, phase="finished",
                    accepted_mono=self._timeline.accepted_mono
                    or float(now_mono),
                    started_mono=getattr(result, "started_mono", None)
                    or self._timeline.started_mono,
                    finished_mono=ended, finish_known=ended is not None,
                    terminal_status=status_value,
                    owner=TouchOwner.AIM)
            elif status_value == "stopped":
                self.stop(now_mono=now_mono, reason="actuator_stopped")
            elif status_value == "fault":
                self.fault(now_mono=now_mono, reason="actuator_fault")

    def _cancel_pending(self, reason: str) -> None:
        self._pending = None
        self._proposed = None
        if self._timeline is not None and self._timeline.active:
            self._timeline = replace(
                self._timeline, phase="cancelled", terminal_status=reason,
                finish_known=False)

    # -- pending response --------------------------------------------------
    def _consume_pending(self, relation: AimRelation,
                         reticle: ReticleObservation,
                         now: float) -> AimDecision | None:
        timeline = self._timeline
        if timeline is None:
            self._pending = None
            return self._decision(AimAction.WAIT_OBSERVATION,
                                  "action_timeline_missing", now)
        reference = (timeline.finished_mono if timeline.finish_known else
                     (timeline.started_mono or timeline.accepted_mono
                      or timeline.sent_mono))
        if reference is not None and (
                now - reference > self.config.observation_timeout_s):
            return self.abstain(now_mono=now,
                                reason=("observation_timeout"
                                        if timeline.finish_known
                                        else "gesture_finish_unknown"))
        if not timeline.finish_known:
            return self._decision(
                AimAction.WAIT_OBSERVATION, "gesture_finish_unknown", now,
                relation=relation, requires_new=True,
                notes=("no visual response is consumed while the gesture "
                       "may still be active or its end is unknown",))
        admission = self._admit_response(relation, reticle, now)
        self._response_admissions.append(admission)
        if len(self._response_admissions) > 24:
            del self._response_admissions[:-24]
        if not admission.admitted:
            return self._decision(
                AimAction.WAIT_OBSERVATION, admission.reason, now,
                relation=relation, requires_new=True,
                notes=(f"response_rejected:{admission.reason}",
                       "no gain learned from unaccredited observation"))
        self._evaluate_response(relation)
        self._pending = None
        self._pending_error_mag = None
        self._pending_required_shift = None
        self._set_state(AimState.REEVALUATION,
                        "accredited_post_action_observation", now)
        return None

    def _admit_response(self, relation: AimRelation,
                        reticle: ReticleObservation,
                        now: float) -> ResponseAdmission:
        timeline = self._timeline
        assert timeline is not None
        frame = relation.frame
        finished = timeline.finished_mono
        base = dict(command_id=timeline.command_id,
                    frame_id=(frame.frame_id if frame is not None else None),
                    frame_seq=(frame.seq if frame is not None else None),
                    decode_mono=(frame.decode_mono if frame is not None
                                 else None),
                    finished_mono=finished)

        def reject(reason: str, evidence: str = "unknown",
                   capture: float | None = None) -> ResponseAdmission:
            return ResponseAdmission(False, reason, evidence=evidence,
                                     capture_mono=capture, **base)

        if frame is None:
            return reject("no_relation_frame")
        if finished is None:
            return reject("gesture_finish_unknown")
        if now + 1e-9 < finished:
            return reject("gesture_still_active")
        pending = self._pending
        if pending is None:
            return reject("pending_missing")
        if frame.identity_key != self._identity_key:
            return reject("identity_changed_during_action")
        if relation.target_id != self._target_id:
            return reject("target_changed_during_action")
        if reticle.state in (ReticleState.UNKNOWN, ReticleState.NONE):
            return reject("reticle_state_unknown")
        if (self._pre_action_seq is not None
                and frame.seq <= self._pre_action_seq):
            return reject("frame_not_newer_than_pre_action")
        if (self._pre_action_observation_mono is not None
                and frame.decode_mono <= self._pre_action_observation_mono + 1e-9):
            return reject("frame_not_newer_than_pre_action")
        if not frame.tracking_time_allowed:
            return reject("frame_time_unverified")
        if finished + self.config.min_post_action_evidence_s > frame.decode_mono:
            return reject("decode_before_finish_margin")
        capture = None
        source = getattr(frame, "capture_time_source", "unknown")
        if getattr(frame, "capture_mono", None) is not None and source in (
                "verified", "capture_clock", "replay_clock",
                "simulation_clock"):
            capture = float(frame.capture_mono)
            if capture <= finished + 1e-9:
                return reject("captured_during_or_before_action",
                              evidence=source, capture=capture)
            offset = capture - finished
            if offset + 1e-9 < self.config.min_post_action_evidence_s:
                return reject("capture_margin_too_small", evidence=source,
                              capture=capture)
            return ResponseAdmission(True, "capture_after_finish",
                                     evidence=source, capture_mono=capture,
                                     offset_s=offset, **base)
        bound = getattr(frame, "max_capture_to_decode_s", None)
        if bound is None:
            bound = self.config.capture_to_decode_bound_s
        if bound is not None and math.isfinite(float(bound)) and float(bound) >= 0:
            earliest = frame.decode_mono - float(bound)
            if earliest <= finished + 1e-9:
                return reject("possible_capture_during_action",
                              evidence="bounded_capture_to_decode")
            return ResponseAdmission(True, "bounded_capture_after_finish",
                                     evidence="bounded_capture_to_decode",
                                     offset_s=earliest - finished, **base)
        if not self.config.require_capture_evidence:
            return ResponseAdmission(True, "capture_evidence_waived",
                                     evidence="waiver", **base)
        return reject("capture_time_unverified")

    def _evaluate_response(self, relation: AimRelation) -> None:
        if self._pending is None or relation.error_magnitude_norm is None:
            return
        trajectory = self._pending.trajectory
        finger = (0.0, 0.0)
        if trajectory is not None:
            finger = trajectory.delta_norm
        expected = self._pending.expected_error_after_norm
        # Gain: indicator displacement / finger displacement.  Only this
        # accredited joint relation may teach it.
        before = (self._pending.error_before_norm[0],
                  self._pending.error_before_norm[1])
        after = relation.error_norm
        if after is None:
            return
        observed_shift = (after[0] - before[0], after[1] - before[1])
        self._learn_gain(finger, observed_shift)
        opposite_detected = False
        required = self._pending_required_shift
        if required is not None:
            if (abs(required[0]) >= self.config.opposite_min_shift_norm
                    and abs(observed_shift[0]) >= self.config.opposite_min_shift_norm
                    and required[0] * observed_shift[0] < 0):
                opposite_detected = True
            if (abs(required[1]) >= self.config.opposite_min_shift_norm
                    and abs(observed_shift[1]) >= self.config.opposite_min_shift_norm
                    and required[1] * observed_shift[1] < 0):
                opposite_detected = True
        residual = relation.error_magnitude_norm
        progress = bool(self._pending_error_mag is not None
                        and residual < self._pending_error_mag
                        - self.config.progress_epsilon_norm)
        if required is not None:
            toward = (observed_shift[0] * required[0]
                      + observed_shift[1] * required[1])
            if toward > self.config.progress_epsilon_norm:
                progress = True
        self._last_progress = progress
        if progress:
            self._no_progress = 0
            self._opposite = 0
        elif opposite_detected:
            self._opposite += 1
            self._no_progress = 0
        else:
            self._no_progress += 1

    def _learn_gain(self, finger: tuple[float, float],
                    observed: tuple[float, float]) -> None:
        alpha = self.config.gain_alpha
        for axis in (0, 1):
            if abs(finger[axis]) < self.config.gain_min_finger_norm:
                continue
            if abs(observed[axis]) < self.config.gain_min_shift_norm:
                continue
            candidate = observed[axis] / finger[axis]
            if not math.isfinite(candidate):
                continue
            mag = abs(candidate)
            if mag < self.config.min_abs_gain or mag > self.config.max_abs_gain:
                continue
            self._gain[axis] = (alpha * candidate
                                + (1.0 - alpha) * self._gain[axis])
            self._gain_evidence += 1

    # -- decision helpers --------------------------------------------------
    def _handle_handoff_unavailable(self, handoff: P14Handoff,
                                    now: float) -> AimDecision:
        reason = handoff.unavailable_reason or "handoff_unavailable"
        if "target" in reason:
            return self._handle_target_missing(now, reason)
        if reason == "orientation_action_active":
            return self._decision(
                AimAction.WAIT_ORIENTATION, reason, now,
                requires_new=True,
                notes=("orientation owns the touch; P14.1 must wait",))
        if handoff.state.value in ("aligned", "evaluating",
                                   "correction_ready", "reevaluating"):
            return self._decision(
                AimAction.WAIT_ORIENTATION, "orientation_not_ready", now,
                requires_new=True)
        self._set_state(AimState.WAITING_ORIENTATION, reason, now)
        return self._decision(AimAction.WAIT_ORIENTATION, reason, now,
                              requires_new=True)

    def _handle_target_missing(self, now: float, reason: str) -> AimDecision:
        self._cancel_pending(f"target_missing:{reason}")
        self._target_misses += 1
        self._aligned = False
        self._within_count = 0
        if self._recovering_since is None:
            self._recovering_since = now
        if self._target_misses > self.config.max_target_misses and (
                now - self._recovering_since > self.config.recovery_grace_s):
            return self.abstain(now_mono=now, reason=f"target_lost:{reason}")
        self._set_state(AimState.TARGET_RECOVERY, reason, now)
        return self._decision(
            AimAction.RECOVER_TARGET, f"recovering_target:{reason}", now,
            requires_new=True,
            notes=(f"misses={self._target_misses}/"
                   f"{self.config.max_target_misses}",))

    def _handle_reticle_missing(self, now: float, reason: str) -> AimDecision:
        self._cancel_pending(f"reticle_missing:{reason}")
        self._reticle_misses += 1
        self._aligned = False
        self._within_count = 0
        if self._recovering_since is None:
            self._recovering_since = now
        if self._reticle_misses > self.config.max_reticle_misses and (
                now - self._recovering_since > self.config.recovery_grace_s):
            return self.abstain(now_mono=now, reason=f"reticle_lost:{reason}")
        self._set_state(AimState.RETICLE_RECOVERY, reason, now)
        return self._decision(
            AimAction.RECOVER_RETICLE, f"recovering_reticle:{reason}", now,
            requires_new=True,
            notes=(f"misses={self._reticle_misses}/"
                   f"{self.config.max_reticle_misses}",))

    def _handle_relation_invalid(self, relation: AimRelation,
                                 now: float) -> AimDecision:
        reason = relation.reason
        if "target" in reason:
            return self._handle_target_missing(now, reason)
        if "reticle" in reason:
            return self._handle_reticle_missing(now, reason)
        self._set_state(AimState.ERROR_EVALUATION, reason, now)
        return self._decision(AimAction.HOLD, reason, now,
                              relation=relation, requires_new=True)

    def _inside_deadband(self, relation: AimRelation) -> bool:
        if relation.error_norm is None:
            return False
        if relation.reticle_state not in (ReticleState.SOLID,
                                          ReticleState.MISS):
            return False
        dx, dy = relation.error_norm
        return (abs(dx) <= self.config.deadband_norm[0]
                and abs(dy) <= self.config.deadband_norm[1])

    def _inside_exit_band(self, relation: AimRelation) -> bool:
        if relation.reticle_state not in (ReticleState.SOLID,
                                          ReticleState.MISS):
            return False
        ok, _ = relation.valid_at(
            now=(self._last_now or 0.0),
            max_age_s=self.config.max_target_age_s,
            identity_key=self._identity_key)
        if not ok:
            return False
        if relation.error_norm is None:
            return False
        dx, dy = relation.error_norm
        return (abs(dx) <= self.config.exit_band_norm[0]
                and abs(dy) <= self.config.exit_band_norm[1])

    def _emit_aligned(self, relation: AimRelation, now: float, *,
                      stable: bool) -> AimDecision:
        solid = relation.reticle_state is ReticleState.SOLID
        readiness = (LaunchReadiness.SOLID_LOCK_ESTIMATED if solid
                     else LaunchReadiness.VISUAL_ALIGNED_ESTIMATED)
        self._set_state(AimState.ALIGNED_ESTIMATED,
                        "alignment_stabilized" if stable else "aligned",
                        now)
        return self._decision(
            AimAction.ALIGNED, "visual_alignment_estimated", now,
            relation=relation, requires_new=False,
            launch_readiness=readiness,
            notes=("geometric alignment only",
                   "solid lock is a visual state, not a valid cast",
                   "physical launch is not authorised"))

    def _should_reorient(self, relation: AimRelation) -> bool:
        if relation.error_magnitude_norm is None:
            return False
        if relation.error_magnitude_norm <= self.config.reorient_error_norm:
            return False
        # A red landing point with a large error is better fixed by camera
        # orientation than by saturating the indicator stick.
        return relation.reticle_state is ReticleState.RED or (
            abs(relation.error_norm[0]) > self.config.reorient_error_norm * 0.9)

    def _oscillating(self) -> bool:
        window = self._error_history[-self.config.oscillation_window:]
        if len(window) < self.config.oscillation_window:
            return False
        reversals = 0
        last_sign = 0
        for _, ex, _ey in window:
            sign = 1 if ex > self.config.progress_epsilon_norm else (
                -1 if ex < -self.config.progress_epsilon_norm else 0)
            if sign and last_sign and sign != last_sign:
                reversals += 1
            if sign:
                last_sign = sign
        return reversals >= self.config.oscillation_min_reversals

    def _build_correction(self, relation: AimRelation,
                          reticle: ReticleObservation,
                          now: float) -> AimCorrection:
        assert relation.error_norm is not None
        self._command_counter += 1
        gain = (self._gain[0], self._gain[1])
        max_step = (self.config.probe_step_norm if self._gain_evidence == 0
                    else self.config.max_step_norm)
        frame = relation.frame
        assert frame is not None
        valid_until = min(now + self.config.command_ttl_s,
                          frame.decode_mono + self.config.max_target_age_s)
        if self._gain_evidence == 0:
            reason = "probe_unverified_gain"
            strategy = TrajectoryStrategy.MICRO_STEP
        else:
            reason = "proportional_correction"
            strategy = TrajectoryStrategy.TWO_PHASE
        trajectory = trajectory_from_error(
            relation.error_norm, config=self.joystick,
            action_id=f"aim-{self._command_counter:04d}",
            created_mono=now, valid_until_mono=valid_until,
            session_id=frame.session_id, geometry_id=frame.geometry_id,
            epoch_id=frame.epoch_id, gain=gain,
            duration_ms=self.config.correction_duration_ms,
            max_step_norm=max_step, strategy=strategy,
            owner=TouchOwner.AIM)
        expected_shift = (-trajectory.delta_norm[0] * gain[0],
                          -trajectory.delta_norm[1] * gain[1])
        expected_after = (relation.error_norm[0] + expected_shift[0],
                          relation.error_norm[1] + expected_shift[1])
        confidence = self._confidence(relation, reticle)
        return AimCorrection(
            command_id=trajectory.action_id,
            direction_norm=(-1.0 if relation.error_norm[0] > 0 else 1.0
                            if relation.error_norm[0] < 0 else 0.0,
                            -1.0 if relation.error_norm[1] > 0 else 1.0
                            if relation.error_norm[1] < 0 else 0.0),
            magnitude_norm=math.hypot(*trajectory.delta_norm),
            duration_ms=trajectory.duration_ms,
            trajectory=trajectory,
            error_before_norm=relation.error_norm,
            expected_error_after_norm=expected_after,
            confidence=confidence,
            valid_until_mono=valid_until,
            reason=reason,
            calibration=("unverified" if self._gain_evidence == 0
                         else "partially_observed"),
            gain_estimate=gain,
            attempt_index=self._attempts + 1)

    def _confidence(self, relation: AimRelation,
                    reticle: ReticleObservation) -> float:
        base = 0.45 * clamp01(reticle.confidence)
        base += 0.25 * clamp01(relation.alignment_quality)
        base += 0.20 * min(1.0, self._gain_evidence / 2.0)
        if relation.reticle_state is ReticleState.SOLID:
            base += 0.10
        if self._gain_evidence == 0:
            base = min(base, 0.50)
        return clamp01(base)

    # -- output ------------------------------------------------------------
    def _decision(self, action: AimAction, reason: str, now: float, *,
                  relation: AimRelation | None = None,
                  correction: AimCorrection | None = None,
                  requires_new: bool = True,
                  launch_readiness: LaunchReadiness | None = None,
                  notes: tuple[str, ...] = ()) -> AimDecision:
        remaining = None
        session_ref = self._session_started_mono or self._started_mono
        if session_ref is not None:
            remaining = max(0.0, self.config.time_budget_s
                            - (now - session_ref))
        target = self._last_perception.target if (
            self._last_perception is not None) else None
        frame = relation.frame if relation is not None else (
            target.frame if target is not None else None)
        decision = AimDecision(
            state=self.state, action=action, reason=reason, now_mono=now,
            target_id=(self._target_id if self._target_id is not None
                       else (target.target_id if target is not None else None)),
            frame_id=(frame.frame_id if frame is not None else None),
            relation=relation or self._last_relation,
            correction=correction,
            confidence=(correction.confidence if correction is not None
                        else self._confidence(
                            self._last_relation or _empty_relation(),
                            self._last_reticle or _empty_reticle())),
            requires_new_observation=requires_new,
            attempt_index=self._attempts,
            max_attempts=self.config.max_attempts,
            budget_remaining_s=remaining,
            deadline_mono=(session_ref + self.config.time_budget_s
                           if session_ref is not None else None),
            gain_estimate=(self._gain[0], self._gain[1]),
            gain_evidence=self._gain_evidence,
            corrections_applied=self._corrections,
            stable_observations=self._within_count,
            launch_readiness=(launch_readiness or
                              LaunchReadiness.NOT_READY),
            physical_launch_authorized=False,
            timeline=self._timeline,
            transitions=tuple(dict(t) for t in self._transitions[-8:]),
            notes=tuple(notes) + tuple(self._notes[-3:]))
        self._last_decision = decision
        return decision

    def _set_state(self, state: AimState, reason: str, now: float) -> None:
        if state is self.state:
            return
        old = self.state
        self.state = state
        self._record_transition(state, reason, now, old=old)

    def _record_transition(self, state: AimState, reason: str, now: float,
                           old: AimState | None = None) -> None:
        if old is None:
            old = self.state
        self._transitions.append({
            "from": old.value, "to": state.value, "reason": reason,
            "at_mono": round(float(now), 6)})
        if len(self._transitions) > 64:
            del self._transitions[:32]

    # -- P14.2 contract ----------------------------------------------------
    def handoff(self, *, now_mono: float,
                actuator_state: str | None = None,
                contact_state: str | None = None) -> AimHandoff:
        now = float(now_mono)
        relation = self._last_relation
        reticle = self._last_reticle
        target = self._last_perception.target if (
            self._last_perception is not None) else None
        evidence_valid = False
        reason = None
        if relation is None:
            reason = "no_relation"
        else:
            evidence_valid, why = relation.valid_at(
                now, max_age_s=self.config.max_target_age_s,
                identity_key=self._identity_key)
            if not evidence_valid:
                reason = why
        actu = actuator_state or self._actuator_state
        contact = contact_state or self._contact_state
        aligned = self.state is AimState.ALIGNED_ESTIMATED and evidence_valid
        solid = bool(aligned and relation is not None
                     and relation.reticle_state is ReticleState.SOLID)
        readiness = (LaunchReadiness.SOLID_LOCK_ESTIMATED if solid else
                     LaunchReadiness.VISUAL_ALIGNED_ESTIMATED if aligned else
                     LaunchReadiness.NOT_READY)
        valid_until = None
        if relation is not None and relation.valid_until_mono is not None:
            valid_until = min(now + self.config.max_handoff_age_s,
                              relation.valid_until_mono)
        return AimHandoff(
            now_mono=now, available=bool(evidence_valid and target is not None
                                         and self._target_id is not None),
            frame=(relation.frame if relation is not None else
                   (target.frame if target is not None else None)),
            target_id=self._target_id,
            fish_detected=target is not None,
            fish_tracked=bool(target is not None
                              and target.track_state is TrackState.CONFIRMED),
            fish_visible=bool(evidence_valid and target is not None),
            reticle_detected=bool(reticle is not None and reticle.detected),
            reticle_tracked=bool(reticle is not None and reticle.tracked),
            reticle_state=(reticle.state if reticle is not None
                           else ReticleState.UNKNOWN),
            residual_error_norm=(relation.error_norm
                                 if evidence_valid and relation is not None
                                 else None),
            residual_error_magnitude_norm=(
                relation.error_magnitude_norm
                if evidence_valid and relation is not None else None),
            alignment_estimated=aligned,
            stability=("stable" if aligned else
                       ("unstable" if self._corrections > 0
                        and self._pending is not None else "unknown")),
            uncertainty_norm=(relation.joint_uncertainty_norm
                              if evidence_valid and relation is not None
                              else None),
            reach_unknown=True, reach_potential=False,
            reach_accredited=False,
            actuator_state=actu, contact_state=contact,
            evidence_valid=evidence_valid,
            evidence_age_s=(max(0.0, now - relation.frame.decode_mono)
                            if relation is not None and relation.frame
                            is not None else None),
            launch_readiness=readiness,
            physical_launch_authorized=False,
            valid_until_mono=valid_until,
            identity_key=self._identity_key,
            unavailable_reason=(None if evidence_valid else
                                (reason or "no_current_relation")),
            calibration_pending=(
                "indicator_gain_x", "indicator_gain_y",
                "indicator_saturation_radius", "fish_aim_point_policy",
                "solid_ring_semantics", "cast_range_model",
                "indicator_reaction_latency"),
            notes=("visual alignment is not a valid cast",
                   "solid lock is not reachability",
                   "physical launch requires P14.2 and calibration"),
            diagnostics={
                "state": self.state.value,
                "attempts": self._attempts,
                "total_attempts": self._total_attempts,
                "corrections": self._corrections,
                "total_corrections": self._total_corrections,
                "session_started_mono": self._session_started_mono,
                "gain_estimate": [round(v, 4) for v in self._gain],
                "gain_evidence": self._gain_evidence,
                "timeline": (None if self._timeline is None
                             else self._timeline.as_dict()),
                "response_admissions": [a.as_dict() for a in
                                        self._response_admissions[-4:]],
            })

    # -- diagnostics -------------------------------------------------------
    @property
    def attempts(self) -> int:
        return self._attempts

    @property
    def corrections(self) -> int:
        return self._corrections

    @property
    def gain_estimate(self) -> tuple[float, float]:
        return (self._gain[0], self._gain[1])

    @property
    def gain_evidence(self) -> int:
        return self._gain_evidence

    @property
    def transitions(self) -> tuple[dict, ...]:
        return tuple(dict(t) for t in self._transitions)

    @property
    def last_decision(self) -> AimDecision | None:
        return self._last_decision


def _empty_relation() -> AimRelation:
    return AimRelation(valid=False, reason="no_relation", frame=None,
                       target_id=None)


def _empty_reticle() -> ReticleObservation:
    from ..perception.types import FrameIdentity
    return ReticleObservation(
        frame=FrameIdentity(frame_id="none", seq=-1, session_id="",
                            geometry_id="", epoch_id="", decode_mono=0.0,
                            width=0, height=0, time_valid=False,
                            temporal_provenance="unknown"),
        detected=False, confidence=0.0, uncertainty_norm=1.0)
