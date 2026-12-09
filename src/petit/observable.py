"""E03 — single observable world state and conservative result closure.

This module is deliberately **stdlib only**.  It is the contract used by the
live semiautomatic loop, by the offline replay and by the directed verifier:

* :class:`WorldState` is the *observable* state of the world.  It does not
  depend on the result of an attempt.
* :class:`VisualSignals` only carries affirmative signals.  ``None`` means
  "not measured", never "false".
* :class:`ObservableWorld` reduces observations to one state.  A repeated
  frame never advances a persistence requirement.
* :class:`ActionDeclaration` / :class:`ActionGate` define what an action must
  declare and when it is stale, expired, duplicated or ambiguous.
* :class:`AttemptLedger` guarantees at most one terminal result per attempt.
* :func:`classify_result` separates confirmed catch, escape, line break, no
  bite, cancellation and indeterminate.  A confirmed catch requires evidence
  accredited by E07; E03 never promotes an idle HUD or a generic toast.

The rules follow the roadmap's E03 section (``04-plan-estabilizacion.md``) and
the component contracts in ``03-arquitectura-objetivo.md``.
"""
from __future__ import annotations

import time as _time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Iterable, Mapping

SCHEMA_WORLD = "petit.e03.world.v1"
SCHEMA_ACTION = "petit.e03.action.v1"
SCHEMA_ATTEMPT = "petit.e03.attempt.v1"

#: E03 does not accredit a positive visual catch.  The real positive signal is
#: E07's deliverable.  Keeping the flag here makes the gate explicit and
#: auditable: no caller can promote a toast score by accident.
E07_POSITIVE_ACCREDITED = False


class WorldState(StrEnum):
    """Observable world state (independent from the attempt result)."""

    UNKNOWN = "unknown"
    BLOCKED = "blocked"
    FREE_CONFIRMED = "free_confirmed"
    ROD_EQUIPPED = "rod_equipped"
    LINE_CAST = "line_cast"
    BITE = "bite"
    REELING = "reeling"
    TRANSITION = "transition"


#: States that may originate a new action.  ``TRANSITION``, ``UNKNOWN`` and
#: ``BLOCKED`` never do.
ACTIONABLE_STATES = frozenset({
    WorldState.FREE_CONFIRMED,
    WorldState.ROD_EQUIPPED,
    WorldState.LINE_CAST,
    WorldState.BITE,
    WorldState.REELING,
})

#: States where a *new* autonomous action is forbidden even if it looks safe.
OPAQUE_STATES = frozenset({
    WorldState.UNKNOWN,
    WorldState.TRANSITION,
    WorldState.BLOCKED,
})


class AttemptOutcome(StrEnum):
    """Terminal result of one fishing attempt."""

    CONFIRMED_CATCH = "confirmed_catch"
    ESCAPED = "escaped"
    LINE_BROKE = "line_broke"
    NO_BITE = "no_bite"
    CANCELLED = "cancelled"
    INDETERMINATE = "indeterminate"


class ActionKind(StrEnum):
    CAST = "cast"
    HOOKSET = "hookset"
    HOLD = "hold"
    RELEASE = "release"
    RETRACT = "retract"
    RECAST = "recast"
    TAP = "tap"
    STOP = "stop"


#: Actions that must always be allowed, because stopping or releasing is the
#: safe response to a lost stream or an ambiguous state.
SAFETY_ACTIONS = frozenset({ActionKind.RELEASE, ActionKind.STOP})


class ActionStatus(StrEnum):
    ALLOWED = "allowed"
    ALLOWED_SAFETY = "allowed_safety"
    DENIED_STATE = "denied_state"
    DENIED_OPAQUE = "denied_opaque"
    DENIED_TRANSITION = "denied_transition"
    DENIED_DUPLICATE_FRAME = "denied_duplicate_frame"
    DENIED_STALE_FRAME = "denied_stale_frame"
    DENIED_EXPIRED = "denied_expired"
    DENIED_SESSION = "denied_session"
    DENIED_GEOMETRY = "denied_geometry"
    DENIED_EPOCH = "denied_epoch"
    DENIED_STATE_MISMATCH = "denied_state_mismatch"
    DENIED_EXPECTED_STATE = "denied_expected_state"


# ---------------------------------------------------------------------------
# Signals and observations
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class VisualSignals:
    """Affirmative visual signals extracted from one frame.

    ``None`` means the signal was not measured.  ``False`` means it was
    measured and is absent.  ``hud_free`` is a fraction (cream badge);
    ``bite_glow`` and ``action_similarity`` are continuous for audit.
    """

    hud_free: float | None = None
    rod_equipped: bool | None = None
    line_cast: bool | None = None
    bite: bool | None = None
    bite_glow: float | None = None
    action_similarity: float | None = None
    reel_side_view: bool | None = None
    reel_button: bool | None = None
    reel_line: bool | None = None
    red_tension: bool | None = None
    blocking_overlay: bool | None = None
    positive_catch: bool | None = None

    def affirmative(self) -> tuple[str, ...]:
        names: list[str] = []
        for name in ("rod_equipped", "line_cast", "bite", "reel_side_view",
                     "reel_button", "reel_line", "red_tension",
                     "blocking_overlay", "positive_catch"):
            if getattr(self, name) is True:
                names.append(name)
        if self.hud_free is not None and self.hud_free >= 0.0:
            names.append("hud_free_score")
        if self.bite_glow is not None and self.bite_glow > 0.0:
            names.append("bite_glow_score")
        return tuple(names)

    def as_dict(self) -> dict:
        return {
            "hud_free": _r(self.hud_free),
            "rod_equipped": self.rod_equipped,
            "line_cast": self.line_cast,
            "bite": self.bite,
            "bite_glow": _r(self.bite_glow),
            "action_similarity": _r(self.action_similarity),
            "reel_side_view": self.reel_side_view,
            "reel_button": self.reel_button,
            "reel_line": self.reel_line,
            "red_tension": self.red_tension,
            "blocking_overlay": self.blocking_overlay,
            "positive_catch": self.positive_catch,
        }


def _r(value: float | None, ndigits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), ndigits)


@dataclass(frozen=True)
class FrameRef:
    """Identity of the frame that supports an observation or an action."""

    frame_id: str
    seq: int
    session_id: str
    geometry_id: str
    epoch_id: str
    decode_mono: float
    time_valid: bool = True
    geometry_valid: bool = True
    stream_state: str = "live"

    @classmethod
    def from_packet(cls, packet: Any) -> "FrameRef":
        return cls(
            frame_id=str(getattr(packet, "frame_id", "") or
                         f"{getattr(packet, 'geometry_id', '?')}:{getattr(packet, 'seq', -1)}"),
            seq=int(getattr(packet, "seq", -1)),
            session_id=str(getattr(packet, "session_id", "")),
            geometry_id=str(getattr(packet, "geometry_id", "")),
            epoch_id=str(getattr(packet, "epoch_id", "")),
            decode_mono=float(getattr(packet, "decode_mono", 0.0)),
            time_valid=bool(getattr(packet, "time_valid", True)),
            geometry_valid=bool(getattr(packet, "geometry_valid", True)),
            stream_state=str(getattr(packet, "stream_state", "live")),
        )

    def as_dict(self) -> dict:
        return {
            "frame_id": self.frame_id,
            "seq": self.seq,
            "session_id": self.session_id,
            "geometry_id": self.geometry_id,
            "epoch_id": self.epoch_id,
            "decode_mono": round(self.decode_mono, 6),
            "time_valid": self.time_valid,
            "geometry_valid": self.geometry_valid,
            "stream_state": self.stream_state,
        }


@dataclass(frozen=True)
class Observation:
    """One frame plus the signals measured on it."""

    frame: FrameRef | None
    signals: VisualSignals
    observed_mono: float
    stream_state: str = "live"

    def as_dict(self) -> dict:
        return {
            "frame": None if self.frame is None else self.frame.as_dict(),
            "signals": self.signals.as_dict(),
            "observed_mono": round(self.observed_mono, 6),
            "stream_state": self.stream_state,
        }


@dataclass(frozen=True)
class WorldSnapshot:
    """Result of reducing observations to the single world state."""

    state: WorldState
    actionable: bool
    reason: str
    evidence: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    frame_id: str | None = None
    seq: int | None = None
    session_id: str | None = None
    geometry_id: str | None = None
    epoch_id: str | None = None
    confirmed_frames: int = 0
    duplicate: bool = False
    age_s: float | None = None
    stream_state: str = "live"

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_WORLD,
            "state": self.state.value,
            "actionable": self.actionable,
            "reason": self.reason,
            "evidence": list(self.evidence),
            "conflicts": list(self.conflicts),
            "frame_id": self.frame_id,
            "seq": self.seq,
            "session_id": self.session_id,
            "geometry_id": self.geometry_id,
            "epoch_id": self.epoch_id,
            "confirmed_frames": self.confirmed_frames,
            "duplicate": self.duplicate,
            "age_s": _r(self.age_s, 6),
            "stream_state": self.stream_state,
        }


@dataclass
class WorldConfig:
    confirm_frames: int = 2
    max_frame_age_s: float = 1.0
    max_stream_gap_s: float = 0.6
    hud_free_threshold: float = 0.20
    bite_glow_threshold: float = 0.12
    action_similarity_threshold: float = 0.80
    #: A reel signal is enough if it is strong (side view, changed icon, red).
    require_strong_reel_signal: bool = True


# ---------------------------------------------------------------------------
# Observable world reducer
# ---------------------------------------------------------------------------
class ObservableWorld:
    """Reduce frame observations to exactly one world state.

    Invariants
    ----------
    * A frame with ``time_valid=False``, ``geometry_valid=False``, a terminal
      stream state or an age above ``max_frame_age_s`` is never actionable.
    * A repeated ``frame_id``/``seq`` does not increment the confirmation
      streak; it cannot satisfy a persistence requirement or enable a
      transition.
    * Reel signals (side view, reel button, line, tension) dominate the generic
      HUD.  A HUD that says "free" while the minigame is visible is recorded as
      a conflict and cannot end the minigame nor produce a catch.
    * ``UNKNOWN``, ``TRANSITION`` and ``BLOCKED`` have no action privilege.
    """

    def __init__(self, config: WorldConfig | None = None) -> None:
        self.config = config or WorldConfig()
        self._last_frame_id: str | None = None
        self._last_seq: int | None = None
        self._last_observed: float | None = None
        self._streak_key: str | None = None
        self._streak = 0
        # Context flags are *outcomes of authorized actions*, not signals.
        # They only let a later visual observation be interpreted correctly
        # (e.g. a cast was sent, so "rod hidden, no HUD" is LINE_CAST and not
        # the ambiguous aiming state).  They never substitute a visual signal.
        self._cast_pending = False
        self._hookset_pending = False
        self._reel_context = False
        self._snapshot = WorldSnapshot(
            state=WorldState.UNKNOWN, actionable=False,
            reason="no_observation")

    # -- state ------------------------------------------------------------
    @property
    def snapshot(self) -> WorldSnapshot:
        return self._snapshot

    def reset(self, *, reason: str = "session_reset") -> WorldSnapshot:
        self._last_frame_id = None
        self._last_seq = None
        self._last_observed = None
        self._streak_key = None
        self._streak = 0
        self._cast_pending = False
        self._hookset_pending = False
        self._reel_context = False
        self._snapshot = WorldSnapshot(WorldState.UNKNOWN, False, reason)
        return self._snapshot

    # -- action-outcome context ------------------------------------------
    def note_cast_sent(self) -> None:
        """An authorized cast left the device; wait for visual confirmation."""
        self._cast_pending = True
        self._hookset_pending = False
        self._reel_context = False

    def note_hookset(self) -> None:
        """An authorized hookset was sent; the minigame may now be observed."""
        self._hookset_pending = True
        self._reel_context = True

    def set_reel_context(self, active: bool) -> None:
        self._reel_context = bool(active)
        if not active:
            self._hookset_pending = False

    @property
    def cast_pending(self) -> bool:
        return self._cast_pending

    @property
    def reel_context(self) -> bool:
        return self._reel_context

    def begin_transition(self, reason: str = "minigame_ended") -> WorldSnapshot:
        """Explicitly enter the result-observation window."""
        self._streak_key = None
        self._streak = 0
        self._snapshot = replace(
            self._snapshot, state=WorldState.TRANSITION, actionable=False,
            reason=reason, confirmed_frames=0, duplicate=False)
        return self._snapshot

    def mark_unknown(self, reason: str) -> WorldSnapshot:
        self._streak_key = None
        self._streak = 0
        self._snapshot = replace(
            self._snapshot, state=WorldState.UNKNOWN, actionable=False,
            reason=reason, confirmed_frames=0)
        return self._snapshot

    def mark_blocked(self, reason: str) -> WorldSnapshot:
        self._streak_key = None
        self._streak = 0
        self._snapshot = replace(
            self._snapshot, state=WorldState.BLOCKED, actionable=False,
            reason=reason, confirmed_frames=0)
        return self._snapshot

    def mark_stream_invalid(self, reason: str) -> WorldSnapshot:
        """A lost stream invalidates the last frame; nothing remains fresh."""
        self._streak_key = None
        self._streak = 0
        self._snapshot = replace(
            self._snapshot, state=WorldState.UNKNOWN, actionable=False,
            reason=f"stream_invalid: {reason}", confirmed_frames=0,
            stream_state="lost")
        return self._snapshot

    # -- reduction --------------------------------------------------------
    def observe(self, observation: Observation | None) -> WorldSnapshot:
        cfg = self.config
        if observation is None:
            return self.mark_unknown("no_frame")

        frame = observation.frame
        if frame is None:
            return self.mark_unknown("missing_frame_identity")
        if not frame.time_valid:
            return self.mark_unknown("frame_time_invalid")
        if not frame.geometry_valid:
            return self.mark_unknown("frame_geometry_invalid")
        if observation.stream_state not in ("live", "starting"):
            return self.mark_stream_invalid(observation.stream_state)
        if frame.stream_state not in ("live", "starting"):
            return self.mark_stream_invalid(frame.stream_state)

        age = float(observation.observed_mono) - float(frame.decode_mono)
        if age < -0.05:  # clocks must not go backwards within an epoch
            return self.mark_unknown("frame_clock_regression")
        if age > cfg.max_frame_age_s:
            return self.mark_unknown(f"stale_frame:{age:.3f}s")

        duplicate = self._is_duplicate(frame)
        if duplicate:
            # Do not advance any streak.  The state is kept for context, but
            # no action and no transition may be based on it.
            return replace(self._snapshot, actionable=False,
                           reason="duplicate_frame", duplicate=True,
                           age_s=age)

        self._last_frame_id = frame.frame_id
        self._last_seq = frame.seq
        self._last_observed = observation.observed_mono

        state, evidence, conflicts, required = self._reduce_signals(
            observation.signals)

        # The streak follows the *candidate* state, not the displayed
        # TRANSITION, otherwise a two-frame requirement could never be met.
        if self._streak_key == state.value:
            self._streak += 1
        else:
            self._streak_key = state.value
            self._streak = 1

        confirmed = self._streak >= max(1, required)
        final_state = state
        reason = "confirmed" if confirmed else "pending_confirmation"
        if not confirmed:
            final_state = WorldState.TRANSITION

        # Conflicts with the generic HUD are expected during the minigame:
        # the reel/bite/line signals win, so they do not remove the action
        # privilege.  A conflicting FREE state is downgraded below.
        actionable = (final_state in ACTIONABLE_STATES and confirmed)
        if final_state == WorldState.FREE_CONFIRMED and conflicts:
            final_state = WorldState.UNKNOWN
            actionable = False
            reason = "conflicting_signals"

        snapshot = WorldSnapshot(
            state=final_state,
            actionable=bool(actionable),
            reason=reason,
            evidence=tuple(evidence),
            conflicts=tuple(conflicts),
            frame_id=frame.frame_id,
            seq=frame.seq,
            session_id=frame.session_id,
            geometry_id=frame.geometry_id,
            epoch_id=frame.epoch_id,
            confirmed_frames=int(self._streak),
            duplicate=False,
            age_s=age,
            stream_state=observation.stream_state,
        )
        if final_state == WorldState.FREE_CONFIRMED:
            self._cast_pending = False
            self._hookset_pending = False
            self._reel_context = False
        self._snapshot = snapshot
        return snapshot

    def _is_duplicate(self, frame: FrameRef) -> bool:
        if self._last_frame_id is None:
            return False
        if frame.frame_id == self._last_frame_id:
            return True
        if (frame.seq == self._last_seq
                and frame.session_id == self._snapshot.session_id
                and frame.geometry_id == self._snapshot.geometry_id):
            return True
        return False

    def _reduce_signals(self, s: VisualSignals
                        ) -> tuple[WorldState, list[str], list[str], int]:
        cfg = self.config
        evidence: list[str] = []
        conflicts: list[str] = []

        hud_free = s.hud_free
        hud_is_free = (hud_free is not None
                       and hud_free >= cfg.hud_free_threshold)
        bite_glow = s.bite_glow
        bite_signal = (s.bite is True
                       or (bite_glow is not None
                           and bite_glow >= cfg.bite_glow_threshold))
        similarity = s.action_similarity
        changed_icon = (similarity is not None
                        and similarity < cfg.action_similarity_threshold)
        line_cast = s.line_cast is True
        rod_equipped = s.rod_equipped is True
        blocked = s.blocking_overlay is True
        reel_signals = {
            "reel_side_view": s.reel_side_view is True,
            "reel_button": s.reel_button is True,
            "reel_line": s.reel_line is True,
            "red_tension": s.red_tension is True,
        }
        reel_any = any(reel_signals.values())
        reel_strong = (reel_signals["reel_side_view"]
                       or reel_signals["reel_button"]
                       or reel_signals["red_tension"])

        if blocked:
            evidence.append("blocking_overlay")
            return WorldState.BLOCKED, evidence, conflicts, 1

        # A hookset was authorized: the yellow glow / changed icon that follows
        # belongs to the minigame, not to a new bite.  This does not relax the
        # requirement for a visual signal; it disambiguates one.
        if self._reel_context and (bite_signal or changed_icon or reel_any):
            evidence.append("reel_context")
            if bite_signal:
                evidence.append("bite_glow")
            if changed_icon:
                evidence.append("changed_action_icon")
            evidence.extend(name for name, on in reel_signals.items() if on)
            if hud_is_free:
                conflicts.append("hud_free_vs_reel")
            return WorldState.REELING, evidence, conflicts, 1

        if reel_any and (reel_strong or not cfg.require_strong_reel_signal):
            evidence.extend(name for name, on in reel_signals.items() if on)
            if hud_is_free:
                # The generic HUD is not allowed to end the minigame.  Keep
                # the conflict for the audit and let the reel signals win.
                conflicts.append("hud_free_vs_reel")
            return WorldState.REELING, evidence, conflicts, 1

        if reel_any:
            # Only weak signals (e.g. a line with no side view/button/red):
            # do not grant the reel state, but do not call the world free.
            evidence.extend(name for name, on in reel_signals.items() if on)
            if hud_is_free:
                conflicts.append("hud_free_vs_line")
            return WorldState.UNKNOWN, evidence, conflicts, 1

        if bite_signal:
            evidence.append("bite_glow" if bite_glow is not None
                            else "bite_icon")
            if line_cast:
                evidence.append("line_cast")
            if hud_is_free:
                conflicts.append("hud_free_vs_bite")
            return WorldState.BITE, evidence, conflicts, 1

        if line_cast:
            evidence.append("line_cast")
            if hud_is_free:
                conflicts.append("hud_free_vs_line_cast")
            return WorldState.LINE_CAST, evidence, conflicts, cfg.confirm_frames

        # The visual float detector can miss a small/white float.  If an
        # authorized cast was sent and the rod stays hidden without the free
        # badge, the coherent state is LINE_CAST after the usual confirmation.
        # The evidence says so explicitly: this is action outcome + temporal
        # continuity, never a positive catch.
        if (self._cast_pending and not hud_is_free
                and (rod_equipped or hud_free is not None)):
            evidence.append("cast_sent")
            evidence.append("rod_hidden")
            return WorldState.LINE_CAST, evidence, conflicts, cfg.confirm_frames

        if rod_equipped:
            evidence.append("rod_equipped")
            if hud_is_free:
                conflicts.append("hud_free_vs_rod")
            return WorldState.ROD_EQUIPPED, evidence, conflicts, cfg.confirm_frames

        if hud_is_free:
            evidence.append(f"hud_free:{hud_free:.3f}")
            return WorldState.FREE_CONFIRMED, evidence, conflicts, cfg.confirm_frames

        if hud_free is not None and hud_free < cfg.hud_free_threshold:
            # The badge is gone, but no affirmative rod/line/reel signal was
            # measured.  This is exactly the aiming/ambiguous case: no action.
            evidence.append("hud_hidden_no_positive_signal")
            return WorldState.UNKNOWN, evidence, conflicts, 1

        evidence.append("no_signal")
        return WorldState.UNKNOWN, evidence, conflicts, 1


# ---------------------------------------------------------------------------
# Action authorization
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ActionDeclaration:
    """Everything an action must declare before it may touch the device."""

    action: ActionKind
    previous_state: WorldState
    expected_state: WorldState | None
    frame_id: str | None
    seq: int | None
    session_id: str | None
    geometry_id: str | None
    epoch_id: str | None
    created_mono: float
    deadline_mono: float
    max_duration_s: float
    reason: str = ""

    @classmethod
    def create(cls, *, action: ActionKind | str, snapshot: WorldSnapshot,
               now: float, max_duration_s: float, deadline_s: float,
               expected_state: WorldState | str | None = None,
               reason: str = "") -> "ActionDeclaration":
        kind = action if isinstance(action, ActionKind) else ActionKind(str(action))
        expected = expected_state
        if isinstance(expected, str):
            expected = WorldState(expected)
        return cls(
            action=kind,
            previous_state=snapshot.state,
            expected_state=expected,
            frame_id=snapshot.frame_id,
            seq=snapshot.seq,
            session_id=snapshot.session_id,
            geometry_id=snapshot.geometry_id,
            epoch_id=snapshot.epoch_id,
            created_mono=float(now),
            deadline_mono=float(now + max(0.0, deadline_s)),
            max_duration_s=float(max_duration_s),
            reason=reason,
        )

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_ACTION,
            "action": self.action.value,
            "previous_state": self.previous_state.value,
            "expected_state": (None if self.expected_state is None
                               else self.expected_state.value),
            "frame_id": self.frame_id,
            "seq": self.seq,
            "session_id": self.session_id,
            "geometry_id": self.geometry_id,
            "epoch_id": self.epoch_id,
            "created_mono": round(self.created_mono, 6),
            "deadline_mono": round(self.deadline_mono, 6),
            "max_duration_s": _r(self.max_duration_s, 6),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ActionDecision:
    status: ActionStatus
    allowed: bool
    reason: str
    declaration: ActionDeclaration | None = None
    #: ``sent`` only proves the transport accepted the bytes.  ``confirmed``
    #: requires a receiver event (E04/V03) and is never claimed here.
    release_confirmation: str = "not_applicable"

    def as_dict(self) -> dict:
        return {
            "status": self.status.value,
            "allowed": self.allowed,
            "reason": self.reason,
            "declaration": (None if self.declaration is None
                            else self.declaration.as_dict()),
            "release_confirmation": self.release_confirmation,
        }


class ActionGate:
    """Authorize or deny an action against the current world snapshot."""

    def __init__(self, config: WorldConfig | None = None) -> None:
        self.config = config or WorldConfig()

    def evaluate(self, declaration: ActionDeclaration,
                 snapshot: WorldSnapshot, *, now: float,
                 session_id: str | None = None,
                 geometry_id: str | None = None,
                 epoch_id: str | None = None,
                 duplicate: bool | None = None) -> ActionDecision:
        if declaration.action in SAFETY_ACTIONS:
            return ActionDecision(
                ActionStatus.ALLOWED_SAFETY, True,
                "safety_action_always_allowed", declaration,
                release_confirmation=("sent" if declaration.action == ActionKind.STOP
                                      else "sent"))

        if snapshot.state in OPAQUE_STATES:
            status = (ActionStatus.DENIED_TRANSITION
                      if snapshot.state == WorldState.TRANSITION
                      else ActionStatus.DENIED_OPAQUE)
            return ActionDecision(status, False,
                                  f"state_{snapshot.state.value}", declaration)

        if not snapshot.actionable:
            return ActionDecision(ActionStatus.DENIED_STATE, False,
                                  f"not_actionable:{snapshot.reason}", declaration)

        is_dup = snapshot.duplicate if duplicate is None else bool(duplicate)
        if is_dup:
            return ActionDecision(ActionStatus.DENIED_DUPLICATE_FRAME, False,
                                  "duplicate_frame", declaration)

        if declaration.previous_state != snapshot.state:
            return ActionDecision(ActionStatus.DENIED_STATE_MISMATCH, False,
                                  (f"declared {declaration.previous_state.value} "
                                   f"!= observed {snapshot.state.value}"),
                                  declaration)

        if declaration.expected_state in OPAQUE_STATES:
            return ActionDecision(ActionStatus.DENIED_EXPECTED_STATE, False,
                                  f"expected_{declaration.expected_state.value}",
                                  declaration)

        if now > declaration.deadline_mono:
            return ActionDecision(ActionStatus.DENIED_EXPIRED, False,
                                  (f"expired by "
                                   f"{(now - declaration.deadline_mono) * 1000:.1f} ms"),
                                  declaration)

        if declaration.frame_id != snapshot.frame_id:
            return ActionDecision(ActionStatus.DENIED_STALE_FRAME, False,
                                  "frame_id_mismatch", declaration)
        if declaration.seq != snapshot.seq:
            return ActionDecision(ActionStatus.DENIED_STALE_FRAME, False,
                                  "seq_mismatch", declaration)

        if session_id is not None and declaration.session_id != session_id:
            return ActionDecision(ActionStatus.DENIED_SESSION, False,
                                  "session_changed", declaration)
        if geometry_id is not None and declaration.geometry_id != geometry_id:
            return ActionDecision(ActionStatus.DENIED_GEOMETRY, False,
                                  "geometry_changed", declaration)
        if epoch_id is not None and declaration.epoch_id != epoch_id:
            return ActionDecision(ActionStatus.DENIED_EPOCH, False,
                                  "epoch_changed", declaration)

        age = snapshot.age_s
        if age is not None and age > self.config.max_frame_age_s:
            return ActionDecision(ActionStatus.DENIED_STALE_FRAME, False,
                                  f"frame_age_{age:.3f}s", declaration)

        return ActionDecision(ActionStatus.ALLOWED, True, "allowed",
                              declaration,
                              release_confirmation=(
                                  "sent" if declaration.action == ActionKind.RELEASE
                                  else "not_applicable"))


# ---------------------------------------------------------------------------
# Result classification
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ResultEvidence:
    """Evidence available at the result window.

    ``positive_catch`` is only honoured together with
    ``positive_accredited=True``.  E03 leaves that switch off: the definitive
    positive belongs to E07.  A generic toast, an idle HUD or "the line came
    back" are explicitly *not* enough.
    """

    positive_catch: bool = False
    positive_accredited: bool = False
    positive_source: str | None = None
    escape_signal: bool = False
    line_break_signal: bool = False
    no_bite: bool = False
    cancelled: bool = False
    stopped: bool = False
    error: bool = False
    disconnected: bool = False
    result_window_open: bool = False
    result_window_frames: int = 0
    toast_candidate: float | None = None
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "positive_catch": self.positive_catch,
            "positive_accredited": self.positive_accredited,
            "positive_source": self.positive_source,
            "escape_signal": self.escape_signal,
            "line_break_signal": self.line_break_signal,
            "no_bite": self.no_bite,
            "cancelled": self.cancelled,
            "stopped": self.stopped,
            "error": self.error,
            "disconnected": self.disconnected,
            "result_window_open": self.result_window_open,
            "result_window_frames": self.result_window_frames,
            "toast_candidate": _r(self.toast_candidate, 1),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class Classification:
    outcome: AttemptOutcome
    reason: str
    evidence: ResultEvidence

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome.value,
            "reason": self.reason,
            "evidence": self.evidence.as_dict(),
        }


def classify_result(evidence: ResultEvidence) -> Classification:
    """Classify the terminal result conservatively.

    Precedence is explicit and mutually exclusive; incompatible strong
    evidence (e.g. escape *and* line break) collapses to ``indeterminate``
    instead of guessing.
    """
    strong = [name for name, on in (
        ("escape", evidence.escape_signal),
        ("line_break", evidence.line_break_signal),
    ) if on]

    positive = (evidence.positive_catch
                and evidence.positive_accredited
                and E07_POSITIVE_ACCREDITED)

    if positive and not strong and not evidence.no_bite:
        return Classification(AttemptOutcome.CONFIRMED_CATCH,
                              "e07_positive_evidence", evidence)

    if len(strong) > 1:
        return Classification(AttemptOutcome.INDETERMINATE,
                              "conflicting_strong_signals", evidence)
    if evidence.line_break_signal:
        return Classification(AttemptOutcome.LINE_BROKE,
                              "line_break_signal", evidence)
    if evidence.escape_signal:
        return Classification(AttemptOutcome.ESCAPED,
                              "escape_signal", evidence)

    if evidence.no_bite:
        return Classification(AttemptOutcome.NO_BITE, "no_bite_observed",
                              evidence)
    if evidence.cancelled and not evidence.stopped:
        return Classification(AttemptOutcome.CANCELLED, "cancelled", evidence)

    reasons: list[str] = []
    if evidence.positive_catch and not positive:
        reasons.append("positive_not_accredited_by_e07")
    if evidence.toast_candidate is not None and evidence.toast_candidate > 0:
        reasons.append("toast_is_not_confirmation")
    if evidence.stopped:
        reasons.append("stopped")
    if evidence.error:
        reasons.append("error")
    if evidence.disconnected:
        reasons.append("disconnected")
    if evidence.result_window_frames <= 0:
        reasons.append("no_result_window")
    if not reasons:
        reasons.append("insufficient_evidence")
    return Classification(AttemptOutcome.INDETERMINATE,
                          "+".join(reasons), evidence)


# ---------------------------------------------------------------------------
# Attempt ledger
# ---------------------------------------------------------------------------
@dataclass
class AttemptRecord:
    attempt_id: str
    started_mono: float
    terminal: AttemptOutcome | None = None
    reason: str = ""
    evidence: ResultEvidence | None = None
    finished_mono: float | None = None
    ignored_terminals: int = 0

    @property
    def closed(self) -> bool:
        return self.terminal is not None

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_ATTEMPT,
            "attempt_id": self.attempt_id,
            "started_mono": round(self.started_mono, 6),
            "terminal": None if self.terminal is None else self.terminal.value,
            "reason": self.reason,
            "evidence": None if self.evidence is None else self.evidence.as_dict(),
            "finished_mono": (None if self.finished_mono is None
                              else round(self.finished_mono, 6)),
            "ignored_terminals": self.ignored_terminals,
        }


class AttemptLedger:
    """One terminal result per attempt, with counters derived from terminals."""

    def __init__(self) -> None:
        self._attempts: list[AttemptRecord] = []
        self._by_id: dict[str, AttemptRecord] = {}
        self._counter = 0
        self._duplicate_terminals = 0

    def start(self, *, attempt_id: str | None = None,
              started_mono: float | None = None) -> AttemptRecord:
        self._counter += 1
        aid = attempt_id or f"a{self._counter:04d}"
        record = AttemptRecord(aid, float(started_mono
                                          if started_mono is not None
                                          else _time.monotonic()))
        self._attempts.append(record)
        self._by_id[aid] = record
        return record

    def finish(self, attempt: AttemptRecord | str, *,
               outcome: AttemptOutcome | str, reason: str = "",
               evidence: ResultEvidence | None = None,
               now: float | None = None) -> bool:
        record = self._resolve(attempt)
        term = outcome if isinstance(outcome, AttemptOutcome) else AttemptOutcome(str(outcome))
        if record.terminal is not None:
            record.ignored_terminals += 1
            self._duplicate_terminals += 1
            return False
        record.terminal = term
        record.reason = reason or "terminal"
        record.evidence = evidence
        record.finished_mono = float(now if now is not None else _time.monotonic())
        return True

    def close_with(self, attempt: AttemptRecord | str, evidence: ResultEvidence,
                   *, now: float | None = None) -> Classification:
        record = self._resolve(attempt)
        classification = classify_result(evidence)
        self.finish(record, outcome=classification.outcome,
                    reason=classification.reason, evidence=evidence, now=now)
        return classification

    def _resolve(self, attempt: AttemptRecord | str) -> AttemptRecord:
        if isinstance(attempt, AttemptRecord):
            return attempt
        return self._by_id[str(attempt)]

    @property
    def attempts(self) -> tuple[AttemptRecord, ...]:
        return tuple(self._attempts)

    @property
    def duplicate_terminals(self) -> int:
        return self._duplicate_terminals

    def open_attempts(self) -> tuple[AttemptRecord, ...]:
        return tuple(a for a in self._attempts if not a.closed)

    def counts(self) -> dict:
        by_outcome = {outcome.value: 0 for outcome in AttemptOutcome}
        terminals = 0
        for record in self._attempts:
            if record.terminal is None:
                continue
            terminals += 1
            by_outcome[record.terminal.value] += 1
        return {
            "attempts": len(self._attempts),
            "terminals": terminals,
            "open": len(self._attempts) - terminals,
            "duplicate_terminals": self._duplicate_terminals,
            "by_outcome": by_outcome,
            "confirmed_catches": by_outcome[AttemptOutcome.CONFIRMED_CATCH.value],
            "escapes": by_outcome[AttemptOutcome.ESCAPED.value],
            "line_breaks": by_outcome[AttemptOutcome.LINE_BROKE.value],
            "no_bite": by_outcome[AttemptOutcome.NO_BITE.value],
            "cancelled": by_outcome[AttemptOutcome.CANCELLED.value],
            "indeterminate": by_outcome[AttemptOutcome.INDETERMINATE.value],
            "one_terminal_per_attempt": all(a.closed for a in self._attempts),
        }

    def as_list(self) -> list[dict]:
        return [record.as_dict() for record in self._attempts]


# ---------------------------------------------------------------------------
# Event → observation adapter (shared by live and replay)
# ---------------------------------------------------------------------------
def observation_from_event(event: Mapping[str, Any], *,
                           signals: VisualSignals | None = None,
                           observed_mono: float | None = None
                           ) -> Observation:
    """Build an observation from a JSONL event when only metadata exists.

    The historical trace has no pixels and often no full frame identity; the
    adapter marks those fields as unknown instead of inventing them.
    """
    seq = event.get("seq")
    session = event.get("session_id") or "legacy-session"
    geometry = event.get("geometry_id") or "legacy-geometry"
    epoch = event.get("epoch_id") or "legacy-epoch"
    frame_id = event.get("frame_id")
    if frame_id is None and seq is not None:
        frame_id = f"{geometry}:{seq}"
    mono = float(event.get("mono", observed_mono or 0.0))
    frame = FrameRef(
        frame_id=str(frame_id or "legacy:unknown"),
        seq=int(seq) if seq is not None else -1,
        session_id=str(session),
        geometry_id=str(geometry),
        epoch_id=str(epoch),
        decode_mono=mono,
        time_valid=bool(event.get("time_valid", seq is not None)),
        geometry_valid=bool(event.get("geometry_valid", True)),
        stream_state=str(event.get("stream_state", "live")),
    )
    return Observation(
        frame=frame,
        signals=signals or VisualSignals(),
        observed_mono=float(observed_mono if observed_mono is not None else mono),
        stream_state=str(event.get("stream_state", "live")),
    )