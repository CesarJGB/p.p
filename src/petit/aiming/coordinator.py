"""Explicit P11/P12/P14.1 coordination and single touch ownership.

The coordinator is deliberately small: it does not reimplement either
controller.  It decides *who may act* on each tick, guarantees that camera
orientation and fine aiming never inject simultaneously, and returns control
to P12 when P14.1 asks for a coarse reorientation or loses its target.

It never injects touch.  ``allow_touch`` only says that the owning controller's
decision may be handed to the actuator by the integrator.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..perception.types import PerceptionResult
from ..orientation.controller import OrientationController
from ..orientation.types import (OrientationAction, OrientationDecision,
                                 P14Handoff)
from ..trajectory import TouchOwner
from .controller import AimController
from .types import AimAction, AimDecision, ReticleObservation


class CoordinationState(StrEnum):
    IDLE = "idle"
    ORIENTING = "orienting"
    TRANSFERRING = "transferring"
    AIMING = "aiming"
    REORIENTING = "reorienting"
    ABSTAINED = "abstained"
    STOPPED = "stopped"
    FAULT = "fault"


#: States in which no autonomous touch is allowed at all.
BLOCKED_GAME_STATES = frozenset({
    "bite", "biting", "reeling", "reel", "cast_active", "casting",
    "launching", "transition", "locked", "dialog", "menu", "unknown",
})
ORIENTABLE_STATES = frozenset({"free_confirmed", "rod_equipped"})
AIMABLE_STATES = frozenset({"aiming"})


@dataclass(frozen=True)
class CoordinationDecision:
    state: CoordinationState
    owner: TouchOwner
    allow_touch: bool
    reason: str
    now_mono: float
    orientation: OrientationDecision | None = None
    aim: AimDecision | None = None
    handoff_available: bool = False
    handoff_reason: str | None = None
    notes: tuple[str, ...] = ()

    @property
    def active_decision(self) -> OrientationDecision | AimDecision | None:
        return self.aim if self.owner is TouchOwner.AIM else self.orientation

    def as_dict(self) -> dict:
        return {
            "state": self.state.value,
            "owner": self.owner.value,
            "allow_touch": self.allow_touch,
            "reason": self.reason,
            "now_mono": round(float(self.now_mono), 6),
            "orientation": (None if self.orientation is None
                            else self.orientation.as_dict()),
            "aim": None if self.aim is None else self.aim.as_dict(),
            "handoff_available": self.handoff_available,
            "handoff_reason": self.handoff_reason,
            "notes": list(self.notes),
        }


class AimCoordinator:
    def __init__(self, *, orientation: OrientationController | None = None,
                 aim: AimController | None = None,
                 enable_aim: bool = True) -> None:
        self.orientation = orientation or OrientationController()
        self.aim = aim or AimController()
        self.enable_aim = bool(enable_aim)
        self.state = CoordinationState.IDLE
        self.owner = TouchOwner.NONE
        self._last_handoff: P14Handoff | None = None
        self._transitions: list[dict] = []
        self._notes: list[str] = []

    def reset(self, *, reason: str = "reset") -> None:
        self.orientation.reset(reason=reason)
        self.aim.reset(reason=reason)
        self.state = CoordinationState.IDLE
        self.owner = TouchOwner.NONE
        self._last_handoff = None
        self._record(self.state, reason, 0.0)

    def stop(self, *, now_mono: float, reason: str = "stop_requested"
             ) -> CoordinationDecision:
        self.orientation.stop(now_mono=now_mono, reason=reason)
        self.aim.stop(now_mono=now_mono, reason=reason)
        self.owner = TouchOwner.NONE
        self.state = CoordinationState.STOPPED
        self._record(self.state, reason, now_mono)
        return CoordinationDecision(
            state=self.state, owner=self.owner, allow_touch=False,
            reason=reason, now_mono=now_mono,
            orientation=self.orientation.last_decision,
            aim=self.aim.last_decision,
            notes=("STOP releases/rejects all touch ownership",))

    def fault(self, *, now_mono: float, reason: str) -> CoordinationDecision:
        self.aim.fault(now_mono=now_mono, reason=reason)
        self.orientation.fault(now_mono=now_mono, reason=reason)
        self.owner = TouchOwner.NONE
        self.state = CoordinationState.FAULT
        self._record(self.state, reason, now_mono)
        return CoordinationDecision(
            state=self.state, owner=self.owner, allow_touch=False,
            reason=reason, now_mono=now_mono,
            aim=self.aim.last_decision,
            orientation=self.orientation.last_decision,
            notes=("FAULT clears ownership; no touch may be proposed",))

    def update(self, *, now_mono: float,
               perception: PerceptionResult | None,
               world_state: Any = "unknown",
               reticle: ReticleObservation | None = None,
               motion: Any = None,
               handoff: P14Handoff | None = None,
               stop: bool = False) -> CoordinationDecision:
        now = float(now_mono)
        if stop:
            return self.stop(now_mono=now, reason="stop_requested")
        if self.state is CoordinationState.STOPPED:
            return CoordinationDecision(
                state=self.state, owner=TouchOwner.NONE, allow_touch=False,
                reason="stopped", now_mono=now,
                aim=self.aim.last_decision,
                orientation=self.orientation.last_decision)
        if self.state is CoordinationState.FAULT:
            return CoordinationDecision(
                state=self.state, owner=TouchOwner.NONE, allow_touch=False,
                reason="fault", now_mono=now,
                aim=self.aim.last_decision,
                orientation=self.orientation.last_decision)
        state_value = str(getattr(world_state, "value", world_state))
        if state_value in BLOCKED_GAME_STATES:
            self.aim.abstain(now_mono=now,
                             reason=f"state_not_aimable:{state_value}")
            self.orientation.abstain(
                now_mono=now, reason=f"state_not_orientable:{state_value}")
            self.owner = TouchOwner.NONE
            self.state = CoordinationState.ABSTAINED
            self._record(self.state, f"blocked_state:{state_value}", now)
            return CoordinationDecision(
                state=self.state, owner=self.owner, allow_touch=False,
                reason=f"blocked_state:{state_value}", now_mono=now,
                aim=self.aim.last_decision,
                orientation=self.orientation.last_decision,
                notes=("no autonomous touch in bite/reel/cast/transition/unknown",))

        # A pending aim gesture keeps exclusive ownership until it terminates.
        if self.aim._pending is not None or self.owner is TouchOwner.AIM:
            return self._continue_aiming(
                now=now, perception=perception, world_state=world_state,
                reticle=reticle, handoff=handoff)

        # Orientation owns the camera while it is acquiring/centring.
        orientation_decision = self.orientation.update(
            perception, now_mono=now, motion=motion, world_state=world_state,
            stop=False)
        self._last_handoff = self.orientation.handoff(now_mono=now)
        handoff_now = self._last_handoff.consume(
            now, max_observation_age_s=self.aim.config.max_handoff_age_s)
        can_transfer = bool(
            self.enable_aim and handoff_now.available
            and state_value in AIMABLE_STATES
            and orientation_decision.action is not OrientationAction.DRAG
            and self.aim._pending is None)
        if not can_transfer:
            self.owner = TouchOwner.ORIENTATION
            self.state = CoordinationState.ORIENTING
            self._record(self.state, "orientation_owns_touch", now)
            allow = orientation_decision.action is OrientationAction.DRAG
            return CoordinationDecision(
                state=self.state, owner=self.owner, allow_touch=allow,
                reason=orientation_decision.reason, now_mono=now,
                orientation=orientation_decision,
                handoff_available=handoff_now.available,
                handoff_reason=handoff_now.unavailable_reason,
                notes=("P14 not started; orientation remains sole owner",))

        # Transfer: P12 must have no in-flight gesture.
        if orientation_decision.action in (
                OrientationAction.DRAG, OrientationAction.WAIT_OBSERVATION):
            self.state = CoordinationState.TRANSFERRING
            self._record(self.state, "wait_for_orientation_gesture", now)
            return CoordinationDecision(
                state=self.state, owner=TouchOwner.ORIENTATION,
                allow_touch=False, reason="orientation_action_in_flight",
                now_mono=now, orientation=orientation_decision,
                handoff_available=True,
                notes=("P14 cannot start until P12's gesture finishes",))

        return self._start_aiming(
            now=now, perception=perception, world_state=world_state,
            reticle=reticle, handoff=handoff_now)

    def _start_aiming(self, *, now: float,
                      perception: PerceptionResult | None,
                      world_state: Any,
                      reticle: ReticleObservation | None,
                      handoff: P14Handoff) -> CoordinationDecision:
        self.owner = TouchOwner.AIM
        self.state = CoordinationState.AIMING
        self._record(self.state, "transferred_to_aim", now)
        if self.aim.state.value == "reorientation_request":
            self.aim.resume(now_mono=now, reason="p12_realigned")
        decision = self.aim.update(
            now_mono=now, perception=perception, handoff=handoff,
            reticle=reticle, world_state=world_state)
        return self._after_aim(decision, handoff, now)

    def _continue_aiming(self, *, now: float,
                         perception: PerceptionResult | None,
                         world_state: Any,
                         reticle: ReticleObservation | None,
                         handoff: P14Handoff | None) -> CoordinationDecision:
        # Rebuild a valid handoff if the caller did not supply one.
        if handoff is None:
            handoff = self._last_handoff
        if handoff is None:
            handoff = self.orientation.handoff(now_mono=now)
        self._last_handoff = handoff
        decision = self.aim.update(
            now_mono=now, perception=perception, handoff=handoff,
            reticle=reticle, world_state=world_state)
        return self._after_aim(decision, handoff, now)

    def _after_aim(self, decision: AimDecision, handoff: P14Handoff,
                   now: float) -> CoordinationDecision:
        if decision.action is AimAction.REQUEST_REORIENTATION:
            self.owner = TouchOwner.ORIENTATION
            self.state = CoordinationState.REORIENTING
            self._record(self.state, decision.reason, now)
            return CoordinationDecision(
                state=self.state, owner=self.owner, allow_touch=False,
                reason=decision.reason, now_mono=now, aim=decision,
                handoff_available=handoff.available,
                notes=("P14 released the touch; P12 may reorient",))
        if decision.action in (AimAction.STOP, AimAction.FAULT,
                                AimAction.ABSTAIN):
            self.owner = TouchOwner.NONE
            self.state = (CoordinationState.STOPPED
                          if decision.action is AimAction.STOP else
                          CoordinationState.FAULT
                          if decision.action is AimAction.FAULT else
                          CoordinationState.ABSTAINED)
            self._record(self.state, decision.reason, now)
            return CoordinationDecision(
                state=self.state, owner=self.owner, allow_touch=False,
                reason=decision.reason, now_mono=now, aim=decision,
                handoff_available=handoff.available)
        allow = decision.action is AimAction.TOUCH
        self.owner = TouchOwner.AIM
        self.state = CoordinationState.AIMING
        return CoordinationDecision(
            state=self.state, owner=self.owner, allow_touch=allow,
            reason=decision.reason, now_mono=now, aim=decision,
            handoff_available=handoff.available,
            notes=("P14 has exclusive touch ownership; P12 is suspended",))

    def release_aim(self, *, now_mono: float, reason: str = "release"
                    ) -> None:
        self.aim.abstain(now_mono=now_mono, reason=reason)
        self.owner = TouchOwner.NONE
        self.state = CoordinationState.ABSTAINED
        self._record(self.state, reason, now_mono)

    def return_to_orientation(self, *, now_mono: float, reason: str
                              ) -> CoordinationDecision:
        self.owner = TouchOwner.ORIENTATION
        self.state = CoordinationState.REORIENTING
        self._record(self.state, reason, now_mono)
        return CoordinationDecision(
            state=self.state, owner=self.owner, allow_touch=False,
            reason=reason, now_mono=now_mono,
            notes=("control returned to P12",))

    def _record(self, state: CoordinationState, reason: str, now: float
                ) -> None:
        self._transitions.append({
            "state": state.value, "reason": reason,
            "owner": self.owner.value,
            "at_mono": round(float(now), 6)})
        if len(self._transitions) > 64:
            del self._transitions[:32]

    @property
    def transitions(self) -> tuple[dict, ...]:
        return tuple(dict(t) for t in self._transitions)
