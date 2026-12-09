"""Autonomous fish selector for P11.

The selector is independent of the touch controller.  It consumes track
snapshots and produces a stable :class:`~petit.perception.types.AimTarget`
for P12/P14, or an explicit abstention.  It deliberately does not claim that a
fish is reachable: there is no calibrated cast-range model yet, so range and
throwability are left as ``unknown`` in the contract.

Hysteresis rules:

* the incumbent is kept while it remains confirmed, fresh and above the
  release threshold;
* a challenger must beat it by ``switch_margin`` continuously for
  ``switch_persist_s`` and the cooldown must have elapsed;
* a briefly lost target is held for ``release_grace_s`` so a single missed
  detection does not cause target churn;
* no target is selected when evidence is insufficient.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace
from typing import Iterable

from .types import (AimTarget, Evidence, FishClass, FrameIdentity, FrameStatus,
                    Prediction, ScoredCandidate, SelectionStatus, TrackSnapshot,
                    TrackState)


@dataclass(frozen=True)
class SelectorConfig:
    min_confidence: float = 0.35
    min_track_quality: float = 0.28
    min_hits: int = 2
    max_observation_age_s: float = 1.00
    max_uncertainty_norm: float = 0.22
    min_target_score: float = 0.38
    switch_margin: float = 0.07
    switch_persist_s: float = 0.55
    switch_cooldown_s: float = 1.20
    release_grace_s: float = 0.85
    aim_zone_center: tuple[float, float] = (0.50, 0.57)
    aim_zone_sigma: tuple[float, float] = (0.30, 0.28)
    weights: tuple[tuple[str, float], ...] = (
        ("confidence", 0.25),
        ("stability", 0.18),
        ("quality", 0.18),
        ("aim_zone", 0.15),
        ("visibility", 0.10),
        ("motion", 0.06),
        ("low_risk", 0.08),
    )

    def as_dict(self) -> dict:
        return {
            "min_confidence": self.min_confidence,
            "min_track_quality": self.min_track_quality,
            "min_hits": self.min_hits,
            "max_observation_age_s": self.max_observation_age_s,
            "max_uncertainty_norm": self.max_uncertainty_norm,
            "min_target_score": self.min_target_score,
            "switch_margin": self.switch_margin,
            "switch_persist_s": self.switch_persist_s,
            "switch_cooldown_s": self.switch_cooldown_s,
            "release_grace_s": self.release_grace_s,
            "aim_zone_center": list(self.aim_zone_center),
            "aim_zone_sigma": list(self.aim_zone_sigma),
            "weights": dict(self.weights),
        }


@dataclass(frozen=True)
class SelectionOutcome:
    target: AimTarget | None
    status: SelectionStatus
    reason: str
    abstain_reason: str | None
    candidates: tuple[ScoredCandidate, ...] = ()
    switched: bool = False
    abandoned: bool = False
    previous_target_id: str | None = None
    detail: str = ""

    def as_dict(self) -> dict:
        return {
            "status": self.status.value,
            "reason": self.reason,
            "abstain_reason": self.abstain_reason,
            "switched": self.switched,
            "abandoned": self.abandoned,
            "previous_target_id": self.previous_target_id,
            "target": None if self.target is None else self.target.as_dict(),
            "candidates": [c.as_dict() for c in self.candidates],
            "detail": self.detail,
        }


class FishSelector:
    def __init__(self, config: SelectorConfig | None = None) -> None:
        self.config = config or SelectorConfig()
        self._target_id: str | None = None
        self._target_since: float | None = None
        self._last_switch: float | None = None
        self._challenger_id: str | None = None
        self._challenger_since: float | None = None
        self._last_target: AimTarget | None = None
        self._last_outcome: SelectionOutcome | None = None
        self._identity_key: tuple[str, str, str] | None = None
        self.switches = 0
        self.abandons = 0
        self.abstentions = 0

    def reset(self, *, reason: str = "reset") -> None:
        self._target_id = None
        self._target_since = None
        self._last_switch = None
        self._challenger_id = None
        self._challenger_since = None
        self._last_target = None
        self._last_outcome = None
        self._identity_key = None

    # -- scoring ----------------------------------------------------------
    def score_track(self, track: TrackSnapshot, now_mono: float,
                    identity: FrameIdentity) -> ScoredCandidate:
        cfg = self.config
        age = max(0.0, now_mono - track.last_seen_mono)
        reason: str | None = None
        if track.state == TrackState.EXPIRED:
            reason = "track_expired"
        elif track.state == TrackState.TENTATIVE and track.hits < cfg.min_hits:
            reason = "track_not_confirmed"
        elif track.state == TrackState.LOST:
            # A lost track may be held as the incumbent, but it is never a
            # fresh candidate for a new target.
            reason = "track_lost"
        elif track.confidence < cfg.min_confidence:
            reason = "low_confidence"
        elif track.quality < cfg.min_track_quality:
            reason = "low_track_quality"
        elif age > cfg.max_observation_age_s:
            reason = "observation_too_old"
        elif track.position_uncertainty_norm > cfg.max_uncertainty_norm:
            reason = "uncertainty_too_large"
        elif not (0.02 <= track.center_norm[0] <= 0.98
                  and 0.02 <= track.center_norm[1] <= 0.98):
            reason = "observed_outside_frame"
        if reason is not None:
            return ScoredCandidate(track=track, score=0.0, terms={},
                                   eligible=False, ineligible_reason=reason)

        hit_ratio = track.hits / max(1, track.hits + track.misses)
        # Reacquisition is useful but less stable than a continuously seen
        # track; do not punish it to zero.
        stability = max(0.0, min(1.0, hit_ratio * (0.9 if track.reacquired else 1.0)))
        ax, ay = cfg.aim_zone_center
        sx, sy = cfg.aim_zone_sigma
        dx = (track.predicted_center_norm[0] - ax) / max(1e-6, sx)
        dy = (track.predicted_center_norm[1] - ay) / max(1e-6, sy)
        aim_zone = math.exp(-0.5 * (dx * dx + dy * dy))
        visibility = max(0.0, 1.0 - age / max(1e-6, cfg.max_observation_age_s))
        # Motion is not a defect by itself, but a faster fish is harder to
        # follow; this is a soft preference, never a hard exclusion.
        motion = math.exp(-track.speed_norm_s / 0.9)
        low_risk = max(0.0, 1.0 - track.position_uncertainty_norm
                       / max(1e-6, cfg.max_uncertainty_norm))
        terms = {
            "confidence": track.confidence,
            "stability": stability,
            "quality": track.quality,
            "aim_zone": aim_zone,
            "visibility": visibility,
            "motion": motion,
            "low_risk": low_risk,
        }
        weights = dict(cfg.weights)
        score = sum(weights.get(k, 0.0) * v for k, v in terms.items())
        score = max(0.0, min(1.0, score))
        return ScoredCandidate(track=track, score=score, terms=terms)

    def _candidates(self, tracks: Iterable[TrackSnapshot], now_mono: float,
                    identity: FrameIdentity) -> tuple[ScoredCandidate, ...]:
        scored = [self.score_track(t, now_mono, identity) for t in tracks]
        scored.sort(key=lambda c: (c.eligible, c.score), reverse=True)
        return tuple(scored)

    def _aim_from(self, track: TrackSnapshot, identity: FrameIdentity,
                  now_mono: float, *, status: SelectionStatus, reason: str,
                  selection_reason: str, abandon_reason: str | None = None,
                  abstain_reason: str | None = None) -> AimTarget:
        cfg = self.config
        prediction = Prediction(
            center_norm=track.predicted_center_norm,
            horizon_s=track.prediction_horizon_s,
            uncertainty_norm=track.position_uncertainty_norm,
            evidence=Evidence.ESTIMATED)
        return AimTarget(
            target_id=track.track_id,
            fish_class=track.fish_class,
            frame=identity,
            position_norm=track.center_norm,
            bbox_norm=track.bbox_norm,
            confidence=track.confidence,
            track_confidence=track.confidence,
            track_state=track.state,
            track_age_s=track.track_age_s,
            observation_age_s=track.observation_age_s,
            prediction=prediction,
            velocity_norm_s=track.velocity_norm_s,
            uncertainty_norm=track.position_uncertainty_norm,
            status=status,
            reason=reason,
            selection_reason=selection_reason,
            abandon_reason=abandon_reason,
            abstain_reason=abstain_reason,
            valid_until_mono=track.last_seen_mono + cfg.max_observation_age_s,
            evidence=Evidence.OBSERVED,
            extra={"speed_norm_s": round(track.speed_norm_s, 6),
                   "track_quality": round(track.quality, 6),
                   "range_model": "unavailable",
                   "throwable": "unknown"},
        )

    def _abstain(self, reason: str, *, candidates: tuple[ScoredCandidate, ...],
                 previous_id: str | None = None,
                 detail: str = "") -> SelectionOutcome:
        self.abstentions += 1
        self._target_id = None
        self._target_since = None
        self._challenger_id = None
        self._challenger_since = None
        self._last_target = None
        outcome = SelectionOutcome(
            target=None, status=SelectionStatus.ABSTAINED, reason=reason,
            abstain_reason=reason, candidates=candidates,
            abandoned=previous_id is not None,
            previous_target_id=previous_id, detail=detail)
        self._last_outcome = outcome
        return outcome

    def _held(self, reason: str, *, candidates: tuple[ScoredCandidate, ...],
              previous_id: str, detail: str = "",
              track: TrackSnapshot | None = None,
              identity: FrameIdentity | None = None) -> SelectionOutcome:
        target = self._last_target
        if target is None:
            return self._abstain(reason, candidates=candidates,
                                 previous_id=previous_id, detail=detail)
        if track is not None and identity is not None:
            target = self._aim_from(
                track, identity, track.last_seen_mono + track.observation_age_s,
                status=SelectionStatus.HELD, reason=reason,
                selection_reason="target carried through a brief loss",
                abstain_reason=None)
        extra = dict(target.extra)
        extra["held_detail"] = detail
        target = replace(target, status=SelectionStatus.HELD, reason=reason,
                         abstain_reason=None, extra=extra)
        outcome = SelectionOutcome(
            target=target, status=SelectionStatus.HELD, reason=reason,
            abstain_reason=None, candidates=candidates,
            previous_target_id=previous_id, detail=detail)
        self._last_outcome = outcome
        return outcome

    def select(self, tracks: Iterable[TrackSnapshot], identity: FrameIdentity,
               *,
               now_mono: float | None = None,
               frame_status: FrameStatus = FrameStatus.OK,
               ) -> SelectionOutcome:
        now = float(now_mono if now_mono is not None else time.monotonic())
        cfg = self.config
        track_list = tuple(tracks)

        if self._identity_key is not None and identity.identity_key != self._identity_key:
            self.reset(reason="identity_changed")
        self._identity_key = identity.identity_key

        # A duplicate/stale/out-of-order frame is not new evidence.  Hold the
        # previous target explicitly, preserving its original frame identity.
        if frame_status in (FrameStatus.DUPLICATE, FrameStatus.STALE,
                            FrameStatus.OUT_OF_ORDER):
            if self._last_target is not None:
                return self._held(f"frame_{frame_status.value}",
                                  candidates=self._candidates(
                                      track_list, now, identity),
                                  previous_id=self._last_target.target_id,
                                  detail="no new visual evidence")
            return self._abstain(f"frame_{frame_status.value}",
                                 candidates=self._candidates(
                                     track_list, now, identity))
        if frame_status in (FrameStatus.INVALID_TIME,
                            FrameStatus.INVALID_GEOMETRY,
                            FrameStatus.STREAM_NOT_LIVE,
                            FrameStatus.IDENTITY_CHANGED):
            return self._abstain(f"frame_{frame_status.value}",
                                 candidates=())

        candidates = self._candidates(track_list, now, identity)
        by_id = {c.track.track_id: c for c in candidates}
        incumbent = by_id.get(self._target_id) if self._target_id else None

        if incumbent is None:
            previous = self._target_id
            best = next((c for c in candidates if c.eligible), None)
            if best is None or best.score < cfg.min_target_score:
                reason = (best.ineligible_reason if best is not None
                          else "no_valid_candidate")
                return self._abstain(reason or "no_valid_candidate",
                                     candidates=candidates,
                                     previous_id=previous,
                                     detail="no eligible fish above threshold")
            # Reacquire the same identity if it reappears under a new track?
            # No: a new track id is a new identity.  Preserve honesty.
            self._target_id = best.track.track_id
            self._target_since = now
            self._last_switch = now
            self.switches += 1 if previous is not None else 0
            target = self._aim_from(
                best.track, identity, now, status=SelectionStatus.SELECTED,
                reason="initial_best" if previous is None else "new_target",
                selection_reason="highest eligible score",
                abandon_reason=None)
            self._last_target = target
            outcome = SelectionOutcome(
                target=target, status=SelectionStatus.SELECTED,
                reason=target.reason, abstain_reason=None,
                candidates=candidates, switched=previous is not None,
                previous_target_id=previous)
            self._last_outcome = outcome
            return outcome

        # The incumbent exists in the current track set.
        if incumbent.track.state == TrackState.LOST:
            age = max(0.0, now - incumbent.track.last_seen_mono)
            best_other = next((c for c in candidates
                               if c.eligible and c.track.track_id != self._target_id),
                              None)
            if (best_other is not None and best_other.score
                    > incumbent.score + cfg.switch_margin):
                switched = self._maybe_switch(best_other, now, identity)
                if switched is not None:
                    return switched
            if age <= cfg.release_grace_s:
                return self._held("target_temporarily_lost",
                                  candidates=candidates,
                                  previous_id=self._target_id,
                                  detail=f"lost for {age:.3f}s",
                                  track=incumbent.track, identity=identity)
            previous = self._target_id
            self.abandons += 1
            best = next((c for c in candidates if c.eligible
                         and c.track.track_id != previous), None)
            if best is None or best.score < cfg.min_target_score:
                return self._abstain("target_lost_no_replacement",
                                     candidates=candidates,
                                     previous_id=previous)
            self._target_id = best.track.track_id
            self._target_since = now
            self._last_switch = now
            self.switches += 1
            target = self._aim_from(
                best.track, identity, now, status=SelectionStatus.SELECTED,
                reason="switch_after_loss",
                selection_reason="previous target expired; best replacement",
                abandon_reason="target_lost")
            self._last_target = target
            outcome = SelectionOutcome(
                target=target, status=SelectionStatus.SELECTED,
                reason=target.reason, abstain_reason=None,
                candidates=candidates, switched=True, abandoned=True,
                previous_target_id=previous)
            self._last_outcome = outcome
            return outcome

        if not incumbent.eligible or incumbent.score < cfg.min_target_score:
            # The incumbent fell below the release threshold.  Give a
            # challenger the same persistence test; otherwise abstain.
            best = next((c for c in candidates if c.eligible
                         and c.track.track_id != self._target_id), None)
            if best is not None:
                switched = self._maybe_switch(best, now, identity)
                if switched is not None:
                    return switched
            return self._abstain(
                incumbent.ineligible_reason or "target_below_threshold",
                candidates=candidates,
                previous_id=self._target_id)

        # Incumbent eligible: keep it unless a challenger is persistently
        # better by a margin.
        best_other = next((c for c in candidates if c.eligible
                           and c.track.track_id != self._target_id), None)
        if best_other is not None and best_other.score > incumbent.score + cfg.switch_margin:
            switched = self._maybe_switch(best_other, now, identity)
            if switched is not None:
                return switched
        else:
            self._challenger_id = None
            self._challenger_since = None

        # Refresh the aim target from the current observation.
        target = self._aim_from(
            incumbent.track, identity, now, status=SelectionStatus.SELECTED,
            reason=("maintain_stable" if not incumbent.track.reacquired
                    else "maintain_reacquired"),
            selection_reason="incumbent remains stable",
            abandon_reason=None)
        self._target_id = incumbent.track.track_id
        self._last_target = target
        outcome = SelectionOutcome(
            target=target, status=SelectionStatus.SELECTED,
            reason=target.reason, abstain_reason=None,
            candidates=candidates)
        self._last_outcome = outcome
        return outcome

    def _maybe_switch(self, challenger: ScoredCandidate,
                      now: float, identity: FrameIdentity
                      ) -> SelectionOutcome | None:
        cfg = self.config
        if (self._challenger_id != challenger.track.track_id
                or self._challenger_since is None):
            self._challenger_id = challenger.track.track_id
            self._challenger_since = now
            return None
        if now - self._challenger_since < cfg.switch_persist_s:
            return None
        if (self._last_switch is not None
                and now - self._last_switch < cfg.switch_cooldown_s):
            return None
        previous = self._target_id
        self._target_id = challenger.track.track_id
        self._target_since = now
        self._last_switch = now
        self.switches += 1
        self._challenger_id = None
        self._challenger_since = None
        target = self._aim_from(
            challenger.track, identity, now, status=SelectionStatus.SELECTED,
            reason="switch_persistent_better",
            selection_reason="challenger exceeded incumbent for the hold window",
            abandon_reason="switched_to_better_target")
        self._last_target = target
        outcome = SelectionOutcome(
            target=target, status=SelectionStatus.SELECTED,
            reason=target.reason, abstain_reason=None,
            candidates=(challenger,), switched=True,
            previous_target_id=previous)
        self._last_outcome = outcome
        return outcome