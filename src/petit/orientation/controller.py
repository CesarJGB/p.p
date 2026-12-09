"""Canonical autonomous camera-orientation controller (P12).

The controller is independent of the detector and of the touch actuator.  It
consumes a P11 ``PerceptionResult`` plus an optional
:class:`~petit.orientation.types.CameraMotionEstimate` and emits declarative
:class:`~petit.orientation.types.OrientationDecision` objects.

Design rules encoded here:

* only a *new, actionable* observation can change the estimate or consume an
  attempt;
* accepting a drag command is never treated as evidence of camera movement;
* the loop is incremental and bounded (attempts, time, no-progress patience,
  opposite-response patience);
* the controller abstains when evidence is insufficient instead of guessing;
* alignment means "the fish is inside the configured visual region for
  consecutive fresh observations", never "the fish is reachable" nor "the
  reticle is confirmed on the fish".

Touch→scene gain is unknown a priori.  The controller starts from a labelled
provisional hypothesis, performs a bounded first probe, and only refines the
signed gain from an observed background displacement (never from the
actuator's acknowledgement).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from typing import Any

from ..perception.types import (AimTarget, PerceptionResult, SelectionStatus,
                                TrackState)
from .types import (ActionPhase, ActionTimeline, AlignmentEvidence,
                    CameraMotionEstimate, DragCommand, DragExecutionResult,
                    DragStatus, OrientationAction, OrientationDecision,
                    OrientationState, P14Handoff, ResponseAdmission,
                    VisualSpace, aim_roi, vector_norm)


@dataclass(frozen=True)
class OrientationConfig:
    # -- loop bounds -------------------------------------------------------
    max_attempts: int = 6
    time_budget_s: float = 8.0
    command_ttl_s: float = 0.45
    observation_timeout_s: float = 0.90
    recovery_grace_s: float = 0.90
    max_target_age_s: float = 0.90
    min_target_confidence: float = 0.35
    min_stabilization_observations: int = 2

    # -- P12.1 F01: temporal accreditation of visual responses ------------
    #: A frame may only be used as action response when its capture instant is
    #: provably after the gesture finish.  ``capture_mono`` (verified) or a
    #: measured capture→decode bound are required.  ``decode_mono`` alone is
    #: never accepted: it is the decoder-return instant, not the capture.
    require_capture_evidence: bool = True
    #: Measured upper bound of decode_mono - capture_mono, if an integrator
    #: knows it.  ``None`` means "not measured" and no bound is invented.
    capture_to_decode_bound_s: float | None = None
    #: Extra margin applied to a verified capture instant, never used to infer
    #: capture time from a decode instant.
    min_post_action_evidence_s: float = 0.02

    # -- P12.1 F02: handoff availability ----------------------------------
    max_handoff_age_s: float = 0.90
    handoff_alignment_max_age_s: float = 0.90

    # -- action shaping (provisional; physical calibration pending) --------
    max_step_norm: float = 0.14
    max_step_vector_norm: float = 0.16
    min_step_norm: float = 0.018
    probe_step_norm: float = 0.055
    drag_duration_ms: int = 260
    drag_zone_norm: tuple[float, float, float, float] = (0.30, 0.24, 0.78, 0.68)
    drag_origin_norm: tuple[float, float] = (0.55, 0.44)

    # -- gain learning (scene shift per unit finger displacement) ----------
    initial_gain_x: float = -1.0
    initial_gain_y: float = -1.0
    gain_alpha: float = 0.45
    min_abs_gain: float = 0.18
    max_abs_gain: float = 4.0
    gain_min_command_norm: float = 0.025
    gain_min_shift_norm: float = 0.004

    # -- progress / oscillation -------------------------------------------
    progress_epsilon_norm: float = 0.008
    progress_shift_epsilon_norm: float = 0.006
    no_progress_patience: int = 2
    opposite_patience: int = 2
    opposite_min_shift_norm: float = 0.004

    # -- allowed game states (E03 vocabulary) ------------------------------
    allowed_world_states: tuple[str, ...] = ("free_confirmed", "rod_equipped")

    #: Every value below depends on game/touch behaviour not measured in P12.
    PROVISIONAL = (
        "initial_gain_x", "initial_gain_y", "drag_duration_ms",
        "max_step_norm", "probe_step_norm", "drag_zone_norm",
        "drag_origin_norm", "observation_timeout_s", "time_budget_s",
        "recovery_grace_s", "deadband_norm", "desired_center_norm",
        "capture_to_decode_bound_s", "min_post_action_evidence_s",
        "max_handoff_age_s", "handoff_alignment_max_age_s")

    def as_dict(self) -> dict:
        return {
            "max_attempts": self.max_attempts,
            "time_budget_s": self.time_budget_s,
            "command_ttl_s": self.command_ttl_s,
            "observation_timeout_s": self.observation_timeout_s,
            "recovery_grace_s": self.recovery_grace_s,
            "max_target_age_s": self.max_target_age_s,
            "min_target_confidence": self.min_target_confidence,
            "min_stabilization_observations": self.min_stabilization_observations,
            "require_capture_evidence": self.require_capture_evidence,
            "capture_to_decode_bound_s": self.capture_to_decode_bound_s,
            "min_post_action_evidence_s": self.min_post_action_evidence_s,
            "max_handoff_age_s": self.max_handoff_age_s,
            "handoff_alignment_max_age_s": self.handoff_alignment_max_age_s,
            "max_step_norm": self.max_step_norm,
            "max_step_vector_norm": self.max_step_vector_norm,
            "min_step_norm": self.min_step_norm,
            "probe_step_norm": self.probe_step_norm,
            "drag_duration_ms": self.drag_duration_ms,
            "drag_zone_norm": list(self.drag_zone_norm),
            "drag_origin_norm": list(self.drag_origin_norm),
            "initial_gain_x": self.initial_gain_x,
            "initial_gain_y": self.initial_gain_y,
            "gain_alpha": self.gain_alpha,
            "min_abs_gain": self.min_abs_gain,
            "max_abs_gain": self.max_abs_gain,
            "gain_min_command_norm": self.gain_min_command_norm,
            "gain_min_shift_norm": self.gain_min_shift_norm,
            "progress_epsilon_norm": self.progress_epsilon_norm,
            "progress_shift_epsilon_norm": self.progress_shift_epsilon_norm,
            "no_progress_patience": self.no_progress_patience,
            "opposite_patience": self.opposite_patience,
            "opposite_min_shift_norm": self.opposite_min_shift_norm,
            "allowed_world_states": list(self.allowed_world_states),
            "provisional": list(self.PROVISIONAL),
        }


class OrientationController:
    def __init__(self, config: OrientationConfig | None = None, *,
                 visual_space: VisualSpace | None = None) -> None:
        self.config = config or OrientationConfig()
        base = visual_space or VisualSpace()
        self.space = replace(
            base, drag_zone_norm=self.config.drag_zone_norm,
            drag_origin_norm=self.config.drag_origin_norm)
        self.state = OrientationState.WAITING_TARGET
        self._stop_reason: str | None = None
        self._fault_reason: str | None = None
        self._started_mono: float | None = None
        self._target_id: str | None = None
        self._identity_key: tuple[str, str, str] | None = None
        self._attempts = 0
        self._pending: DragCommand | None = None
        self._pending_error_mag: float | None = None
        self._pending_required_shift: tuple[float, float] | None = None
        self._pending_sent_mono: float | None = None
        self._last_execution: DragExecutionResult | None = None
        self._last_frame_id: str | None = None
        self._last_seq: int | None = None
        self._last_observation_mono: float | None = None
        self._last_target: AimTarget | None = None
        self._last_position: tuple[float, float] | None = None
        self._last_predicted: tuple[float, float] | None = None
        self._last_error: tuple[float, float] | None = None
        self._last_motion: CameraMotionEstimate | None = None
        self._last_perception: PerceptionResult | None = None
        self._last_decision: OrientationDecision | None = None
        self._gain = [self.config.initial_gain_x, self.config.initial_gain_y]
        self._gain_evidence = 0
        self._within_count = 0
        self._aligned = False
        self._recovering_since: float | None = None
        self._no_progress = 0
        self._opposite = 0
        self._last_progress: bool | None = None
        self._command_counter = 0
        self._transitions: list[dict] = []
        self._notes: list[str] = []
        self._proposed_command: DragCommand | None = None
        self._last_alignment: AlignmentEvidence | None = None
        # P12.1 F01: separated action lifecycle.
        self._timeline: ActionTimeline | None = None
        self._pre_action_seq: int | None = None
        self._pre_action_observation_mono: float | None = None
        self._response_admissions: list[ResponseAdmission] = []
        # P12.1 F02: alignment provenance.
        self._alignment_at_mono: float | None = None
        self._alignment_valid_until: float | None = None
        self._alignment_frame_id: str | None = None
        self._alignment_frame_seq: int | None = None
        self._alignment_identity_key: tuple[str, str, str] | None = None

    # -- lifecycle ---------------------------------------------------------
    def reset(self, *, reason: str = "reset") -> None:
        old_state = self.state
        self.state = OrientationState.WAITING_TARGET
        self._stop_reason = None
        self._fault_reason = None
        self._started_mono = None
        self._target_id = None
        self._identity_key = None
        self._attempts = 0
        self._pending = None
        self._pending_error_mag = None
        self._pending_required_shift = None
        self._pending_sent_mono = None
        self._last_execution = None
        self._last_frame_id = None
        self._last_seq = None
        self._last_observation_mono = None
        self._last_target = None
        self._last_position = None
        self._last_predicted = None
        self._last_error = None
        self._last_motion = None
        self._last_perception = None
        self._last_decision = None
        self._gain = [self.config.initial_gain_x, self.config.initial_gain_y]
        self._gain_evidence = 0
        self._within_count = 0
        self._aligned = False
        self._recovering_since = None
        self._no_progress = 0
        self._opposite = 0
        self._last_progress = None
        self._command_counter = 0
        self._transitions.clear()
        self._notes.clear()
        self._proposed_command = None
        self._last_alignment = None
        self._timeline = None
        self._pre_action_seq = None
        self._pre_action_observation_mono = None
        self._response_admissions.clear()
        self._alignment_at_mono = None
        self._alignment_valid_until = None
        self._alignment_frame_id = None
        self._alignment_frame_seq = None
        self._alignment_identity_key = None
        self._record_transition(OrientationState.WAITING_TARGET, reason, 0.0,
                                old=old_state)

    def stop(self, *, now_mono: float, reason: str = "stop_requested"
             ) -> OrientationDecision:
        self._stop_reason = reason
        self._cancel_timeline(reason, now_mono)
        self._pending = None
        self._proposed_command = None
        self._set_state(OrientationState.STOPPED, reason, now_mono)
        return self._decision(OrientationAction.STOP, reason, now_mono,
                              requires_new=False)

    def fault(self, *, now_mono: float, reason: str
              ) -> OrientationDecision:
        self._fault_reason = reason
        self._cancel_timeline(reason, now_mono)
        self._pending = None
        self._proposed_command = None
        self._set_state(OrientationState.FAULT, reason, now_mono)
        return self._decision(OrientationAction.FAULT, reason, now_mono,
                              requires_new=False)

    def abstain(self, *, now_mono: float, reason: str
                ) -> OrientationDecision:
        self._cancel_timeline(reason, now_mono)
        self._pending = None
        self._proposed_command = None
        self._set_state(OrientationState.ABSTAINED, reason, now_mono)
        return self._decision(OrientationAction.ABSTAIN, reason, now_mono,
                              requires_new=True)

    # -- main entry --------------------------------------------------------
    def update(self, perception: PerceptionResult | None, *,
               now_mono: float | None = None,
               motion: CameraMotionEstimate | None = None,
               world_state: Any = "unknown",
               stop: bool = False) -> OrientationDecision:
        now = float(now_mono if now_mono is not None else time.monotonic())
        if stop:
            return self.stop(now_mono=now, reason="stop_requested")
        if self.state is OrientationState.STOPPED:
            return self._decision(OrientationAction.STOP,
                                  self._stop_reason or "stopped", now)
        if self.state is OrientationState.FAULT:
            return self._decision(OrientationAction.FAULT,
                                  self._fault_reason or "fault", now)
        if self.state is OrientationState.ABSTAINED:
            # Terminal for this episode; the caller may reset() explicitly.
            return self._decision(OrientationAction.ABSTAIN,
                                  self._last_decision.reason
                                  if self._last_decision else "abstained",
                                  now, requires_new=True)

        state_value = getattr(world_state, "value", world_state)
        state_value = str(state_value)
        if state_value not in self.config.allowed_world_states:
            self._pending = None
            self._proposed_command = None
            self._set_state(OrientationState.ABSTAINED,
                            f"state_not_orientable:{state_value}", now)
            return self._decision(
                OrientationAction.ABSTAIN,
                "state_not_orientable", now, requires_new=False,
                notes=(f"world_state={state_value}",
                       "orientation never acts during cast/bite/reel"))

        if perception is None:
            return self._handle_unusable(now, "no_perception")

        self._last_perception = perception
        if (self._identity_key is not None
                and perception.frame.identity_key != self._identity_key):
            # A new session/geometry/epoch invalidates the old target and the
            # pending action.  Start a fresh episode rather than carrying a
            # stale decision into the new stream.
            self.reset(reason="identity_changed")
            self._identity_key = perception.frame.identity_key
        ok, why = self._actionable(perception, now)
        if not ok:
            return self._handle_unusable(now, why)
        self._recovering_since = None

        frame = perception.frame
        target = perception.target
        assert target is not None
        if (not self._is_new_observation(frame)):
            # Duplicate/old observation: no decision may be based on it.
            return self._decision(
                OrientationAction.WAIT_OBSERVATION,
                "observation_not_new", now, requires_new=True,
                notes=(f"frame={frame.frame_id}", f"seq={frame.seq}"))

        if self._identity_key is not None and frame.identity_key != self._identity_key:
            self.reset(reason="identity_changed")
        self._identity_key = frame.identity_key

        if target.track_state is not TrackState.CONFIRMED:
            return self._handle_unusable(now, "target_not_confirmed")
        if target.confidence < self.config.min_target_confidence:
            return self._handle_unusable(now, "target_confidence_low")

        if self._target_id is None:
            self._target_id = target.target_id
            self._started_mono = now
            self._set_state(OrientationState.TARGET_ACQUIRED,
                            "target_acquired", now)
        elif target.target_id != self._target_id:
            # P11 switched identity.  Keep learned gain, restart the attempt
            # budget: this is a different fish, not a failed correction.
            self._target_id = target.target_id
            self._attempts = 0
            self._no_progress = 0
            self._opposite = 0
            self._within_count = 0
            self._aligned = False
            self._pending = None
            self._pending_required_shift = None
            self._pending_error_mag = None
            self._pending_sent_mono = None
            self._proposed_command = None
            self._started_mono = now
            self._set_state(OrientationState.TARGET_ACQUIRED,
                            "target_switched", now)

        self._observe(target, frame.decode_mono, motion)
        self._last_frame_id = frame.frame_id
        self._last_seq = frame.seq
        self._last_observation_mono = frame.decode_mono
        self._last_motion = motion

        # -- response to a pending action (P12.1 F01) ---------------------
        if self._pending is not None:
            return self._consume_pending_response(
                target=target, frame=frame, motion=motion, now=now)

        # -- stable alignment does not consume the correction budget ------
        if self._aligned and self.space.within(target.position_norm,
                                               exit_band=True):
            alignment = self._alignment(target, frame.decode_mono)
            self._last_alignment = alignment
            reason = ("aligned_stable" if alignment.band == "deadband"
                      else "aligned_hysteresis")
            return self._decision(
                OrientationAction.ALIGNED, reason, now,
                requires_new=False, alignment=alignment,
                notes=("residual inside configured alignment band",
                       "hysteresis band is wider than the centred deadband",
                       "reachability not claimed"))
        if self._aligned:
            # Drift: a new correction episode starts with a fresh budget.
            self._aligned = False
            self._within_count = 0
            self._started_mono = now
            self._set_state(OrientationState.EVALUATING,
                            "left_alignment_band", now)

        # -- bounded abandonment ------------------------------------------
        if self._started_mono is not None and (
                now - self._started_mono > self.config.time_budget_s):
            return self.abstain(now_mono=now, reason="time_budget_exhausted")
        if self._attempts >= self.config.max_attempts:
            return self.abstain(now_mono=now, reason="max_attempts")
        if self._opposite >= self.config.opposite_patience:
            return self.abstain(now_mono=now,
                                reason="opposite_camera_response")
        if self._no_progress >= self.config.no_progress_patience:
            return self.abstain(now_mono=now, reason="no_progress")

        # -- alignment with hysteresis ------------------------------------
        alignment = self._alignment(target, frame.decode_mono)
        self._last_alignment = alignment
        if self.space.within(target.position_norm):
            self._within_count += 1
            if (self._within_count
                    >= self.config.min_stabilization_observations):
                self._aligned = True
                # Alignment closes the current correction episode.  A later
                # drift starts a fresh attempt budget; the global time budget
                # still bounds the whole orientation session.
                self._attempts = 0
                self._no_progress = 0
                self._opposite = 0
                self._started_mono = now
                self._set_state(OrientationState.ALIGNED,
                                "alignment_stabilized", now)
                return self._decision(
                    OrientationAction.ALIGNED, "alignment_estimated", now,
                    requires_new=False, alignment=alignment,
                    notes=("estimated visual centring only",
                           "reticle not visually confirmed"))
            self._set_state(OrientationState.EVALUATING,
                            "alignment_candidate", now)
            return self._decision(
                OrientationAction.HOLD, "confirm_alignment", now,
                requires_new=True, alignment=alignment,
                notes=(f"within={self._within_count}/"
                       f"{self.config.min_stabilization_observations}",))
        else:
            self._within_count = 0

        # -- propose a bounded incremental correction ----------------------
        self._set_state(OrientationState.EVALUATING,
                        "evaluating_visual_error", now)
        if self._attempts >= self.config.max_attempts:
            return self.abstain(now_mono=now, reason="max_attempts")
        command = self._build_command(target, now)
        self._proposed_command = command
        self._set_state(OrientationState.CORRECTION_READY,
                        "correction_proposed", now)
        confidence = self._confidence(target, motion)
        return self._decision(
            OrientationAction.DRAG,
            command.reason, now, requires_new=False,
            command=command, confidence=confidence,
            notes=("proposed finger trajectory; not executed",
                   "acceptance is not movement evidence"))

    # -- action bookkeeping ------------------------------------------------
    def note_action_sent(self, command: DragCommand, *,
                         now_mono: float,
                         execution: DragExecutionResult | None = None
                         ) -> OrientationDecision:
        now = float(now_mono)
        if self.state in (OrientationState.STOPPED, OrientationState.FAULT,
                          OrientationState.ABSTAINED):
            return self._decision(
                OrientationAction.STOP
                if self.state is OrientationState.STOPPED
                else OrientationAction.FAULT
                if self.state is OrientationState.FAULT
                else OrientationAction.ABSTAIN,
                self._stop_reason or self._fault_reason or "not_acting", now)
        if self._proposed_command is None or (
                command.command_id != self._proposed_command.command_id):
            return self._decision(
                OrientationAction.WAIT_OBSERVATION,
                "command_not_proposed", now, requires_new=True,
                notes=("only the controller's current proposal may be sent",))
        self._proposed_command = None
        if now > command.valid_until_mono:
            self._last_execution = execution
            self._timeline = ActionTimeline(
                command_id=command.command_id,
                phase=ActionPhase.EXPIRED,
                proposed_mono=command.created_mono,
                sent_mono=now, terminal_status="expired_before_send",
                source="controller")
            return self._decision(
                OrientationAction.WAIT_OBSERVATION,
                "command_expired_before_send", now, requires_new=True,
                notes=("expired command did not create contact",))
        self._last_execution = execution
        if execution is not None:
            if execution.status is DragStatus.STOPPED:
                return self.stop(now_mono=now, reason="actuator_stopped")
            if execution.status is DragStatus.FAULT:
                return self.fault(now_mono=now, reason="actuator_fault")
            if execution.status in (DragStatus.REJECTED,
                                    DragStatus.EXPIRED, DragStatus.BUSY):
                self._timeline = ActionTimeline(
                    command_id=command.command_id,
                    phase=(ActionPhase.EXPIRED
                           if execution.status is DragStatus.EXPIRED
                           else ActionPhase.REJECTED),
                    proposed_mono=command.created_mono,
                    sent_mono=now, terminal_status=execution.status.value,
                    source=execution.delivery)
                self._set_state(OrientationState.AWAITING_OBSERVATION,
                                f"command_{execution.status.value}", now)
                return self._decision(
                    OrientationAction.WAIT_OBSERVATION,
                    f"command_{execution.status.value}", now,
                    requires_new=True,
                    notes=("backend did not execute; no movement assumed",))

        # The gesture is now sent.  Finish is *not* inferred from acceptance.
        timeline = ActionTimeline(
            command_id=command.command_id, phase=ActionPhase.SENT,
            proposed_mono=command.created_mono, sent_mono=now,
            source=(execution.delivery if execution is not None
                    else "controller"))
        if execution is not None:
            timeline = timeline.with_execution(execution, now_mono=now)
        self._timeline = timeline
        self._attempts += 1
        self._pending = command
        self._pending_error_mag = (vector_norm(self._last_error)
                                   if self._last_error is not None else None)
        self._pending_required_shift = (
            (-self._last_error[0], -self._last_error[1])
            if self._last_error is not None else None)
        self._pending_sent_mono = now
        self._pre_action_seq = self._last_seq
        self._pre_action_observation_mono = self._last_observation_mono
        self._set_state(OrientationState.ACTION_PENDING,
                        "action_sent", now)
        self._set_state(OrientationState.AWAITING_OBSERVATION,
                        "waiting_for_finished_gesture", now)
        note = ("acceptance is not movement"
                if timeline.finish_known
                else "gesture finish unknown; visual response not consumable")
        return self._decision(
            OrientationAction.WAIT_OBSERVATION, "awaiting_new_observation",
            now, requires_new=True, notes=(note,))

    def note_action_accepted(self, command_id: str, *,
                             now_mono: float) -> None:
        """Record backend acceptance; this is not a start or a finish."""
        now = float(now_mono)
        if self._timeline is None or self._timeline.command_id != command_id:
            return
        if self._timeline.phase is ActionPhase.SENT:
            self._timeline = replace(
                self._timeline, phase=ActionPhase.ACCEPTED,
                accepted_mono=now)

    def note_action_started(self, command_id: str, *,
                            now_mono: float) -> None:
        """Record a positively observed contact start."""
        now = float(now_mono)
        if self._timeline is None or self._timeline.command_id != command_id:
            return
        if self._timeline.phase in (ActionPhase.SENT,
                                    ActionPhase.ACCEPTED):
            self._timeline = replace(
                self._timeline, phase=ActionPhase.STARTED,
                accepted_mono=self._timeline.accepted_mono or now,
                started_mono=now)

    def note_action_finished(self, command_id: str, *, now_mono: float,
                             status: str = "completed",
                             detail: str = "") -> None:
        """Record a positively observed contact end."""
        now = float(now_mono)
        if self._timeline is None or self._timeline.command_id != command_id:
            return
        if self._timeline.phase in (ActionPhase.SENT,
                                    ActionPhase.ACCEPTED,
                                    ActionPhase.STARTED):
            self._timeline = replace(
                self._timeline, phase=ActionPhase.FINISHED,
                started_mono=self._timeline.started_mono or self._timeline.sent_mono,
                finished_mono=now, finish_known=True,
                terminal_status=status,
                source=self._timeline.source or "backend")

    def note_action_result(self, result: DragExecutionResult, *,
                           now_mono: float) -> None:
        """Merge a terminal backend result into the action timeline.

        A result with ``EXECUTED`` but no ``ended_mono`` does **not** prove the
        gesture finished; the F01 gate then keeps abstaining.
        """
        self._last_execution = result
        if self._timeline is not None and (
                self._timeline.command_id == result.command_id):
            self._timeline = self._timeline.with_execution(
                result, now_mono=float(now_mono))
        if result.status is DragStatus.STOPPED:
            self.stop(now_mono=now_mono, reason="actuator_stopped")
        elif result.status is DragStatus.FAULT:
            self.fault(now_mono=now_mono, reason="actuator_fault")

    def _cancel_timeline(self, reason: str, now_mono: float) -> None:
        """Mark an in-flight gesture terminal without inventing a finish time."""
        if self._timeline is None:
            return
        if self._timeline.phase in (ActionPhase.SENT, ActionPhase.ACCEPTED,
                                    ActionPhase.STARTED):
            self._timeline = replace(
                self._timeline, phase=ActionPhase.CANCELLED,
                terminal_status=reason, finish_known=False,
                finished_mono=self._timeline.finished_mono)

    def _consume_pending_response(self, *, target: AimTarget, frame,
                                  motion: CameraMotionEstimate | None,
                                  now: float) -> OrientationDecision:
        """F01 gate: only an accredited post-gesture observation is a response."""
        timeline = self._timeline
        if timeline is None:
            self._pending = None
            return self._decision(
                OrientationAction.WAIT_OBSERVATION,
                "action_timeline_missing", now, requires_new=True)
        # Timeout is evaluated from the *finish* when known, otherwise from the
        # last positively observed phase.  A pending command never restarts the
        # budget on a new frame.
        reference = (timeline.finished_mono
                     if timeline.finish_known else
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
                OrientationAction.WAIT_OBSERVATION,
                "gesture_finish_unknown", now, requires_new=True,
                notes=("visual frames are not consumed while the gesture "
                       "may still be active or its end is unknown",))
        admission = self._admit_response(target=target, frame=frame, now=now)
        self._response_admissions.append(admission)
        if len(self._response_admissions) > 32:
            del self._response_admissions[:16]
        if not admission.admitted:
            return self._decision(
                OrientationAction.WAIT_OBSERVATION, admission.reason, now,
                requires_new=True,
                notes=(f"response_rejected:{admission.reason}",
                       "no gain learned from an unaccredited observation"))
        # -- accredited response: safe to evaluate and to learn gain ------
        self._evaluate_response(target, motion)
        self._pending = None
        self._pending_required_shift = None
        self._pending_error_mag = None
        self._pending_sent_mono = None
        self._set_state(OrientationState.REEVALUATING,
                        "accredited_post_action_observation", now)
        return self._decision(
            OrientationAction.WAIT_OBSERVATION,
            "accredited_post_action_observation", now, requires_new=True,
            notes=(f"response_evidence:{admission.evidence}",))

    def _admit_response(self, *, target: AimTarget, frame,
                        now: float) -> ResponseAdmission:
        """Decide whether ``frame`` may be used as the action response."""
        timeline = self._timeline
        assert timeline is not None
        finished = timeline.finished_mono
        base = dict(command_id=timeline.command_id,
                    frame_id=frame.frame_id, frame_seq=frame.seq,
                    decode_mono=frame.decode_mono, finished_mono=finished)

        def reject(reason: str, evidence: str = "unknown",
                   capture: float | None = None) -> ResponseAdmission:
            return ResponseAdmission(False, reason, evidence=evidence,
                                     capture_mono=capture, **base)

        if finished is None:
            return reject("gesture_finish_unknown")
        if not math.isfinite(finished):
            return reject("gesture_finish_invalid")
        if now + 1e-9 < finished:
            return reject("gesture_still_active")
        # The observation must belong to the same identity and target as the
        # command; otherwise it cannot be its response.
        pending = self._pending
        if pending is None:
            return reject("pending_command_missing")
        if self._identity_key is not None and frame.identity_key != self._identity_key:
            return reject("identity_changed_during_action")
        if target.target_id != pending.target_id:
            return reject("target_changed_during_action")
        if frame.frame_id == pending.frame_id or (
                frame.seq <= pending.frame_seq):
            return reject("frame_not_after_action_request")
        if (self._pre_action_seq is not None
                and frame.seq <= self._pre_action_seq):
            return reject("frame_not_newer_than_pre_action")
        if (self._pre_action_observation_mono is not None
                and frame.decode_mono <= self._pre_action_observation_mono + 1e-9):
            return reject("frame_not_newer_than_pre_action")
        # ``_is_new_observation`` already rejected duplicates before this gate;
        # do not compare with ``_last_seq`` here because update() advances the
        # frontier to the current frame before evaluating the pending action.
        if not frame.tracking_time_allowed:
            return reject("frame_time_unverified")
        if (finished + self.config.min_post_action_evidence_s
                > frame.decode_mono):
            return reject("decode_before_finish_margin")

        # Capture evidence is mandatory.  decode_mono alone is explicitly not
        # accepted as proof of capture time.
        capture = None
        source = getattr(frame, "capture_time_source", "unknown")
        if getattr(frame, "capture_mono", None) is not None and source in (
                "verified", "capture_clock", "replay_clock",
                "simulation_clock"):
            capture = float(frame.capture_mono)
            if not math.isfinite(capture):
                return reject("capture_time_invalid")
            if capture <= finished + 1e-9:
                return reject("captured_during_or_before_action",
                              evidence=source, capture=capture)
            offset = capture - finished
            if offset + 1e-9 < self.config.min_post_action_evidence_s:
                return reject("capture_margin_too_small",
                              evidence=source, capture=capture)
            return ResponseAdmission(
                True, "capture_after_finish", evidence=source,
                capture_mono=capture, offset_s=offset, **base)

        bound = getattr(frame, "max_capture_to_decode_s", None)
        if bound is None:
            bound = self.config.capture_to_decode_bound_s
        if bound is not None and math.isfinite(float(bound)) and float(bound) >= 0:
            earliest = frame.decode_mono - float(bound)
            if earliest <= finished + 1e-9:
                return reject("possible_capture_during_action",
                              evidence="bounded_capture_to_decode")
            offset = earliest - finished
            return ResponseAdmission(
                True, "bounded_capture_after_finish",
                evidence="bounded_capture_to_decode", offset_s=offset, **base)
        if not self.config.require_capture_evidence:
            # Explicit opt-out for a caller that supplies another, audited
            # temporal proof outside this contract.  Not used by P12.1.
            return ResponseAdmission(
                True, "capture_evidence_waived", evidence="waiver", **base)
        return reject("capture_time_unverified")

    def tick(self, *, now_mono: float) -> OrientationDecision:
        """Time-based checks without a new frame (watchdog / replay ticks)."""
        now = float(now_mono)
        if self.state is OrientationState.STOPPED:
            return self._decision(OrientationAction.STOP,
                                  self._stop_reason or "stopped", now)
        if self.state is OrientationState.FAULT:
            return self._decision(OrientationAction.FAULT,
                                  self._fault_reason or "fault", now)
        if self.state is OrientationState.ABSTAINED:
            return self._decision(OrientationAction.ABSTAIN,
                                  self._last_decision.reason
                                  if self._last_decision else "abstained", now)
        if self._pending is not None and self._timeline is not None:
            reference = (self._timeline.finished_mono
                         if self._timeline.finish_known else
                         (self._timeline.started_mono
                          or self._timeline.accepted_mono
                          or self._timeline.sent_mono))
            if (reference is not None
                    and now - reference > self.config.observation_timeout_s):
                return self.abstain(
                    now_mono=now,
                    reason=("observation_timeout"
                            if self._timeline.finish_known
                            else "gesture_finish_unknown"))
        if (self._started_mono is not None
                and now - self._started_mono > self.config.time_budget_s):
            return self.abstain(now_mono=now, reason="time_budget_exhausted")
        if self._last_decision is not None:
            return self._last_decision
        return self._decision(OrientationAction.WAIT_TARGET,
                              "waiting_target", now, requires_new=True)

    # -- evaluation helpers ------------------------------------------------
    def _actionable(self, perception: PerceptionResult,
                    now: float) -> tuple[bool, str]:
        session = geometry = epoch = None
        if self._identity_key is not None:
            session, geometry, epoch = self._identity_key
        target = perception.target
        if target is None:
            return False, "no_target"
        return perception.actionable_at(
            now, session_id=session, geometry_id=geometry, epoch_id=epoch,
            max_age_s=self.config.max_target_age_s)

    def _is_new_observation(self, frame) -> bool:
        if self._last_frame_id is None:
            return True
        if frame.frame_id == self._last_frame_id or frame.seq == self._last_seq:
            return False
        if self._last_observation_mono is not None:
            return frame.decode_mono > self._last_observation_mono + 1e-9
        return True

    def _observe(self, target: AimTarget, observation_mono: float,
                 motion: CameraMotionEstimate | None) -> None:
        self._last_target = target
        self._last_position = target.position_norm
        self._last_predicted = target.prediction.center_norm
        self._last_error = self.space.error(target.position_norm)
        self._last_motion = motion

    def _handle_unusable(self, now: float, reason: str) -> OrientationDecision:
        if self._target_id is None:
            self._set_state(OrientationState.WAITING_TARGET,
                            f"waiting:{reason}", now)
            return self._decision(OrientationAction.WAIT_TARGET, reason, now,
                                  requires_new=True)
        if self._recovering_since is None:
            self._recovering_since = now
            # A gap invalidates the previous alignment evidence: after
            # reacquisition the controller must confirm freshness again.
            self._aligned = False
            self._within_count = 0
            self._set_state(OrientationState.RECOVERING, reason, now)
            return self._decision(OrientationAction.WAIT_OBSERVATION,
                                  f"recovering:{reason}", now,
                                  requires_new=True)
        if now - self._recovering_since <= self.config.recovery_grace_s:
            return self._decision(OrientationAction.WAIT_OBSERVATION,
                                  f"recovering:{reason}", now,
                                  requires_new=True)
        return self.abstain(now_mono=now, reason=f"target_lost:{reason}")

    def _evaluate_response(self, target: AimTarget,
                           motion: CameraMotionEstimate | None) -> None:
        assert self._pending is not None
        expected = self._pending.expected_scene_shift_norm
        observed = None
        opposite_detected = False
        if motion is not None and motion.valid:
            observed = (motion.dx_norm, motion.dy_norm)
            evidence_before = self._gain_evidence
            self._learn_gain(self._pending.delta_norm, observed)
            # The first probe is allowed to disagree with the provisional
            # sign hypothesis: that disagreement is calibration data, not an
            # "opposite response" fault.
            if evidence_before == 0:
                self._opposite = 0
            elif (abs(expected[0]) >= self.config.opposite_min_shift_norm
                    and abs(observed[0]) >= self.config.opposite_min_shift_norm
                    and expected[0] * observed[0] < 0):
                self._opposite += 1
                opposite_detected = True
            elif (abs(expected[1]) >= self.config.opposite_min_shift_norm
                  and abs(observed[1]) >= self.config.opposite_min_shift_norm
                  and expected[1] * observed[1] < 0):
                self._opposite += 1
                opposite_detected = True
            else:
                self._opposite = 0

        residual_now = vector_norm(self.space.error(target.position_norm))
        progress = False
        if self._pending_error_mag is not None and (
                residual_now < self._pending_error_mag
                - self.config.progress_epsilon_norm):
            progress = True
        if (observed is not None and self._pending_required_shift is not None):
            toward = (observed[0] * self._pending_required_shift[0]
                      + observed[1] * self._pending_required_shift[1])
            if toward > self.config.progress_shift_epsilon_norm:
                progress = True
        self._last_progress = progress
        if progress:
            self._no_progress = 0
        elif opposite_detected:
            # An opposite response is a specific failure, not an additional
            # "no progress": do not let it trip both counters at once.
            self._no_progress = 0
        else:
            self._no_progress += 1

    def _learn_gain(self, delta: tuple[float, float],
                    observed: tuple[float, float]) -> None:
        alpha = self.config.gain_alpha
        for axis in (0, 1):
            if abs(delta[axis]) < self.config.gain_min_command_norm:
                continue
            if abs(observed[axis]) < self.config.gain_min_shift_norm:
                continue
            candidate = observed[axis] / delta[axis]
            if not math.isfinite(candidate):
                continue
            mag = abs(candidate)
            if mag < self.config.min_abs_gain or mag > self.config.max_abs_gain:
                continue
            self._gain[axis] = (alpha * candidate
                                + (1.0 - alpha) * self._gain[axis])
            self._gain_evidence += 1

    def _alignment(self, target: AimTarget, observation_mono: float
                   ) -> AlignmentEvidence:
        error = self.space.error(target.position_norm)
        residual = vector_norm(error)
        within = self.space.within(target.position_norm)
        within_exit = self.space.within(target.position_norm, exit_band=True)
        if within and (self._aligned or self._within_count + 1
                       >= self.config.min_stabilization_observations):
            status, band = "estimated", "deadband"
        elif within:
            status, band = "insufficient", "deadband"
        elif self._aligned and within_exit:
            status, band = "estimated_hysteresis", "exit_band"
        else:
            status, band = "not_aligned", "none"
        evidence = AlignmentEvidence(
            status=status,
            residual_norm=residual,
            residual_vector_norm=error,
            consecutive_within=self._within_count,
            required_consecutive=self.config.min_stabilization_observations,
            within_deadband=within,
            within_exit_band=within_exit,
            band=band,
            method="visual_residual_to_configured_region",
            reticle_confirmed=False,
            note=("configured aim region; reticle position not visually "
                  "confirmed; reachability unknown"))
        # P12.1 F02: remember exactly which observation produced this evidence.
        self._alignment_at_mono = float(observation_mono)
        frame = target.frame
        self._alignment_frame_id = frame.frame_id
        self._alignment_frame_seq = frame.seq
        self._alignment_identity_key = frame.identity_key
        horizon = self.config.handoff_alignment_max_age_s
        valid_until = float(observation_mono) + horizon
        if target.valid_until_mono is not None:
            valid_until = min(valid_until, float(target.valid_until_mono))
        self._alignment_valid_until = valid_until
        return evidence

    def _confidence(self, target: AimTarget,
                    motion: CameraMotionEstimate | None) -> float:
        base = 0.55 * max(0.0, min(1.0, target.confidence))
        base += 0.20 * (motion.quality if motion is not None
                        and motion.valid else 0.35)
        base += 0.25 * min(1.0, self._gain_evidence / 2.0)
        if self._gain_evidence == 0:
            base = min(base, 0.50)
        return max(0.0, min(1.0, base))

    def _build_command(self, target: AimTarget, now: float) -> DragCommand:
        cfg = self.config
        error = self.space.error(target.position_norm)
        required = (-error[0], -error[1])
        # Gain maps finger displacement to background shift.  Without evidence
        # the initial (provisional) value is used and the first move is a
        # bounded probe, clearly labelled.
        gx, gy = self._gain
        dx = required[0] / gx if abs(gx) >= cfg.min_abs_gain else required[0]
        dy = required[1] / gy if abs(gy) >= cfg.min_abs_gain else required[1]
        if self._gain_evidence == 0:
            mag = math.hypot(dx, dy)
            if mag < 1e-9:
                dx, dy = 0.0, 0.0
            else:
                scale = min(cfg.probe_step_norm, mag) / mag
                dx *= scale
                dy *= scale
            reason = "probe_unverified_gain"
        else:
            reason = "proportional_correction"
        # Minimum step only when the target is outside the deadband.
        mag = math.hypot(dx, dy)
        if 0.0 < mag < cfg.min_step_norm:
            scale = cfg.min_step_norm / mag
            dx *= scale
            dy *= scale
        # Per-axis and vector bounds.
        dx = max(-cfg.max_step_norm, min(cfg.max_step_norm, dx))
        dy = max(-cfg.max_step_norm, min(cfg.max_step_norm, dy))
        mag = math.hypot(dx, dy)
        if mag > cfg.max_step_vector_norm:
            scale = cfg.max_step_vector_norm / mag
            dx *= scale
            dy *= scale
        # Keep the whole trajectory inside the configured drag zone.
        origin = self.space.drag_origin_norm
        zone = self.space.drag_zone_norm
        dx = min(dx, zone[2] - origin[0])
        dx = max(dx, zone[0] - origin[0])
        dy = min(dy, zone[3] - origin[1])
        dy = max(dy, zone[1] - origin[1])
        self._command_counter += 1
        valid_until = now + cfg.command_ttl_s
        if target.valid_until_mono is not None:
            valid_until = min(valid_until, target.valid_until_mono)
        expected = (gx * dx, gy * dy)
        return DragCommand(
            command_id=f"cam-{self._command_counter:04d}",
            origin_norm=origin,
            delta_norm=(dx, dy),
            duration_ms=cfg.drag_duration_ms,
            created_mono=now,
            valid_until_mono=valid_until,
            target_id=target.target_id,
            frame_id=target.frame.frame_id,
            frame_seq=target.frame.seq,
            observation_mono=target.frame.decode_mono,
            identity_key=target.frame.identity_key,
            expected_scene_shift_norm=expected,
            expected_gain=gx if abs(dx) >= abs(dy) else gy,
            attempt_index=self._attempts + 1,
            reason=reason,
            calibration="provisional",
        )

    # -- output ------------------------------------------------------------
    def _decision(self, action: OrientationAction, reason: str, now: float, *,
                  requires_new: bool = True,
                  command: DragCommand | None = None,
                  confidence: float | None = None,
                  alignment: AlignmentEvidence | None = None,
                  notes: tuple[str, ...] = ()) -> OrientationDecision:
        target = self._last_target
        residual = (vector_norm(self._last_error)
                    if self._last_error is not None else None)
        remaining = None
        if self._started_mono is not None:
            remaining = max(0.0, self.config.time_budget_s
                            - (now - self._started_mono))
        decision = OrientationDecision(
            state=self.state,
            action=action,
            reason=reason,
            now_mono=now,
            valid_until_mono=(command.valid_until_mono if command is not None
                              else now),
            target_id=(target.target_id if target is not None
                       else self._target_id),
            target_status=(target.status.value if target is not None else None),
            observed_position_norm=self._last_position,
            predicted_position_norm=self._last_predicted,
            error_norm=self._last_error,
            error_magnitude_norm=residual,
            desired_center_norm=self.space.desired_center_norm,
            uncertainty_norm=(target.uncertainty_norm
                              if target is not None else None),
            confidence=(self._confidence(target, self._last_motion)
                        if confidence is None and target is not None
                        else (confidence or 0.0)),
            requires_new_observation=requires_new,
            attempt_index=self._attempts,
            max_attempts=self.config.max_attempts,
            budget_remaining_s=remaining,
            gain_estimate=(self._gain[0], self._gain[1]),
            gain_evidence=self._gain_evidence,
            calibration=("unverified" if self._gain_evidence == 0
                         else "partially_observed"),
            command=command,
            alignment=alignment or self._last_alignment,
            motion=self._last_motion,
            transitions=tuple(dict(t) for t in self._transitions[-8:]),
            notes=tuple(notes) + tuple(self._notes[-3:]),
        )
        self._last_decision = decision
        return decision

    def _set_state(self, state: OrientationState, reason: str,
                   now: float) -> None:
        if state is self.state:
            return
        old = self.state
        self.state = state
        self._record_transition(state, reason, now, old=old)

    def _record_transition(self, state: OrientationState, reason: str,
                           now: float, old: OrientationState | None = None
                           ) -> None:
        if old is None:
            old = self.state
        self._transitions.append({
            "from": old.value, "to": state.value,
            "reason": reason, "at_mono": round(float(now), 6),
        })
        if len(self._transitions) > 64:
            del self._transitions[:32]

    # -- P14 contract ------------------------------------------------------
    def handoff(self, *, now_mono: float) -> P14Handoff:
        """Build a handoff whose enabling fields are valid at ``now_mono``.

        P12.1 F02: every field below is recomputed from the latest observation
        and the current controller state.  A previous ``ALIGNED`` state does
        not make an expired or identity-changed target current.
        """
        now = float(now_mono)
        target = self._last_target
        decision = self._last_decision
        state = self.state
        frame = target.frame if target is not None else None
        identity_key = frame.identity_key if frame is not None else None
        target_current = False
        target_reason = "no_target"
        if target is not None and frame is not None:
            target_current, target_reason = self._target_current_at(
                target, now)
        blocked = state in (OrientationState.STOPPED,
                            OrientationState.FAULT,
                            OrientationState.ABSTAINED,
                            OrientationState.RECOVERING,
                            OrientationState.WAITING_TARGET)
        action_active = bool(
            self._pending is not None and self._timeline is not None
            and not self._timeline.terminal and not self._timeline.finish_known)
        alignment_current = False
        if (target_current and state is OrientationState.ALIGNED
                and self._last_alignment is not None
                and self._last_alignment.status in ("estimated",
                                                     "estimated_hysteresis")
                and self._alignment_frame_id == frame.frame_id
                and self._alignment_frame_seq == frame.seq
                and self._alignment_identity_key == identity_key
                and self._alignment_valid_until is not None
                and now <= self._alignment_valid_until
                and self._alignment_at_mono is not None
                and now - self._alignment_at_mono
                <= self.config.handoff_alignment_max_age_s
                and self.space.within(target.position_norm, exit_band=True)):
            alignment_current = True
        target_visible = bool(target_current and not blocked)
        visually_centered = bool(alignment_current and target_visible
                                 and self.space.within(target.position_norm))
        available = bool(target_current and not blocked and not action_active
                         and state in (OrientationState.TARGET_ACQUIRED,
                                       OrientationState.EVALUATING,
                                       OrientationState.CORRECTION_READY,
                                       OrientationState.REEVALUATING,
                                       OrientationState.ALIGNED))
        unavailable_reason = None
        if not target_current:
            unavailable_reason = f"target_{target_reason}"
        elif blocked:
            unavailable_reason = f"state_{state.value}"
        elif action_active:
            unavailable_reason = "orientation_action_active"
        elif state not in (OrientationState.TARGET_ACQUIRED,
                           OrientationState.EVALUATING,
                           OrientationState.CORRECTION_READY,
                           OrientationState.REEVALUATING,
                           OrientationState.ALIGNED):
            unavailable_reason = f"state_{state.value}"
        if alignment_current:
            stability = "stable"
        elif action_active:
            stability = "unstable"
        else:
            stability = "unknown"
        roi = None
        if target is not None and target_current:
            roi = aim_roi(target.bbox_norm, target.position_norm,
                          target.uncertainty_norm)
        identity: dict = {}
        available_until = None
        if frame is not None:
            identity = {
                "frame_id": frame.frame_id,
                "seq": frame.seq,
                "session_id": frame.session_id,
                "geometry_id": frame.geometry_id,
                "epoch_id": frame.epoch_id,
                "decode_mono": round(frame.decode_mono, 6),
                "capture_mono": (None if frame.capture_mono is None
                                 else round(frame.capture_mono, 6)),
                "capture_time_source": frame.capture_time_source,
                "temporal_provenance": frame.temporal_provenance,
                "observation_age_s": round(frame.age_s(now), 6),
                "valid_until_mono": (None if target is None
                                     or target.valid_until_mono is None
                                     else round(target.valid_until_mono, 6)),
            }
            available_until = min(
                now + self.config.max_handoff_age_s,
                frame.decode_mono + self.config.max_target_age_s)
            if target is not None and target.valid_until_mono is not None:
                available_until = min(available_until,
                                      float(target.valid_until_mono))
            if alignment_current and self._alignment_valid_until is not None:
                available_until = min(available_until,
                                      self._alignment_valid_until)
        abstain_reason = (decision.reason if state is OrientationState.ABSTAINED
                          and decision is not None else None)
        residual = (vector_norm(self._last_error)
                    if self._last_error is not None else None)
        alignment = self._last_alignment if alignment_current else None
        historical = self._last_alignment if not alignment_current else None
        handoff_id = None
        if target is not None and frame is not None:
            handoff_id = f"p12:{target.target_id}:{frame.seq}"
        return P14Handoff(
            now_mono=now,
            state=state,
            action=(decision.action if decision is not None
                    else OrientationAction.WAIT_TARGET),
            reason=(decision.reason if decision is not None else "no_decision"),
            target_id=(self._target_id if target_current else None),
            fish_visible=target_visible,
            visually_centered=visually_centered,
            potentially_reachable="unknown",
            actually_reachable="unknown",
            reticle_aligned="unknown",
            observed_position_norm=(target.position_norm
                                     if target_visible else None),
            estimated_position_norm=(target.prediction.center_norm
                                     if target_visible else None),
            uncertainty_norm=(target.uncertainty_norm
                              if target_visible else None),
            residual_error_norm=(self._last_error if target_visible else None),
            residual_error_magnitude_norm=(residual if target_visible else None),
            stability=stability,
            aim_roi_norm=roi,
            alignment=alignment,
            historical_alignment=historical,
            alignment_evidence_status=("current" if alignment_current
                                       else ("historical" if historical
                                             is not None else "none")),
            identity=identity,
            abstain_reason=abstain_reason,
            available=available,
            unavailable_reason=(None if available else
                                (unavailable_reason or "unavailable")),
            available_until_mono=available_until,
            observation_mono=(frame.decode_mono if frame is not None else None),
            identity_key=identity_key,
            session_id=(frame.session_id if frame is not None else None),
            geometry_id=(frame.geometry_id if frame is not None else None),
            epoch_id=(frame.epoch_id if frame is not None else None),
            target_observation_mono=(target.frame.decode_mono
                                     if target_visible else None),
            target_valid_until_mono=(target.valid_until_mono
                                     if target_visible and target is not None
                                     else None),
            alignment_valid_until_mono=(self._alignment_valid_until
                                        if alignment_current else None),
            alignment_frame_id=(self._alignment_frame_id
                                if alignment_current else None),
            alignment_frame_seq=(self._alignment_frame_seq
                                 if alignment_current else None),
            handoff_id=handoff_id,
            calibration_pending=(
                "touch_to_scene_gain_x", "touch_to_scene_gain_y",
                "camera_drag_active_zone", "desired_marker_resting_region",
                "cast_range_model", "reticle_visual_position",
                "angular_sensitivity"),
            parameters={
                "visual_space": self.space.as_dict(),
                "controller": self.config.as_dict(),
                "gain_estimate": [round(v, 4) for v in self._gain],
                "gain_evidence": self._gain_evidence,
                "attempts": self._attempts,
                "state": state.value,
                "action_timeline": (None if self._timeline is None
                                    else self._timeline.as_dict()),
                "response_admissions": [a.as_dict()
                                        for a in self._response_admissions[-4:]],
            },
            notes=("fish visible != visually centered != reachable",
                   "reticle alignment is unknown; no reticle detector used",
                   "P12 does not implement fine aiming or casting",
                   "availability and alignment are re-evaluated at consumption"))

    def _target_current_at(self, target: AimTarget, now: float
                           ) -> tuple[bool, str]:
        """F02: currentness of the target at an arbitrary instant."""
        frame = target.frame
        if self._last_perception is None:
            return False, "no_perception"
        if not math.isfinite(now):
            return False, "invalid_now"
        if now + 1e-9 < frame.decode_mono:
            return False, "observation_from_future"
        if self._identity_key is None:
            return False, "identity_missing"
        if frame.identity_key != self._identity_key:
            return False, "identity_changed"
        if target.target_id != self._target_id:
            return False, "target_id_changed"
        if target.status is not SelectionStatus.SELECTED:
            return False, f"status_{target.status.value}"
        if target.track_state is not TrackState.CONFIRMED:
            return False, f"track_{target.track_state.value}"
        if frame.age_s(now) > self.config.max_target_age_s:
            return False, "frame_stale"
        if (target.valid_until_mono is not None
                and now > target.valid_until_mono):
            return False, "target_expired"
        ok, why = self._last_perception.actionable_at(
            now, session_id=self._identity_key[0],
            geometry_id=self._identity_key[1],
            epoch_id=self._identity_key[2],
            max_age_s=self.config.max_target_age_s)
        if not ok:
            return False, why
        return True, "current"

    # -- diagnostics -------------------------------------------------------
    @property
    def attempts(self) -> int:
        return self._attempts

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
    def last_decision(self) -> OrientationDecision | None:
        return self._last_decision