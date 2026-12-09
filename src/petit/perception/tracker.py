"""Lightweight multi-fish tracker for P11.

Design choices (deliberately conservative and portable):

* constant-velocity prediction in normalised frame coordinates;
* association by a time-aware centre gate plus IoU, not by a learned
  appearance embedding (there is no re-identification dataset and no evidence
  that it is needed for the few fish visible at once);
* real timestamps from the frame identity, never a fixed FPS;
* duplicate and out-of-order frames do not advance the track;
* a confirmed track survives brief disappearances and reacquires in a wider
  gate before a new identity is created;
* session/geometry/epoch changes reset the track set.

This is not ByteTrack/SORT.  Those systems need a Kalman implementation and
were evaluated as references; at the observed 1-3 fish and irregular 7-12 fps,
the simpler gate is easier to audit and to port.  The record of that decision
is in ``docs/p11-investigacion-externa.md``.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

from .types import (CameraMotionHint, Detection, FishClass, FrameIdentity,
                    FrameStatus, TrackSnapshot, TrackState, _bbox_area,
                    _bbox_center, bbox_iou)


@dataclass(frozen=True)
class TrackerConfig:
    confirm_hits: int = 2
    max_lost_s: float = 1.20
    max_tentative_age_s: float = 0.80
    base_gate_norm: float = 0.055
    speed_gate_norm_s: float = 0.70
    max_gate_norm: float = 0.24
    lost_gate_scale: float = 1.8
    iou_gate: float = 0.18
    class_switch_penalty: float = 0.12
    velocity_alpha: float = 0.55
    min_motion_dt_s: float = 0.08
    max_association_prediction_s: float = 0.20
    bbox_alpha: float = 0.45
    confidence_alpha: float = 0.40
    uncertainty_base_norm: float = 0.006
    uncertainty_growth_norm_s: float = 0.075
    max_uncertainty_norm: float = 0.35
    prediction_horizon_s: float = 0.25
    max_speed_norm_s: float = 2.0
    max_tracks: int = 16
    min_detection_confidence: float = 0.20

    def as_dict(self) -> dict:
        return {
            "confirm_hits": self.confirm_hits,
            "max_lost_s": self.max_lost_s,
            "max_tentative_age_s": self.max_tentative_age_s,
            "base_gate_norm": self.base_gate_norm,
            "speed_gate_norm_s": self.speed_gate_norm_s,
            "max_gate_norm": self.max_gate_norm,
            "lost_gate_scale": self.lost_gate_scale,
            "iou_gate": self.iou_gate,
            "class_switch_penalty": self.class_switch_penalty,
            "velocity_alpha": self.velocity_alpha,
            "min_motion_dt_s": self.min_motion_dt_s,
            "max_association_prediction_s": self.max_association_prediction_s,
            "bbox_alpha": self.bbox_alpha,
            "confidence_alpha": self.confidence_alpha,
            "uncertainty_base_norm": self.uncertainty_base_norm,
            "uncertainty_growth_norm_s": self.uncertainty_growth_norm_s,
            "max_uncertainty_norm": self.max_uncertainty_norm,
            "prediction_horizon_s": self.prediction_horizon_s,
            "max_speed_norm_s": self.max_speed_norm_s,
            "max_tracks": self.max_tracks,
            "min_detection_confidence": self.min_detection_confidence,
        }


@dataclass
class _Track:
    track_id: str
    fish_class: FishClass
    bbox_norm: tuple[float, float, float, float]
    center_norm: tuple[float, float]
    velocity_norm_s: tuple[float, float]
    confidence: float
    hits: int
    misses: int
    first_seen_mono: float
    last_seen_mono: float
    last_frame_id: str
    last_frame_seq: int
    state: TrackState = TrackState.TENTATIVE
    reacquired: bool = False
    class_history: list[str] = field(default_factory=list)
    last_hit_mono: float = 0.0
    #: dt (observation clock) used for the last valid velocity measurement.
    velocity_dt_s: float = 0.0
    #: False when the last interval had no trustworthy camera-motion evidence,
    #: so the velocity was deliberately not updated.
    velocity_comparable: bool = True
    timestamp_anomalies: int = 0

    def snapshot(self, now_mono: float, config: TrackerConfig) -> TrackSnapshot:
        # now_mono is the *processing* instant.  last_seen_mono is the
        # observation clock, so this age is the true observation age, not the
        # time since the tracker saw the detection.
        age = max(0.0, now_mono - self.last_seen_mono)
        uncertainty = min(
            config.max_uncertainty_norm,
            config.uncertainty_base_norm
            + config.uncertainty_growth_norm_s * age
            + 0.25 * self.speed_norm_s * config.prediction_horizon_s)
        predicted = self.predict(config.prediction_horizon_s)
        hit_ratio = self.hits / max(1, self.hits + self.misses)
        recency = math.exp(-age / 0.55) if age > 0 else 1.0
        quality = max(0.0, min(1.0,
                              0.45 * self.confidence
                              + 0.35 * hit_ratio
                              + 0.20 * recency))
        return TrackSnapshot(
            track_id=self.track_id,
            fish_class=self.fish_class,
            state=self.state,
            center_norm=self.center_norm,
            bbox_norm=self.bbox_norm,
            velocity_norm_s=self.velocity_norm_s,
            predicted_center_norm=predicted,
            prediction_horizon_s=config.prediction_horizon_s,
            position_uncertainty_norm=uncertainty,
            confidence=self.confidence,
            quality=quality,
            hits=self.hits,
            misses=self.misses,
            first_seen_mono=self.first_seen_mono,
            last_seen_mono=self.last_seen_mono,
            last_frame_id=self.last_frame_id,
            last_frame_seq=self.last_frame_seq,
            observation_age_s=age,
            track_age_s=max(0.0, now_mono - self.first_seen_mono),
            reacquired=self.reacquired,
            velocity_comparable=self.velocity_comparable,
            extra={"class_history": tuple(self.class_history[-5:]),
                   "velocity_dt_s": round(self.velocity_dt_s, 6),
                   "timestamp_anomalies": self.timestamp_anomalies},
        )

    @property
    def speed_norm_s(self) -> float:
        return math.hypot(*self.velocity_norm_s)

    def predict(self, horizon_s: float) -> tuple[float, float]:
        x = self.center_norm[0] + self.velocity_norm_s[0] * horizon_s
        y = self.center_norm[1] + self.velocity_norm_s[1] * horizon_s
        return (max(0.0, min(1.0, x)), max(0.0, min(1.0, y)))


@dataclass(frozen=True)
class TrackUpdate:
    frame: FrameIdentity
    status: FrameStatus
    tracks: tuple[TrackSnapshot, ...]
    new_track_ids: tuple[str, ...] = ()
    lost_track_ids: tuple[str, ...] = ()
    expired_track_ids: tuple[str, ...] = ()
    reacquired_track_ids: tuple[str, ...] = ()
    duplicate: bool = False
    out_of_order: bool = False
    identity_changed: bool = False
    dt_s: float = 0.0
    detail: str = ""
    counts: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "frame_id": self.frame.frame_id,
            "status": self.status.value,
            "duplicate": self.duplicate,
            "out_of_order": self.out_of_order,
            "identity_changed": self.identity_changed,
            "dt_s": round(self.dt_s, 6),
            "tracks": [t.as_dict() for t in self.tracks],
            "new_track_ids": list(self.new_track_ids),
            "lost_track_ids": list(self.lost_track_ids),
            "expired_track_ids": list(self.expired_track_ids),
            "reacquired_track_ids": list(self.reacquired_track_ids),
            "detail": self.detail,
            "counts": dict(self.counts),
        }


class FishTracker:
    def __init__(self, config: TrackerConfig | None = None) -> None:
        self.config = config or TrackerConfig()
        self._tracks: list[_Track] = []
        self._next_id = 1
        self._identity_key: tuple[str, str, str] | None = None
        self._last_frame_id: str | None = None
        self._last_seq: int | None = None
        self._last_observation_mono: float | None = None
        self._last_update: TrackUpdate | None = None
        self.reset_reason = ""
        #: Diagnostics: intervals where velocity was suppressed because camera
        #: motion was unknown, and observations with an inconsistent clock.
        self.motion_unavailable_intervals = 0
        self.motion_compensated_intervals = 0
        self.timestamp_anomalies = 0

    # -- identity helpers -------------------------------------------------
    def reset(self, *, reason: str = "reset") -> None:
        self._tracks.clear()
        self._identity_key = None
        self._last_frame_id = None
        self._last_seq = None
        self._last_observation_mono = None
        self._last_update = None
        self.reset_reason = reason

    def _new_track(self, det: Detection, observed_mono: float) -> _Track:
        track = _Track(
            track_id=f"trk-{self._next_id:04d}",
            fish_class=det.fish_class,
            bbox_norm=det.bbox_norm,
            center_norm=det.center_norm,
            velocity_norm_s=(0.0, 0.0),
            confidence=det.confidence,
            hits=1,
            misses=0,
            first_seen_mono=observed_mono,
            last_seen_mono=observed_mono,
            last_frame_id=det.frame.frame_id,
            last_frame_seq=det.frame.seq,
            state=TrackState.TENTATIVE,
            last_hit_mono=observed_mono,
        )
        self._next_id += 1
        track.class_history.append(det.fish_class.value)
        return track

    def _snapshot_all(self, now_mono: float) -> tuple[TrackSnapshot, ...]:
        return tuple(t.snapshot(now_mono, self.config)
                     for t in self._tracks
                     if t.state != TrackState.EXPIRED)

    def snapshots(self, now_mono: float) -> tuple[TrackSnapshot, ...]:
        """Current snapshots without advancing association or misses."""
        return self._snapshot_all(now_mono)

    @staticmethod
    def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1])

    def _gate(self, track: _Track, dt_s: float, lost_age_s: float) -> float:
        cfg = self.config
        gate = cfg.base_gate_norm + min(
            cfg.max_gate_norm, cfg.speed_gate_norm_s * max(0.0, dt_s))
        if track.state == TrackState.LOST:
            gate *= cfg.lost_gate_scale
        # Uncertainty after a disappearance grows with the time since the
        # last observation, not with the frame cadence.
        gate += min(0.12, cfg.uncertainty_growth_norm_s
                    * max(0.0, lost_age_s))
        return min(cfg.max_gate_norm * cfg.lost_gate_scale, gate)

    @staticmethod
    def _motion_matches(motion: CameraMotionHint, dt_s: float) -> bool:
        if not motion.comparable:
            return False
        if motion.interval_s <= 0.0:
            return True
        tolerance = max(0.08, 0.35 * max(0.0, dt_s))
        return abs(max(0.0, dt_s) - motion.interval_s) <= tolerance

    def _associate(self, dets: list[Detection], observed_now: float,
                   motion: CameraMotionHint | None
                   ) -> tuple[list[tuple[int, int, float]],
                              list[int], list[int]]:
        cfg = self.config
        pairs: list[tuple[float, int, int]] = []
        for ti, track in enumerate(self._tracks):
            if track.state == TrackState.EXPIRED:
                continue
            lost_age = max(0.0, observed_now - track.last_seen_mono)
            # Only compensate when the hint actually describes this interval.
            # A multi-frame gap has unobserved camera motion in between.
            if motion is not None and self._motion_matches(motion, lost_age):
                shift = (motion.dx_norm, motion.dy_norm)
            else:
                shift = (0.0, 0.0)
            gate = self._gate(track, lost_age, lost_age)
            # Extrapolating a noisy velocity over a long gap lands nowhere
            # useful.  Use a short prediction horizon and also consider the
            # last observed center; the closer of the two is the robust
            # association distance.
            predicted = track.predict(min(lost_age,
                                          cfg.max_association_prediction_s))
            for di, det in enumerate(dets):
                if det.confidence < cfg.min_detection_confidence:
                    continue
                center_c = (det.center_norm[0] - shift[0],
                            det.center_norm[1] - shift[1])
                bbox_c = (det.bbox_norm[0] - shift[0],
                          det.bbox_norm[1] - shift[1],
                          det.bbox_norm[2] - shift[0],
                          det.bbox_norm[3] - shift[1])
                dist = min(self._distance(predicted, center_c),
                           self._distance(track.center_norm, center_c))
                iou = bbox_iou(track.bbox_norm, bbox_c)
                if dist > gate and iou < cfg.iou_gate:
                    continue
                class_penalty = (0.0 if det.fish_class == track.fish_class
                                 else cfg.class_switch_penalty)
                cost = (dist / max(gate, 1e-6)
                        + (1.0 - iou) * 0.30
                        + class_penalty
                        + (1.0 - det.confidence) * 0.05)
                pairs.append((cost, ti, di))
        pairs.sort(key=lambda p: p[0])
        used_t: set[int] = set()
        used_d: set[int] = set()
        matches: list[tuple[int, int, float]] = []
        for cost, ti, di in pairs:
            if ti in used_t or di in used_d:
                continue
            used_t.add(ti)
            used_d.add(di)
            matches.append((ti, di, cost))
        unmatched_t = [i for i in range(len(self._tracks))
                       if i not in used_t and self._tracks[i].state != TrackState.EXPIRED]
        unmatched_d = [i for i in range(len(dets)) if i not in used_d]
        return matches, unmatched_t, unmatched_d

    def _update_track(self, track: _Track, det: Detection,
                      observed_mono: float,
                      motion: CameraMotionHint | None) -> bool:
        """Apply one observation, using observation time for all intervals.

        Returns ``False`` when the observation timestamp is inconsistent with
        the track history; the track is left untouched in that case.
        """
        cfg = self.config
        dt = observed_mono - track.last_seen_mono
        if dt <= 1e-9:
            track.timestamp_anomalies += 1
            self.timestamp_anomalies += 1
            return False
        comparable = True
        if motion is not None:
            if not self._motion_matches(motion, dt):
                comparable = False
            else:
                self.motion_compensated_intervals += 1
        if not comparable:
            self.motion_unavailable_intervals += 1
        delta_x = det.center_norm[0] - track.center_norm[0]
        delta_y = det.center_norm[1] - track.center_norm[1]
        if comparable and motion is not None and motion.comparable:
            # Background shift previous -> current; remove it before charging
            # the residual displacement to the fish.
            delta_x -= motion.dx_norm
            delta_y -= motion.dy_norm
        if comparable and dt >= cfg.min_motion_dt_s:
            measured_vx = delta_x / dt
            measured_vy = delta_y / dt
            speed = math.hypot(measured_vx, measured_vy)
            if speed > cfg.max_speed_norm_s:
                scale = cfg.max_speed_norm_s / speed
                measured_vx *= scale
                measured_vy *= scale
            alpha = cfg.velocity_alpha
            track.velocity_norm_s = (
                alpha * measured_vx + (1.0 - alpha) * track.velocity_norm_s[0],
                alpha * measured_vy + (1.0 - alpha) * track.velocity_norm_s[1],
            )
            track.velocity_dt_s = dt
        track.velocity_comparable = comparable
        track.center_norm = det.center_norm
        track.bbox_norm = det.bbox_norm
        track.confidence = (cfg.confidence_alpha * det.confidence
                            + (1.0 - cfg.confidence_alpha) * track.confidence)
        track.fish_class = det.fish_class
        track.class_history.append(det.fish_class.value)
        track.hits += 1
        track.misses = 0
        was_lost = track.state == TrackState.LOST
        track.state = (TrackState.CONFIRMED
                       if track.hits >= cfg.confirm_hits else TrackState.TENTATIVE)
        track.reacquired = bool(was_lost)
        track.last_seen_mono = observed_mono
        track.last_hit_mono = observed_mono
        track.last_frame_id = det.frame.frame_id
        track.last_frame_seq = det.frame.seq
        return True

    def update(self, identity: FrameIdentity, detections: Iterable[Detection],
               *, now_mono: float | None = None,
               motion: CameraMotionHint | None = None) -> TrackUpdate:
        # ``now`` is the processing clock and is only used for snapshot ages /
        # uncertainty.  Association, velocity, misses and expiry use the
        # observation clock carried by the frame identity, so a slow inference
        # or a delayed batch cannot rejuvenate an old observation.
        now = float(now_mono if now_mono is not None else time.monotonic())
        cfg = self.config
        observed_now = float(identity.decode_mono)
        raw_dets = [d for d in detections
                    if d.valid and d.frame.frame_id == identity.frame_id]
        dets: list[Detection] = []
        det_obs: list[float] = []
        rejected_time = 0
        for det in raw_dets:
            t = det.observed_mono
            if (t is None or not math.isfinite(float(t)) or float(t) <= 0.0
                    or abs(float(t) - observed_now) > 1e-3):
                rejected_time += 1
                self.timestamp_anomalies += 1
                continue
            dets.append(det)
            det_obs.append(float(t))

        if not identity.geometry_valid:
            return self._no_update(identity, FrameStatus.INVALID_GEOMETRY,
                                   "geometry invalid")
        if identity.stream_state != "live":
            return self._no_update(identity, FrameStatus.STREAM_NOT_LIVE,
                                   f"stream {identity.stream_state}")
        if not identity.tracking_time_allowed:
            return self._no_update(identity, FrameStatus.INVALID_TIME,
                                   "frame time invalid")
        if not math.isfinite(observed_now) or observed_now <= 0.0:
            return self._no_update(identity, FrameStatus.INVALID_TIME,
                                   "observation time unusable")
        if self._identity_key is not None and identity.identity_key != self._identity_key:
            self._tracks.clear()
            self._identity_key = identity.identity_key
            self._last_frame_id = None
            self._last_seq = None
            self._last_observation_mono = None
            identity_changed = True
        else:
            identity_changed = False
            self._identity_key = identity.identity_key
        if (not identity_changed
                and (identity.frame_id == self._last_frame_id
                     or identity.seq == self._last_seq)):
            return self._no_update(identity, FrameStatus.DUPLICATE,
                                   "duplicate frame_id/seq", duplicate=True)
        if (not identity_changed and self._last_observation_mono is not None
                and observed_now < self._last_observation_mono - 1e-9):
            return self._no_update(identity, FrameStatus.OUT_OF_ORDER,
                                   "observation time went backwards",
                                   out_of_order=True)

        dt_s = 0.0 if self._last_observation_mono is None else max(
            0.0, observed_now - self._last_observation_mono)
        matches, unmatched_t, unmatched_d = self._associate(
            dets, observed_now, motion)

        new_ids: list[str] = []
        lost_ids: list[str] = []
        expired_ids: list[str] = []
        reacquired_ids: list[str] = []
        applied = 0
        time_rejected = 0
        for ti, di, _cost in matches:
            track = self._tracks[ti]
            was_lost = track.state == TrackState.LOST
            if self._update_track(track, dets[di], det_obs[di], motion):
                applied += 1
                if was_lost:
                    reacquired_ids.append(track.track_id)
            else:
                time_rejected += 1

        for ti in unmatched_t:
            track = self._tracks[ti]
            track.misses += 1
            age_lost = max(0.0, observed_now - track.last_seen_mono)
            track.velocity_norm_s = (track.velocity_norm_s[0] * 0.75,
                                     track.velocity_norm_s[1] * 0.75)
            if track.hits >= cfg.confirm_hits:
                if age_lost >= cfg.max_lost_s:
                    track.state = TrackState.EXPIRED
                    expired_ids.append(track.track_id)
                else:
                    if track.state != TrackState.LOST:
                        track.state = TrackState.LOST
                        lost_ids.append(track.track_id)
            elif age_lost >= cfg.max_tentative_age_s:
                track.state = TrackState.EXPIRED
                expired_ids.append(track.track_id)

        # New detections create tentative identities.  A lost track already
        # had its chance in the association gate above.
        for di in unmatched_d:
            if len([t for t in self._tracks if t.state != TrackState.EXPIRED]) >= cfg.max_tracks:
                break
            track = self._new_track(dets[di], det_obs[di])
            self._tracks.append(track)
            new_ids.append(track.track_id)

        self._tracks = [t for t in self._tracks if t.state != TrackState.EXPIRED]
        self._last_frame_id = identity.frame_id
        self._last_seq = identity.seq
        self._last_observation_mono = observed_now
        snapshots = self._snapshot_all(now)
        counts = {
            "active": len(snapshots),
            "confirmed": sum(1 for s in snapshots
                             if s.state == TrackState.CONFIRMED),
            "tentative": sum(1 for s in snapshots
                             if s.state == TrackState.TENTATIVE),
            "lost": sum(1 for s in snapshots if s.state == TrackState.LOST),
            "motion_compensated": self.motion_compensated_intervals,
            "motion_unavailable": self.motion_unavailable_intervals,
            "timestamp_anomalies": self.timestamp_anomalies,
        }
        detail = "updated"
        if rejected_time or time_rejected:
            detail = (f"updated; rejected_observation_time="
                      f"{rejected_time + time_rejected}")
        update = TrackUpdate(
            frame=identity, status=FrameStatus.OK, tracks=snapshots,
            new_track_ids=tuple(new_ids), lost_track_ids=tuple(lost_ids),
            expired_track_ids=tuple(expired_ids),
            reacquired_track_ids=tuple(reacquired_ids),
            identity_changed=identity_changed, dt_s=dt_s,
            detail=detail, counts=counts)
        self._last_update = update
        return update

    def _no_update(self, identity: FrameIdentity, status: FrameStatus,
                   detail: str, *, duplicate: bool = False,
                   out_of_order: bool = False) -> TrackUpdate:
        previous = self._last_update
        tracks = previous.tracks if previous is not None else ()
        update = TrackUpdate(
            frame=identity, status=status, tracks=tracks,
            duplicate=duplicate, out_of_order=out_of_order,
            detail=detail,
            counts=(dict(previous.counts) if previous is not None else {}))
        self._last_update = update
        return update