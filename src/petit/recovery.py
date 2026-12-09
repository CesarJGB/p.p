"""E04 — canonical recovery policy (single executable implementation).

The policy is deliberately *not* a vision module and *not* a transport.  It
consumes observations already reduced by E03 and emits finite actuator
commands.  Its clocks are absolute monotonic deadlines: a release is due at
``down_mono + hold_s`` even if no frame arrives, and a rehold requires both the
safe pause to elapse **and** a frame newer than the release.

Phases
------
``HOOKSET``
    One finite hold after the bite.  Reel heartbeats and tension releases are
    ignored here by construction: the historical bug (F04) was a heartbeat that
    cut the hookset.  Only STOP, a lost stream, a session/geometry change or an
    opaque world may end it early.

``REELING``
    Bounded hold segment.  A tension observation can request an early release
    (``TENSION_RELEASE``); otherwise the segment ends at its absolute deadline.

``RELEASE_PENDING``
    The UP/CANCEL was requested; the policy waits for the actuator's explicit
    result and never issues another DOWN.

``CONTACT_RELEASED`` / ``SAFE_PAUSE``
    ``CONTACT_RELEASED`` records that the actuator reported the contact up (or,
    for backend A, that the UP was sent: the policy does not upgrade that to a
    receiver confirmation).  ``SAFE_PAUSE`` is the mandatory no-contact gap.

``DONE`` / ``STOPPED`` / ``FAULT``
    Terminal policy states.  ``FAULT`` means the contact state is unknown; no
    rehold is allowed.

The historical values 1.10 s / 450 ms / 140 ms are available only as a
``game_provisional_uncalibrated`` preset.  They are not the default and are
explicitly marked as pending E05/E06 calibration.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Callable

from .observable import WorldState


class RecoveryPhase(StrEnum):
    IDLE = "idle"
    HOOKSET = "hookset"
    REELING = "reeling"
    RELEASE_PENDING = "release_pending"
    CONTACT_RELEASED = "contact_released"
    SAFE_PAUSE = "safe_pause"
    DONE = "done"
    STOPPED = "stopped"
    FAULT = "fault"


class RecoveryOutcome(StrEnum):
    MINIGAME_ENDED = "minigame_ended"
    STOPPED = "stopped"
    STREAM_LOST = "stream_lost"
    SESSION_INVALID = "session_invalid"
    ACTION_DENIED = "action_denied"
    CONTACT_FAULT = "contact_fault"
    TIMEOUT = "timeout"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class RecoveryConfig:
    """Provisional limits, not game rules.

    ``lab_neutral`` is the profile used with the V03 neutral receiver: finite
    pulses well inside the measured actuator envelope.  It makes no claim
    about the game.  ``game_provisional_uncalibrated`` keeps the historical
    values only to exercise the live mechanism under supervision; E05/E06 own
    their calibration.
    """

    hookset_s: float = 0.30
    reel_segment_s: float = 0.25
    tension_hold_s: float = 0.10
    tension_min_hold_s: float = 0.05
    safe_pause_s: float = 0.08
    release_ack_s: float = 0.60
    max_reel_s: float = 45.0
    max_safe_wait_s: float = 2.0
    max_hold_s: float = 1.50
    require_new_frame_after_release: bool = True

    @classmethod
    def lab_neutral(cls) -> "RecoveryConfig":
        return cls()

    @classmethod
    def game_provisional_uncalibrated(cls) -> "RecoveryConfig":
        # Historical values are kept *only* as a labeled provisional profile.
        # They are not a rule of the game and E05/E06 may replace them.
        return cls(hookset_s=1.10, reel_segment_s=0.45,
                   tension_hold_s=0.14, tension_min_hold_s=0.08,
                   safe_pause_s=0.08, max_hold_s=1.50)

    def as_dict(self) -> dict:
        return {
            "hookset_s": self.hookset_s,
            "reel_segment_s": self.reel_segment_s,
            "tension_hold_s": self.tension_hold_s,
            "tension_min_hold_s": self.tension_min_hold_s,
            "safe_pause_s": self.safe_pause_s,
            "release_ack_s": self.release_ack_s,
            "max_reel_s": self.max_reel_s,
            "max_safe_wait_s": self.max_safe_wait_s,
            "max_hold_s": self.max_hold_s,
            "require_new_frame_after_release": self.require_new_frame_after_release,
            "provenance": "provisional_lab_or_historical_not_game_calibration",
        }


@dataclass(frozen=True)
class RecoverySample:
    now: float
    state: WorldState
    frame_seq: int
    frame_decode_mono: float
    observed_mono: float
    tension: bool = False
    free_evidence: bool = False
    stream_ok: bool = True
    session_ok: bool = True
    geometry_ok: bool = True
    opaque_reason: str = ""
    duplicate: bool = False

    def fresh_after(self, release_mono: float | None,
                    release_seq: int | None) -> bool:
        if self.duplicate:
            return False
        if self.observed_mono < self.frame_decode_mono - 0.05:
            return False
        if release_mono is not None and self.observed_mono <= release_mono:
            return False
        if release_seq is not None and self.frame_seq <= release_seq:
            return False
        return True


@dataclass(frozen=True)
class RecoveryCommand:
    kind: str                     # down | up | force_release
    action_id: str
    reason: str
    x: float = 0.0
    y: float = 0.0
    duration_ms: int = 0
    deadline_mono: float = 0.0
    expected_state: WorldState | None = None

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "action_id": self.action_id,
            "reason": self.reason,
            "x": round(self.x, 2),
            "y": round(self.y, 2),
            "duration_ms": self.duration_ms,
            "deadline_mono": round(self.deadline_mono, 6),
            "expected_state": (None if self.expected_state is None
                               else self.expected_state.value),
        }


@dataclass
class RecoveryResult:
    outcome: RecoveryOutcome
    phase: RecoveryPhase
    holds: int
    releases: int
    tension_releases: int
    hookset_ms: float
    elapsed_s: float
    max_hold_ms: float
    reholds: int
    stale_rehold_attempts: int
    release_delivery: str
    android_confirmed: bool
    commands: list[dict] = field(default_factory=list)
    results: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    config: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome.value,
            "phase": self.phase.value,
            "holds": self.holds,
            "releases": self.releases,
            "tension_releases": self.tension_releases,
            "hookset_ms": round(self.hookset_ms, 3),
            "elapsed_s": round(self.elapsed_s, 3),
            "max_hold_ms": round(self.max_hold_ms, 3),
            "reholds": self.reholds,
            "stale_rehold_attempts": self.stale_rehold_attempts,
            "release_delivery": self.release_delivery,
            "android_confirmed": self.android_confirmed,
            "commands": self.commands,
            "results": self.results,
            "notes": self.notes,
            "config": self.config,
        }


class RecoveryPolicy:
    """Single recovery state machine; one command in flight at a time."""

    def __init__(self, config: RecoveryConfig, *, start_mono: float,
                 x: float, y: float, actuator_max_ms: int = 1500,
                 clock: Callable[[], float] = time.monotonic,
                 action_prefix: str = "rec") -> None:
        self.config = config
        self._clock = clock
        self._x = float(x)
        self._y = float(y)
        self._actuator_max_ms = int(actuator_max_ms)
        self._prefix = action_prefix
        self._seq = 0
        self._start = float(start_mono)
        self._phase = RecoveryPhase.IDLE
        self._pending: RecoveryCommand | None = None
        self._contact = False
        self._contact_action_id: str | None = None
        self._contact_unknown = False
        self._hold_started: float | None = None
        self._planned_hold_s = 0.0
        self._phase_deadline: float | None = None
        self._next_after_release: RecoveryPhase | None = None
        self._release_reason = ""
        self._release_pending = False
        self._release_mono: float | None = None
        self._release_seq: int | None = None
        self._release_delivery = ""
        self._release_confirmed = False
        self._safe_pause_deadline: float | None = None
        self._safe_wait_deadline: float | None = None
        self._last_sample: RecoverySample | None = None
        self._last_frame_seq = -1
        self._last_observed = -1.0
        self._stop_reason = ""
        self._outcome: RecoveryOutcome | None = None
        self._done = False
        self._holds = 0
        self._releases = 0
        self._reholds = 0
        self._tension_releases = 0
        self._stale_rehold_attempts = 0
        self._max_hold = 0.0
        self._hookset_ms = 0.0
        self._commands: list[dict] = []
        self._results: list[dict] = []
        self._notes: list[str] = []

    # -- introspection ----------------------------------------------------
    @property
    def phase(self) -> RecoveryPhase:
        return self._phase

    @property
    def pending(self) -> RecoveryCommand | None:
        return self._pending

    @property
    def done(self) -> bool:
        return self._done

    @property
    def contact(self) -> bool:
        return self._contact

    @property
    def contact_unknown(self) -> bool:
        return self._contact_unknown

    @property
    def outcome(self) -> RecoveryOutcome | None:
        return self._outcome

    def _new_action_id(self, kind: str) -> str:
        self._seq += 1
        return f"{self._prefix}-{self._seq:03d}-{kind}"

    def _set_pending(self, command: RecoveryCommand) -> None:
        if self._pending is not None:
            raise RuntimeError("recovery policy already has a command in flight")
        self._pending = command
        self._commands.append(command.as_dict())

    def _command(self, kind: str, reason: str, *, duration_ms: int = 0,
                 expected: WorldState | None = None) -> RecoveryCommand:
        return RecoveryCommand(
            kind=kind, action_id=self._new_action_id(kind), reason=reason,
            x=self._x, y=self._y, duration_ms=duration_ms,
            deadline_mono=self._clock() + self.config.release_ack_s,
            expected_state=expected)

    # -- start ------------------------------------------------------------
    def start(self, now: float, sample: RecoverySample) -> None:
        self._last_sample = sample
        self._last_frame_seq = sample.frame_seq
        self._last_observed = sample.observed_mono
        if not self._guards_ok(now, sample):
            self._finish(self._outcome_from_guard(), "start_guard")
            return
        duration = self._bounded_ms(self.config.hookset_s)
        if duration <= 0:
            self._finish(RecoveryOutcome.CONTACT_FAULT, "hookset_duration_invalid")
            return
        self._phase = RecoveryPhase.HOOKSET
        self._hold_started = now
        self._planned_hold_s = duration / 1000.0
        self._hookset_ms = float(duration)
        self._phase_deadline = now + self._planned_hold_s
        self._set_pending(self._command("down", "hookset",
                                        duration_ms=duration,
                                        expected=WorldState.REELING))
        self._holds += 1

    # -- public update ----------------------------------------------------
    def update(self, now: float, sample: RecoverySample | None) -> None:
        if self._done:
            return
        if sample is not None:
            self.observe(now, sample)
        if self._done:
            return
        self.tick(now)

    def tick(self, now: float) -> None:
        if self._done or self._pending is not None:
            return
        if self._stop_reason:
            self._release(now, "stop", RecoveryPhase.STOPPED)
            return
        if self._phase == RecoveryPhase.HOOKSET:
            if self._phase_deadline is not None and now >= self._phase_deadline:
                # The hookset deadline is absolute and independent of frames.
                self._release(now, "hookset_complete", RecoveryPhase.REELING)
        elif self._phase == RecoveryPhase.REELING:
            if self._phase_deadline is not None and now >= self._phase_deadline:
                self._release(now, "segment_complete", RecoveryPhase.REELING)
        elif self._phase == RecoveryPhase.RELEASE_PENDING:
            if self._phase_deadline is not None and now >= self._phase_deadline:
                # The UP did not get an explicit result in time: force release
                # once, then fault if that also fails.
                self._set_pending(self._command("force_release",
                                                "release_ack_timeout"))
        elif self._phase == RecoveryPhase.SAFE_PAUSE:
            if (self._safe_wait_deadline is not None
                    and now >= self._safe_wait_deadline):
                self._finish(RecoveryOutcome.INCOMPLETE,
                             "no_fresh_frame_after_release")

    def observe(self, now: float, sample: RecoverySample) -> None:
        if self._done or sample.duplicate:
            return
        if sample.frame_seq <= self._last_frame_seq:
            # Duplicate identity is never allowed to advance the policy.
            return
        self._last_sample = sample
        self._last_frame_seq = sample.frame_seq
        self._last_observed = sample.observed_mono
        if not self._guards_ok(now, sample):
            self._release(now, self._outcome_from_guard().value,
                          RecoveryPhase.FAULT)
            return
        if self._pending is not None:
            return

        if self._phase == RecoveryPhase.HOOKSET:
            if self._free(sample):
                self._release(now, "minigame_ended", RecoveryPhase.DONE)
            elif self._opaque(sample):
                self._release(now, "opaque_state", RecoveryPhase.FAULT)
            # Deliberately ignore tension and heartbeat during HOOKSET.
            return

        if self._phase == RecoveryPhase.REELING:
            if self._free(sample):
                self._release(now, "minigame_ended", RecoveryPhase.DONE)
                return
            if self._opaque(sample):
                self._release(now, "opaque_state", RecoveryPhase.FAULT)
                return
            if sample.tension and self._hold_started is not None:
                held = max(0.0, now - self._hold_started)
                if held >= self.config.tension_min_hold_s:
                    self._tension_releases += 1
                    self._release(now, "tension_release",
                                  RecoveryPhase.REELING)
            return

        if self._phase == RecoveryPhase.SAFE_PAUSE:
            if self._free(sample):
                self._finish(RecoveryOutcome.MINIGAME_ENDED, "free_in_pause")
                return
            if self._opaque(sample):
                self._finish(RecoveryOutcome.CONTACT_FAULT, "opaque_in_pause")
                return
            if (self._safe_pause_deadline is not None
                    and now >= self._safe_pause_deadline):
                if not self._fresh_sample(sample):
                    self._stale_rehold_attempts += 1
                    return
                if sample.state != WorldState.REELING:
                    return
                self._begin_rehold(now)

    # -- command result ---------------------------------------------------
    def resolve(self, command: RecoveryCommand, result, *, now: float) -> None:
        if self._pending is not command:
            return
        self._pending = None
        payload = result.as_dict() if hasattr(result, "as_dict") else dict(result)
        self._results.append({"command": command.as_dict(), "result": payload})
        if command.kind == "down":
            self._resolve_down(now, command, result)
        else:
            self._resolve_up(now, command, result)

    def _resolve_down(self, now: float, command: RecoveryCommand, result) -> None:
        status = getattr(getattr(result, "status", None), "value",
                         str(getattr(result, "status", "")))
        contact = getattr(getattr(result, "contact_state", None), "value",
                          str(getattr(result, "contact_state", "")))
        if status in ("accepted",) and contact == "down":
            self._contact = True
            self._contact_action_id = command.action_id
            self._contact_unknown = False
            self._hold_started = now
            self._max_hold = max(self._max_hold, self._planned_hold_s)
            if self._release_pending:
                # A STOP/minigame-end arrived while DOWN was in flight.  Release
                # immediately; never wait for a frame.
                self._issue_up(now, self._release_reason,
                               self._next_after_release or RecoveryPhase.FAULT)
            return
        # DOWN was denied, expired, busy or transport-failed: no contact.
        self._contact = False
        self._contact_unknown = (status in ("transport_error", "timeout",
                                            "unknown",
                                            "accepted"))
        self._phase = RecoveryPhase.FAULT
        if self._stop_reason:
            self._outcome = RecoveryOutcome.STOPPED
        else:
            self._outcome = (RecoveryOutcome.ACTION_DENIED
                             if status in ("rejected", "expired", "busy")
                             else RecoveryOutcome.CONTACT_FAULT)
        self._done = True
        self._notes.append(f"down_{status}:{getattr(result, 'detail', '')}")

    def _resolve_up(self, now: float, command: RecoveryCommand, result) -> None:
        status = getattr(getattr(result, "status", None), "value",
                         str(getattr(result, "status", "")))
        contact = getattr(getattr(result, "contact_state", None), "value",
                          str(getattr(result, "contact_state", "")))
        delivery = getattr(result, "delivery", "")
        self._contact = False
        self._contact_action_id = None
        self._release_mono = now
        self._release_seq = self._last_frame_seq
        self._release_delivery = delivery
        self._release_confirmed = bool(getattr(result, "extra", {})
                                       .get("android_confirmed", False))
        if status in ("completed", "cancelled", "already_completed") and contact == "up":
            self._releases += 1
            self._phase = RecoveryPhase.CONTACT_RELEASED
            self._enter_after_release(now)
            return
        self._contact_unknown = True
        self._phase = RecoveryPhase.FAULT
        self._outcome = RecoveryOutcome.CONTACT_FAULT
        self._done = True
        self._notes.append(f"up_{status}:{getattr(result, 'detail', '')}")

    def _enter_after_release(self, now: float) -> None:
        nxt = self._next_after_release or RecoveryPhase.REELING
        self._release_pending = False
        if nxt == RecoveryPhase.DONE:
            self._finish(RecoveryOutcome.MINIGAME_ENDED, "release_done")
        elif nxt == RecoveryPhase.STOPPED:
            self._finish(RecoveryOutcome.STOPPED, "release_stopped")
        elif nxt == RecoveryPhase.FAULT:
            self._finish(self._outcome or RecoveryOutcome.CONTACT_FAULT,
                         "release_fault")
        elif nxt == RecoveryPhase.REELING:
            self._phase = RecoveryPhase.SAFE_PAUSE
            self._safe_pause_deadline = now + self.config.safe_pause_s
            self._safe_wait_deadline = now + self.config.max_safe_wait_s
        else:
            self._finish(RecoveryOutcome.INCOMPLETE, "release_unknown_next")

    # -- release / rehold -------------------------------------------------
    def request_stop(self, now: float, reason: str = "stop") -> None:
        if self._done:
            return
        self._stop_reason = reason
        if self._phase == RecoveryPhase.HOOKSET:
            self._note("stop_during_hookset")
        if self._pending is not None:
            if self._pending.kind == "down":
                # The contact is being established: remember that the UP must
                # be issued as soon as the DOWN result arrives.
                self._release_pending = True
                self._next_after_release = RecoveryPhase.STOPPED
                self._release_reason = reason
            return
        self.tick(now)

    def _release(self, now: float, reason: str, next_phase: RecoveryPhase) -> None:
        if self._done:
            return
        if self._release_pending or self._phase == RecoveryPhase.RELEASE_PENDING:
            return
        self._release_reason = reason
        self._next_after_release = next_phase
        guard_outcome = self._outcome
        if self._phase == RecoveryPhase.SAFE_PAUSE:
            # No contact to release; just close according to the reason.
            if next_phase == RecoveryPhase.REELING:
                return
            self._finish(guard_outcome or self._outcome_for_next(next_phase),
                         reason)
            return
        if not self._contact:
            if self._pending is not None and self._pending.kind == "down":
                # Wait for the DOWN result; resolve() will issue the UP.
                self._release_pending = True
                return
            self._next_after_release = None
            self._finish(guard_outcome or self._outcome_for_next(next_phase),
                         reason)
            return
        self._issue_up(now, reason, next_phase)

    def _issue_up(self, now: float, reason: str,
                  next_phase: RecoveryPhase) -> None:
        self._release_pending = True
        self._next_after_release = next_phase
        self._release_reason = reason
        self._phase = RecoveryPhase.RELEASE_PENDING
        self._phase_deadline = now + self.config.release_ack_s
        command = self._command("up", reason, expected=WorldState.REELING)
        if self._contact_action_id:
            command = replace(command, action_id=self._contact_action_id)
        self._set_pending(command)

    def _begin_rehold(self, now: float) -> None:
        if not self._fresh_sample(self._last_sample):
            self._stale_rehold_attempts += 1
            return
        duration = self._bounded_ms(self.config.reel_segment_s)
        if duration <= 0:
            self._finish(RecoveryOutcome.CONTACT_FAULT, "reel_duration_invalid")
            return
        self._phase = RecoveryPhase.REELING
        self._hold_started = now
        self._planned_hold_s = duration / 1000.0
        self._phase_deadline = now + self._planned_hold_s
        self._reholds += 1
        self._holds += 1
        self._set_pending(self._command("down", "reel",
                                        duration_ms=duration,
                                        expected=WorldState.REELING))

    # -- guards / helpers -------------------------------------------------
    def _bounded_ms(self, seconds: float) -> int:
        ms = int(round(float(seconds) * 1000.0))
        return max(0, min(ms, self._actuator_max_ms,
                          int(self.config.max_hold_s * 1000.0)))

    def _fresh_sample(self, sample: RecoverySample | None) -> bool:
        if sample is None:
            return False
        if not self.config.require_new_frame_after_release:
            return True
        return sample.fresh_after(self._release_mono, self._release_seq)

    @staticmethod
    def _free(sample: RecoverySample) -> bool:
        return (sample.state == WorldState.FREE_CONFIRMED
                or sample.free_evidence)

    @staticmethod
    def _opaque(sample: RecoverySample) -> bool:
        return sample.state in (WorldState.UNKNOWN, WorldState.BLOCKED,
                                WorldState.TRANSITION)

    def _guards_ok(self, now: float, sample: RecoverySample) -> bool:
        if self._stop_reason:
            self._outcome = (RecoveryOutcome.STOPPED
                             if self._stop_reason == "stop"
                             else RecoveryOutcome.INCOMPLETE)
            return False
        if not sample.stream_ok:
            self._outcome = RecoveryOutcome.STREAM_LOST
            self._note("stream_invalid")
            return False
        if not sample.session_ok:
            self._outcome = RecoveryOutcome.SESSION_INVALID
            self._note("session_invalid")
            return False
        if not sample.geometry_ok:
            self._outcome = RecoveryOutcome.SESSION_INVALID
            self._note("geometry_invalid")
            return False
        if now - self._start > self.config.max_reel_s:
            self._outcome = RecoveryOutcome.TIMEOUT
            self._note("reel_timeout")
            return False
        return True

    def _outcome_from_guard(self) -> RecoveryOutcome:
        return self._outcome or RecoveryOutcome.INCOMPLETE

    def _outcome_for_next(self, next_phase: RecoveryPhase) -> RecoveryOutcome:
        return {
            RecoveryPhase.DONE: RecoveryOutcome.MINIGAME_ENDED,
            RecoveryPhase.STOPPED: RecoveryOutcome.STOPPED,
            RecoveryPhase.FAULT: RecoveryOutcome.CONTACT_FAULT,
            RecoveryPhase.REELING: RecoveryOutcome.INCOMPLETE,
        }.get(next_phase, RecoveryOutcome.INCOMPLETE)

    def _note(self, note: str) -> None:
        if note not in self._notes:
            self._notes.append(note)

    def _finish(self, outcome: RecoveryOutcome, note: str) -> None:
        if self._done:
            return
        self._outcome = outcome
        self._done = True
        self._contact = False if outcome != RecoveryOutcome.CONTACT_FAULT else self._contact
        self._notes.append(note)
        if outcome == RecoveryOutcome.STOPPED:
            self._phase = RecoveryPhase.STOPPED
        elif outcome == RecoveryOutcome.CONTACT_FAULT:
            self._phase = RecoveryPhase.FAULT
        elif outcome == RecoveryOutcome.MINIGAME_ENDED:
            self._phase = RecoveryPhase.DONE
        else:
            self._phase = RecoveryPhase.FAULT

    def result(self) -> RecoveryResult:
        return RecoveryResult(
            outcome=self._outcome or RecoveryOutcome.INCOMPLETE,
            phase=self._phase,
            holds=self._holds,
            releases=self._releases,
            tension_releases=self._tension_releases,
            hookset_ms=self._hookset_ms,
            elapsed_s=max(0.0, self._clock() - self._start),
            max_hold_ms=self._max_hold * 1000.0,
            reholds=self._reholds,
            stale_rehold_attempts=self._stale_rehold_attempts,
            release_delivery=self._release_delivery,
            android_confirmed=self._release_confirmed,
            commands=self._commands,
            results=self._results,
            notes=self._notes,
            config=self.config.as_dict(),
        )


def run_recovery(policy: RecoveryPolicy, *,
                 clock: Callable[[], float],
                 sample: Callable[[], RecoverySample | None],
                 execute: Callable[[RecoveryCommand], object],
                 stop_check: Callable[[], bool] | None = None,
                 sleep_s: float = 0.004,
                 max_wall_s: float = 120.0) -> RecoveryResult:
    """Drive a policy with absolute-deadline ticks and one command in flight.

    ``sample`` must return a *new* observation or ``None``; ``execute`` returns
    an :class:`petit.actuator.ExecutionResult`-like object.  ``sleep_s`` is the
    maximum time between deadline checks, so a 20 ms release is not made
    hostage to the next video frame.
    """
    wall_deadline = clock() + max_wall_s
    while not policy.done:
        now = clock()
        if now > wall_deadline:
            policy.request_stop(now, "wall_timeout")
            if policy.pending is None:
                break
            continue
        if stop_check is not None and stop_check():
            policy.request_stop(now, "stop")
        command = policy.pending
        if command is not None:
            result = execute(command)
            policy.resolve(command, result, now=clock())
            continue
        observation = sample()
        policy.update(now, observation)
        if policy.pending is not None:
            continue
        if policy.done:
            break
        time.sleep(sleep_s)
    return policy.result()