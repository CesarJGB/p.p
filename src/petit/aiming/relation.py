"""Fish↔reticle spatial relation (P14.1).

The relation is only valid when the fish target and the reticle observation
describe the *same* accredited frame/identity (or, when explicitly allowed, two
observations whose temporal skew is bounded and documented).  It never fuses a
fresh reticle with an old target or vice versa.

The aim point is a **policy**, not an assumption:

``center``          observed fish bbox centre (MaaPetit's baseline);
``predicted``       P11 predicted centre (lead according to the track model);
``fixed_offset``    centre plus a configured normalised offset;
``region_nearest``  closest point of the fish region to the current reticle
                    (useful when the landing indicator is already near an edge).

The physical optimum is unknown until in-game calibration; all policies are
provisional.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from ..perception.types import AimTarget, SelectionStatus, TrackState
from .types import (AimRelation, ApproachPolicy, ReticleObservation,
                    ReticleState, clamp01, unit)


@dataclass(frozen=True)
class RelationConfig:
    policy: ApproachPolicy = ApproachPolicy.CENTER
    fixed_offset_norm: tuple[float, float] = (0.0, 0.0)
    lead_time_s: float | None = None
    region_margin_norm: float = 0.0
    deadband_norm: tuple[float, float] = (0.018, 0.016)
    max_age_s: float = 0.35
    max_frame_skew_s: float = 0.0
    min_target_confidence: float = 0.30
    min_reticle_confidence: float = 0.30
    require_same_frame: bool = True
    calibration: str = "provisional"

    def as_dict(self) -> dict:
        return {
            "policy": self.policy.value,
            "fixed_offset_norm": list(self.fixed_offset_norm),
            "lead_time_s": self.lead_time_s,
            "region_margin_norm": self.region_margin_norm,
            "deadband_norm": list(self.deadband_norm),
            "max_age_s": self.max_age_s,
            "max_frame_skew_s": self.max_frame_skew_s,
            "require_same_frame": self.require_same_frame,
            "calibration": self.calibration,
            "provisional": ("policy", "fixed_offset_norm", "lead_time_s",
                            "region_margin_norm", "deadband_norm"),
        }


def choose_aim_point(target: AimTarget, reticle: ReticleObservation, *,
                     config: RelationConfig) -> tuple[tuple[float, float], str]:
    cx, cy = target.position_norm
    if config.policy is ApproachPolicy.CENTER:
        return (cx, cy), "bbox_center"
    if config.policy is ApproachPolicy.PREDICTED:
        pred = target.prediction.center_norm
        horizon = target.prediction.horizon_s
        if config.lead_time_s is not None and horizon > 1e-9:
            # Scale the P11 prediction to the requested lead time; never
            # extrapolate beyond the model's own horizon.
            ratio = min(1.0, max(0.0, config.lead_time_s / horizon))
            return (cx + (pred[0] - cx) * ratio,
                    cy + (pred[1] - cy) * ratio), "predicted_center_scaled"
        return (pred[0], pred[1]), "predicted_center"
    if config.policy is ApproachPolicy.FIXED_OFFSET:
        return ((cx + config.fixed_offset_norm[0],
                 cy + config.fixed_offset_norm[1]), "fixed_offset")
    # region_nearest
    if reticle.position_norm is None:
        return (cx, cy), "bbox_center_fallback"
    x1, y1, x2, y2 = target.bbox_norm
    m = max(0.0, config.region_margin_norm)
    x1, y1, x2, y2 = x1 - m, y1 - m, x2 + m, y2 + m
    rx, ry = reticle.position_norm
    return ((min(max(rx, x1), x2), min(max(ry, y1), y2)),
            "region_nearest")


def compute_relation(target: AimTarget | None,
                     reticle: ReticleObservation | None, *,
                     now_mono: float,
                     config: RelationConfig | None = None,
                     identity_key: tuple[str, str, str] | None = None
                     ) -> AimRelation:
    cfg = config or RelationConfig()
    if target is None:
        return _invalid("no_target")
    frame = target.frame
    if reticle is None:
        return _invalid("no_reticle", frame=frame, target_id=target.target_id)
    if not reticle.detected or reticle.position_norm is None:
        return _invalid("reticle_not_detected", frame=frame,
                        target_id=target.target_id,
                        reticle_state=reticle.state)
    if target.status is not SelectionStatus.SELECTED:
        return _invalid(f"target_{target.status.value}", frame=frame,
                        target_id=target.target_id)
    if target.track_state is not TrackState.CONFIRMED:
        return _invalid(f"track_{target.track_state.value}", frame=frame,
                        target_id=target.target_id)
    if target.confidence < cfg.min_target_confidence:
        return _invalid("target_confidence_low", frame=frame,
                        target_id=target.target_id)
    if reticle.confidence < cfg.min_reticle_confidence:
        return _invalid("reticle_confidence_low", frame=frame,
                        target_id=target.target_id,
                        reticle_state=reticle.state)
    if identity_key is not None and frame.identity_key != identity_key:
        return _invalid("identity_changed", frame=frame,
                        target_id=target.target_id)
    if reticle.frame.identity_key != frame.identity_key:
        return _invalid("identity_mismatch", frame=frame,
                        target_id=target.target_id)
    if cfg.require_same_frame:
        if reticle.frame.frame_id != frame.frame_id:
            return _invalid("different_frames", frame=frame,
                            target_id=target.target_id)
    else:
        skew = abs(reticle.frame.decode_mono - frame.decode_mono)
        if skew > cfg.max_frame_skew_s:
            return _invalid("frame_skew_too_large", frame=frame,
                            target_id=target.target_id)
    if now_mono + 1e-9 < frame.decode_mono:
        return _invalid("observation_from_future", frame=frame,
                        target_id=target.target_id)
    if now_mono - frame.decode_mono > cfg.max_age_s:
        return _invalid("relation_stale", frame=frame,
                        target_id=target.target_id)
    if (target.valid_until_mono is not None
            and now_mono > target.valid_until_mono):
        return _invalid("target_expired", frame=frame,
                        target_id=target.target_id)
    if reticle.state in (ReticleState.UNKNOWN, ReticleState.NONE):
        return _invalid(f"reticle_state_{reticle.state.value}", frame=frame,
                        target_id=target.target_id,
                        reticle_state=reticle.state)

    aim, source = choose_aim_point(target, reticle, config=cfg)
    rx, ry = reticle.position_norm
    error = (rx - aim[0], ry - aim[1])
    magnitude = math.hypot(*error)
    direction = unit((-error[0], -error[1]))
    x1, y1, x2, y2 = target.bbox_norm
    inside = (x1 <= rx <= x2 and y1 <= ry <= y2)
    within = (abs(error[0]) <= cfg.deadband_norm[0]
              and abs(error[1]) <= cfg.deadband_norm[1])
    joint_unc = math.hypot(float(target.uncertainty_norm),
                           float(reticle.uncertainty_norm))
    quality = _quality(target, reticle, now_mono, cfg)
    alignment_quality = clamp01(quality * max(
        0.0, 1.0 - magnitude / max(1e-6, 0.20)))
    notes = [f"aim_point_source={source}",
             "center is a policy, not an assumed physical optimum"]
    if not cfg.require_same_frame:
        notes.append("joint relation uses bounded frame skew")
    if reticle.state is ReticleState.RED:
        notes.append("red landing point is invalid water; correction is "
                     "required before any cast")
    valid_until = frame.decode_mono + cfg.max_age_s
    if target.valid_until_mono is not None:
        valid_until = min(valid_until, float(target.valid_until_mono))
    return AimRelation(
        valid=True, reason="ok", frame=frame, target_id=target.target_id,
        reticle_state=reticle.state,
        fish_position_norm=target.position_norm,
        fish_bbox_norm=target.bbox_norm, aim_point_norm=aim,
        reticle_position_norm=reticle.position_norm,
        error_norm=error, error_magnitude_norm=magnitude,
        correction_direction_norm=direction,
        joint_uncertainty_norm=joint_unc, alignment_quality=alignment_quality,
        within_deadband=within, reticle_inside_target_region=inside,
        policy=cfg.policy, observation_mono=frame.decode_mono,
        valid_until_mono=valid_until, identity_key=frame.identity_key,
        notes=tuple(notes))


def _invalid(reason: str, *, frame: Any = None, target_id: str | None = None,
             reticle_state: ReticleState = ReticleState.UNKNOWN) -> AimRelation:
    return AimRelation(
        valid=False, reason=reason, frame=frame, target_id=target_id,
        reticle_state=reticle_state,
        notes=("relation abstains rather than combining incompatible evidence",))


def _quality(target: AimTarget, reticle: ReticleObservation, now: float,
             cfg: RelationConfig) -> float:
    age = max(0.0, now - target.frame.decode_mono)
    freshness = max(0.0, 1.0 - age / max(1e-6, cfg.max_age_s))
    target_q = clamp01(target.confidence)
    reticle_q = clamp01(reticle.confidence)
    state_q = 1.0 if reticle.state is ReticleState.SOLID else (
        0.8 if reticle.state is ReticleState.MISS else 0.6)
    return clamp01(0.40 * target_q + 0.35 * reticle_q
                   + 0.15 * freshness + 0.10 * state_q)
