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

from ..perception.types import AimTarget, PerceptionResult, TrackState
from .types import (AlignmentEvidence, CameraMotionEstimate, DragCommand,
                    DragExecutionResult, DragStatus, OrientationAction,
                    OrientationDecision, OrientationState, P14Handoff,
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
        "recovery_grace_s", "deadband_norm", "desired_center_norm")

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
        self._record_transition(OrientationState.WAITING_TARGET, reason, 0.0,
                                old=old_state)

    def stop(self, *, now_mono: float, reason: str = "stop_requested"
             ) -> OrientationDecision:
        self._stop_reason = reason
        self._pending = None
        self._proposed_command = None
        self._set_state(OrientationState.STOPPED, reason, now_mono)
        return self._decision(OrientationAction.STOP, reason, now_mono,
                              requires_new=False)

    def fault(self, *, now_mono: float, reason: str
              ) -> OrientationDecision:
        self._fault_reason = reason
        self._pending = None
        self._proposed_command = None
        self._set_state(OrientationState.FAULT, reason, now_mono)
        return self._decision(OrientationAction.FAULT, reason, now_mono,
                              requires_new=False)

    def abstain(self, *, now_mono: float, reason: str
                ) -> OrientationDecision:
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

        # -- response to a pending action ---------------------------------
        if self._pending is not None:
            if (self._pending_sent_mono is not None
                    and now - self._pending_sent_mono
                    > self.config.observation_timeout_s):
                return self.abstain(now_mono=now,
                                    reason="observation_timeout")
            self._evaluate_response(target, motion)
            self._pending = None
            self._pending_required_shift = None
            self._pending_error_mag = None
            self._pending_sent_mono = None
            self._set_state(OrientationState.REEVALUATING,
                            "new_observation_after_action", now)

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
            return self._decision(
                OrientationAction.WAIT_OBSERVATION,
                "command_expired_before_send", now, requires_new=True,
                notes=("expired command must not create contact",))
        self._last_execution = execution
        if execution is not None:
            if execution.status is DragStatus.STOPPED:
                return self.stop(now_mono=now, reason="actuator_stopped")
            if execution.status is DragStatus.FAULT:
                return self.fault(now_mono=now, reason="actuator_fault")
            if execution.status in (DragStatus.REJECTED,
                                    DragStatus.EXPIRED, DragStatus.BUSY):
                self._set_state(OrientationState.AWAITING_OBSERVATION,
                                f"command_{execution.status.value}", now)
                return self._decision(
                    OrientationAction.WAIT_OBSERVATION,
                    f"command_{execution.status.value}", now,
                    requires_new=True,
                    notes=("backend did not execute; no movement assumed",))
        self._attempts += 1
        self._pending = command
        self._pending_error_mag = (vector_norm(self._last_error)
                                   if self._last_error is not None else None)
        self._pending_required_shift = (
            (-self._last_error[0], -self._last_error[1])
            if self._last_error is not None else None)
        self._pending_sent_mono = now
        self._set_state(OrientationState.ACTION_PENDING,
                        "action_sent", now)
        self._set_state(OrientationState.AWAITING_OBSERVATION,
                        "waiting_for_new_observation", now)
        return self._decision(
            OrientationAction.WAIT_OBSERVATION, "awaiting_new_observation",
            now, requires_new=True,
            notes=("command acceptance is not camera movement",
                   "progress requires a new actionable frame"))

    def note_action_result(self, result: DragExecutionResult, *,
                           now_mono: float) -> None:
        self._last_execution = result
        if result.status is DragStatus.STOPPED:
            self.stop(now_mono=now_mono, reason="actuator_stopped")
        elif result.status is DragStatus.FAULT:
            self.fault(now_mono=now_mono, reason="actuator_fault")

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
        if (self._pending is not None and self._pending_sent_mono is not None
                and now - self._pending_sent_mono
                > self.config.observation_timeout_s):
            return self.abstain(now_mono=now, reason="observation_timeout")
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
        return AlignmentEvidence(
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
        target = self._last_target
        decision = self._last_decision
        alignment = self._last_alignment
        state = self.state
        position = self._last_position
        residual = (vector_norm(self._last_error)
                    if self._last_error is not None else None)
        fish_visible = bool(target is not None
                            and target.track_state is not TrackState.EXPIRED)
        centered = bool(alignment is not None
                        and alignment.visually_centered)
        if state is OrientationState.ALIGNED:
            stability = "stable"
        elif self._attempts > 0 or state in (
                OrientationState.CORRECTION_READY,
                OrientationState.ACTION_PENDING,
                OrientationState.AWAITING_OBSERVATION,
                OrientationState.REEVALUATING):
            stability = "unstable"
        else:
            stability = "unknown"
        roi = None
        if target is not None:
            roi = aim_roi(target.bbox_norm, target.position_norm,
                          target.uncertainty_norm)
        identity = {}
        if target is not None:
            frame = target.frame
            identity = {
                "frame_id": frame.frame_id,
                "seq": frame.seq,
                "session_id": frame.session_id,
                "geometry_id": frame.geometry_id,
                "epoch_id": frame.epoch_id,
                "decode_mono": round(frame.decode_mono, 6),
                "temporal_provenance": frame.temporal_provenance,
                "observation_age_s": round(target.observation_age_s, 6),
                "valid_until_mono": (None if target.valid_until_mono is None
                                     else round(target.valid_until_mono, 6)),
            }
        abstain_reason = (decision.reason if state is OrientationState.ABSTAINED
                          and decision is not None else None)
        return P14Handoff(
            now_mono=now_mono,
            state=state,
            action=(decision.action if decision is not None
                    else OrientationAction.WAIT_TARGET),
            reason=(decision.reason if decision is not None else "no_decision"),
            target_id=self._target_id,
            fish_visible=fish_visible,
            visually_centered=centered,
            potentially_reachable="unknown",
            actually_reachable="unknown",
            reticle_aligned="unknown",
            observed_position_norm=position,
            estimated_position_norm=(target.prediction.center_norm
                                     if target is not None else None),
            uncertainty_norm=(target.uncertainty_norm
                              if target is not None else None),
            residual_error_norm=self._last_error,
            residual_error_magnitude_norm=residual,
            stability=stability,
            aim_roi_norm=roi,
            alignment=alignment,
            identity=identity,
            abstain_reason=abstain_reason,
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
            },
            notes=("fish visible != visually centered != reachable",
                   "reticle alignment is unknown; no reticle detector used",
                   "P12 does not implement fine aiming or casting"),
        )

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