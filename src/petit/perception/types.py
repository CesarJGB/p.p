"""Canonical P11 perception contract for fish detection, tracking and aiming.

This module is deliberately dependency-free (standard library only).  It is the
single vocabulary shared by the VPS pipeline, the offline replay and the future
Android port.  Pixel/frame coordinates are normalised to ``[0, 1]``; the
contract never invents physical distances, 3-D positions or species labels.

Distinctions that callers must preserve:

* ``Evidence.OBSERVED`` — measured in the current (or a previous) frame.
* ``Evidence.ESTIMATED`` — derived from a track model, never measured.
* ``Evidence.UNKNOWN`` — not available; consumers must not guess.

A detection/reference is only actionable when the frame identity is valid, the
session/geometry/epoch match, the frame is fresh and the tracker/selector have
enough evidence.  E01's PTS identity and E03's frame/session/geometry/epoch
guarantees are kept explicitly in :class:`FrameIdentity`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable

SCHEMA_DETECTION = "petit.p11.detection.v1"
SCHEMA_BATCH = "petit.p11.detection_batch.v1"
SCHEMA_TRACK = "petit.p11.track.v1"
SCHEMA_AIM = "petit.p11.aim_target.v1"
SCHEMA_RESULT = "petit.p11.perception_result.v1"

#: Default maximum age of a frame for tracking/selection.  E03 uses 1.0 s;
#: P11 keeps that value as the conservative default.
DEFAULT_MAX_FRAME_AGE_S = 1.0


class Evidence(StrEnum):
    OBSERVED = "observed"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CameraMotionHint:
    """Background displacement between two frames, supplied by P12.

    ``dx_norm``/``dy_norm`` describe how the *background* apparent position
    moved from the previous frame to the current one, in normalised frame
    coordinates.  They are a frame-difference estimate, not a physical camera
    angle.  ``status`` is ``valid`` when the estimator had enough inliers,
    ``degraded`` when it is usable but weak, and ``unknown`` when the caller
    explicitly has no trustworthy estimate.

    ``None`` passed to the tracker means "the caller did not ask for camera
    compensation" (legacy P11 behaviour).  A hint with ``unknown`` status means
    "the caller asked, and no trustworthy estimate exists": the tracker then
    keeps positions but must not update fish velocity from that interval.
    """

    dx_norm: float = 0.0
    dy_norm: float = 0.0
    quality: float = 0.0
    status: str = "unknown"
    model: str = "none"
    #: Observation interval this displacement refers to.  ``0`` means the
    #: caller did not state it (legacy); a positive value lets the tracker
    #: reject compensation across a longer multi-frame gap.
    interval_s: float = 0.0

    @property
    def comparable(self) -> bool:
        return self.status in ("valid", "degraded")

    @classmethod
    def unknown(cls, *, model: str = "none") -> "CameraMotionHint":
        return cls(status="unknown", model=model)

    def as_dict(self) -> dict:
        return {"dx_norm": _r(self.dx_norm), "dy_norm": _r(self.dy_norm),
                "quality": _r(self.quality, 4), "status": self.status,
                "model": self.model, "interval_s": _r(self.interval_s),
                "comparable": self.comparable}


class DetectionValidity(StrEnum):
    VALID = "valid"
    REJECTED = "rejected"


class FrameStatus(StrEnum):
    OK = "ok"
    DUPLICATE = "duplicate"
    STALE = "stale"
    OUT_OF_ORDER = "out_of_order"
    INVALID_TIME = "invalid_time"
    INVALID_GEOMETRY = "invalid_geometry"
    STREAM_NOT_LIVE = "stream_not_live"
    IDENTITY_CHANGED = "identity_changed"
    DETECTOR_ERROR = "detector_error"


class TrackState(StrEnum):
    TENTATIVE = "tentative"
    CONFIRMED = "confirmed"
    LOST = "lost"
    EXPIRED = "expired"


class FishClass(StrEnum):
    FISH = "fish"
    GOLD_FISH = "gold_fish"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: Any) -> "FishClass":
        raw = str(value or "").strip().lower().replace("-", "_")
        if raw in ("fish", "normal", "0"):
            return cls.FISH
        if raw in ("gold_fish", "gold", "1"):
            return cls.GOLD_FISH
        return cls.UNKNOWN


class SelectionStatus(StrEnum):
    SELECTED = "selected"
    HELD = "held"                 # duplicate/stale frame: previous target carried
    ABSTAINED = "abstained"
    NONE = "none"


def _r(value: float | None, ndigits: int = 6) -> float | None:
    if value is None:
        return None
    return round(float(value), ndigits)


def _bbox_center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((bbox[0] + bbox[2]) * 0.5, (bbox[1] + bbox[3]) * 0.5)


def _bbox_area(bbox: tuple[float, float, float, float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def bbox_iou(a: tuple[float, float, float, float],
             b: tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = _bbox_area(a) + _bbox_area(b) - inter
    return 0.0 if union <= 0 else inter / union


@dataclass(frozen=True)
class FrameIdentity:
    """Identity and temporal provenance of one frame (E01/E03 compatible)."""

    frame_id: str
    seq: int
    session_id: str
    geometry_id: str
    epoch_id: str
    decode_mono: float
    width: int
    height: int
    time_valid: bool = True
    geometry_valid: bool = True
    stream_state: str = "live"
    #: ``pts_verified`` for live E01 frames, ``replay_clock`` for offline
    #: sequences whose timestamps come from an evidence manifest, ``unknown``
    #: when no trustworthy time exists.
    temporal_provenance: str = "pts_verified"
    replay: bool = False
    wall_clock_observed: float | None = None
    #: Optional capture-time evidence.  ``decode_mono`` is when the decoder
    #: returned the picture, which may be *after* the capture instant.  A
    #: consumer that must prove an observation was captured after a gesture
    #: needs either a verified capture timestamp (same monotonic domain) or a
    #: measured upper bound for capture→decode.  Both default to unknown: no
    #: consumer may infer a capture instant from ``decode_mono`` alone.
    capture_mono: float | None = None
    capture_time_source: str = "unknown"
    #: Measured upper bound of ``decode_mono - capture_mono`` when known.
    max_capture_to_decode_s: float | None = None
    #: Host monotonic receive instant, when the capture path publishes it.
    recv_mono: float | None = None

    @classmethod
    def from_packet(cls, packet: Any, *, replay: bool = False,
                    temporal_provenance: str | None = None) -> "FrameIdentity":
        time_valid = bool(getattr(packet, "time_valid", False))
        if temporal_provenance is None:
            temporal_provenance = "pts_verified" if time_valid else "unknown"
        return cls(
            frame_id=str(getattr(packet, "frame_id", "") or
                         f"{getattr(packet, 'geometry_id', '?')}:"
                         f"{getattr(packet, 'seq', -1)}"),
            seq=int(getattr(packet, "seq", -1)),
            session_id=str(getattr(packet, "session_id", "")),
            geometry_id=str(getattr(packet, "geometry_id", "")),
            epoch_id=str(getattr(packet, "epoch_id", "")),
            decode_mono=float(getattr(packet, "decode_mono", 0.0)),
            width=int(getattr(packet, "width", 0) or 0),
            height=int(getattr(packet, "height", 0) or 0),
            time_valid=time_valid,
            geometry_valid=bool(getattr(packet, "geometry_valid", True)),
            stream_state=str(getattr(packet, "stream_state", "live")),
            temporal_provenance=str(temporal_provenance),
            replay=bool(replay),
            wall_clock_observed=getattr(packet, "wall_clock_observed", None),
            capture_mono=getattr(packet, "capture_mono", None),
            capture_time_source=str(getattr(packet, "capture_time_source",
                                             "unknown")),
            max_capture_to_decode_s=getattr(
                packet, "max_capture_to_decode_s", None),
            recv_mono=getattr(packet, "recv_mono", None),
        )

    @classmethod
    def replay_frame(cls, *, frame_id: str, seq: int, decode_mono: float,
                     width: int, height: int, session_id: str,
                     geometry_id: str, epoch_id: str,
                     temporal_provenance: str = "replay_clock",
                     stream_state: str = "live") -> "FrameIdentity":
        return cls(frame_id=frame_id, seq=seq, session_id=session_id,
                   geometry_id=geometry_id, epoch_id=epoch_id,
                   decode_mono=float(decode_mono), width=int(width),
                   height=int(height), time_valid=False,
                   geometry_valid=True, stream_state=stream_state,
                   temporal_provenance=temporal_provenance, replay=True)

    @property
    def tracking_time_allowed(self) -> bool:
        return (self.decode_mono > 0.0
                and self.temporal_provenance in ("pts_verified", "replay_clock"))

    @property
    def identity_key(self) -> tuple[str, str, str]:
        return (self.session_id, self.geometry_id, self.epoch_id)

    def age_s(self, now_mono: float) -> float:
        return max(0.0, float(now_mono) - self.decode_mono)

    def same_identity(self, other: "FrameIdentity") -> bool:
        return self.identity_key == other.identity_key

    def as_dict(self) -> dict:
        return {
            "frame_id": self.frame_id,
            "seq": self.seq,
            "session_id": self.session_id,
            "geometry_id": self.geometry_id,
            "epoch_id": self.epoch_id,
            "decode_mono": _r(self.decode_mono),
            "width": self.width,
            "height": self.height,
            "time_valid": self.time_valid,
            "geometry_valid": self.geometry_valid,
            "stream_state": self.stream_state,
            "temporal_provenance": self.temporal_provenance,
            "replay": self.replay,
            "tracking_time_allowed": self.tracking_time_allowed,
            "capture_mono": _r(self.capture_mono),
            "capture_time_source": self.capture_time_source,
            "max_capture_to_decode_s": _r(self.max_capture_to_decode_s),
            "recv_mono": _r(self.recv_mono),
        }


@dataclass(frozen=True)
class Occluder:
    """A known visual occluder (e.g. the bobber) supplied by the integrator."""

    bbox_norm: tuple[float, float, float, float]
    label: str = "occluder"
    confidence: float = 1.0
    source: str = "context"
    evidence: Evidence = Evidence.OBSERVED

    @property
    def center(self) -> tuple[float, float]:
        return _bbox_center(self.bbox_norm)

    def contains(self, point: tuple[float, float],
                 margin: float = 0.0) -> bool:
        x1, y1, x2, y2 = self.bbox_norm
        return (x1 - margin <= point[0] <= x2 + margin
                and y1 - margin <= point[1] <= y2 + margin)

    def as_dict(self) -> dict:
        return {"bbox_norm": [_r(v) for v in self.bbox_norm],
                "label": self.label, "confidence": _r(self.confidence),
                "source": self.source, "evidence": self.evidence.value}


@dataclass(frozen=True)
class DetectionContext:
    """Optional context supplied by the caller, never inferred by the detector."""

    roi_norm: tuple[float, float, float, float] | None = None
    exclusion_rois: tuple[tuple[float, float, float, float], ...] = ()
    occluders: tuple[Occluder, ...] = ()
    water_mask: Any = None          # optional HxW uint8/bool, 1 = water
    notes: tuple[str, ...] = ()
    source: str = "caller"

    def as_dict(self) -> dict:
        return {
            "roi_norm": None if self.roi_norm is None else [_r(v) for v in self.roi_norm],
            "exclusion_rois": [[_r(v) for v in r] for r in self.exclusion_rois],
            "occluders": [o.as_dict() for o in self.occluders],
            "water_mask": bool(self.water_mask is not None),
            "notes": list(self.notes),
            "source": self.source,
        }


@dataclass(frozen=True)
class RawDetection:
    """Detector output in full-frame pixel coordinates, before P11 gating."""

    bbox_px: tuple[float, float, float, float]
    confidence: float
    class_id: int
    class_name: str
    source: str
    raw_index: int = 0

    @property
    def center_px(self) -> tuple[float, float]:
        return _bbox_center(self.bbox_px)

    def as_dict(self) -> dict:
        return {"bbox_px": [_r(v, 3) for v in self.bbox_px],
                "confidence": _r(self.confidence, 6),
                "class_id": self.class_id, "class_name": self.class_name,
                "source": self.source, "raw_index": self.raw_index}


@dataclass(frozen=True)
class Detection:
    """One canonical detection, valid or explicitly rejected with a reason."""

    detection_id: str
    frame: FrameIdentity
    observed_mono: float
    bbox_norm: tuple[float, float, float, float]
    center_norm: tuple[float, float]
    aim_point_norm: tuple[float, float]
    confidence: float
    fish_class: FishClass
    validity: DetectionValidity
    source: str
    aim_point_source: str = "bbox_center"
    evidence: Evidence = Evidence.OBSERVED
    rejection_reason: str | None = None
    bbox_px: tuple[float, float, float, float] | None = None
    roi_norm: tuple[float, float, float, float] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return self.validity == DetectionValidity.VALID

    @property
    def area_norm(self) -> float:
        return _bbox_area(self.bbox_norm)

    def age_at(self, now_mono: float) -> float:
        return max(0.0, float(now_mono) - self.observed_mono)

    def as_dict(self, *, now_mono: float | None = None) -> dict:
        return {
            "schema": SCHEMA_DETECTION,
            "detection_id": self.detection_id,
            "frame": self.frame.as_dict(),
            "observed_mono": _r(self.observed_mono),
            "age_s": _r(self.age_at(now_mono)) if now_mono is not None else None,
            "bbox_norm": [_r(v) for v in self.bbox_norm],
            "bbox_px": None if self.bbox_px is None else [_r(v, 3) for v in self.bbox_px],
            "center_norm": [_r(self.center_norm[0]), _r(self.center_norm[1])],
            "aim_point_norm": [_r(self.aim_point_norm[0]),
                               _r(self.aim_point_norm[1])],
            "aim_point_source": self.aim_point_source,
            "confidence": _r(self.confidence, 6),
            "class": self.fish_class.value,
            "validity": self.validity.value,
            "valid": self.valid,
            "rejection_reason": self.rejection_reason,
            "evidence": self.evidence.value,
            "source": self.source,
            "roi_norm": None if self.roi_norm is None else [_r(v) for v in self.roi_norm],
            "extra": self.extra,
        }


@dataclass(frozen=True)
class DetectorDescriptor:
    detector_id: str
    model_path: str | None = None
    model_sha256: str | None = None
    model_bytes: int | None = None
    input_shape: tuple[int, ...] | None = None
    output_shape: tuple[int, ...] | None = None
    classes: tuple[str, ...] = ()
    thresholds: dict[str, float] = field(default_factory=dict)
    nms_iou: float = 0.45
    preprocessing: str = "letterbox-114-rgb-nchw-1/255"
    postprocessing_version: str = "p11-postprocess-v1"
    model_metadata: dict[str, str] = field(default_factory=dict)
    source: str = "onnxruntime-cpu"

    def as_dict(self) -> dict:
        return {
            "detector_id": self.detector_id,
            "model_path": self.model_path,
            "model_sha256": self.model_sha256,
            "model_bytes": self.model_bytes,
            "input_shape": None if self.input_shape is None else list(self.input_shape),
            "output_shape": None if self.output_shape is None else list(self.output_shape),
            "classes": list(self.classes),
            "thresholds": dict(self.thresholds),
            "nms_iou": self.nms_iou,
            "preprocessing": self.preprocessing,
            "postprocessing_version": self.postprocessing_version,
            "model_metadata": dict(self.model_metadata),
            "source": self.source,
        }


@dataclass(frozen=True)
class DetectionBatch:
    frame: FrameIdentity
    detections: tuple[Detection, ...]
    rejected: tuple[Detection, ...]
    descriptor: DetectorDescriptor
    status: FrameStatus = FrameStatus.OK
    raw_count: int = 0
    stage_ms: dict[str, float] = field(default_factory=dict)
    context: DetectionContext = field(default_factory=DetectionContext)
    detail: str = ""

    @property
    def valid_detections(self) -> tuple[Detection, ...]:
        return self.detections

    def as_dict(self, *, now_mono: float | None = None) -> dict:
        return {
            "schema": SCHEMA_BATCH,
            "frame": self.frame.as_dict(),
            "status": self.status.value,
            "detector": self.descriptor.as_dict(),
            "raw_count": self.raw_count,
            "valid_count": len(self.detections),
            "rejected_count": len(self.rejected),
            "detections": [d.as_dict(now_mono=now_mono) for d in self.detections],
            "rejected": [d.as_dict(now_mono=now_mono) for d in self.rejected],
            "stage_ms": {k: _r(v, 4) for k, v in self.stage_ms.items()},
            "context": self.context.as_dict(),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class TrackSnapshot:
    track_id: str
    fish_class: FishClass
    state: TrackState
    center_norm: tuple[float, float]
    bbox_norm: tuple[float, float, float, float]
    velocity_norm_s: tuple[float, float]
    predicted_center_norm: tuple[float, float]
    prediction_horizon_s: float
    position_uncertainty_norm: float
    confidence: float
    quality: float
    hits: int
    misses: int
    first_seen_mono: float
    last_seen_mono: float
    last_frame_id: str
    last_frame_seq: int
    observation_age_s: float
    track_age_s: float
    reacquired: bool = False
    velocity_comparable: bool = True
    evidence: Evidence = Evidence.OBSERVED
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def speed_norm_s(self) -> float:
        return math.hypot(*self.velocity_norm_s)

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_TRACK,
            "track_id": self.track_id,
            "class": self.fish_class.value,
            "state": self.state.value,
            "center_norm": [_r(self.center_norm[0]), _r(self.center_norm[1])],
            "bbox_norm": [_r(v) for v in self.bbox_norm],
            "velocity_norm_s": [_r(self.velocity_norm_s[0], 6),
                                _r(self.velocity_norm_s[1], 6)],
            "speed_norm_s": _r(self.speed_norm_s, 6),
            "predicted_center_norm": [_r(self.predicted_center_norm[0]),
                                      _r(self.predicted_center_norm[1])],
            "prediction_horizon_s": _r(self.prediction_horizon_s, 4),
            "position_uncertainty_norm": _r(self.position_uncertainty_norm, 6),
            "confidence": _r(self.confidence, 6),
            "quality": _r(self.quality, 6),
            "hits": self.hits,
            "misses": self.misses,
            "first_seen_mono": _r(self.first_seen_mono),
            "last_seen_mono": _r(self.last_seen_mono),
            "last_frame_id": self.last_frame_id,
            "last_frame_seq": self.last_frame_seq,
            "observation_age_s": _r(self.observation_age_s, 6),
            "track_age_s": _r(self.track_age_s, 6),
            "reacquired": self.reacquired,
            "velocity_comparable": self.velocity_comparable,
            "evidence": self.evidence.value,
            "extra": self.extra,
        }


@dataclass
class ScoredCandidate:
    track: TrackSnapshot
    score: float
    terms: dict[str, float] = field(default_factory=dict)
    eligible: bool = True
    ineligible_reason: str | None = None

    def as_dict(self) -> dict:
        return {"track_id": self.track.track_id,
                "score": _r(self.score, 6),
                "terms": {k: _r(v, 6) for k, v in self.terms.items()},
                "eligible": self.eligible,
                "ineligible_reason": self.ineligible_reason}


@dataclass(frozen=True)
class Prediction:
    center_norm: tuple[float, float]
    horizon_s: float
    uncertainty_norm: float
    evidence: Evidence = Evidence.ESTIMATED

    def as_dict(self) -> dict:
        return {"center_norm": [_r(self.center_norm[0]),
                                _r(self.center_norm[1])],
                "horizon_s": _r(self.horizon_s, 4),
                "uncertainty_norm": _r(self.uncertainty_norm, 6),
                "evidence": self.evidence.value}


@dataclass(frozen=True)
class AimTarget:
    """Stable output for P12/P14; never includes an invented physical range."""

    target_id: str
    fish_class: FishClass
    frame: FrameIdentity
    position_norm: tuple[float, float]
    bbox_norm: tuple[float, float, float, float]
    confidence: float
    track_confidence: float
    track_state: TrackState
    track_age_s: float
    observation_age_s: float
    prediction: Prediction
    velocity_norm_s: tuple[float, float]
    uncertainty_norm: float
    status: SelectionStatus
    reason: str
    selection_reason: str = ""
    abandon_reason: str | None = None
    abstain_reason: str | None = None
    valid_until_mono: float | None = None
    evidence: Evidence = Evidence.OBSERVED
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def selected(self) -> bool:
        return self.status in (SelectionStatus.SELECTED, SelectionStatus.HELD)

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_AIM,
            "target_id": self.target_id,
            "class": self.fish_class.value,
            "frame": self.frame.as_dict(),
            "position_norm": [_r(self.position_norm[0]),
                              _r(self.position_norm[1])],
            "bbox_norm": [_r(v) for v in self.bbox_norm],
            "confidence": _r(self.confidence, 6),
            "track_confidence": _r(self.track_confidence, 6),
            "track_state": self.track_state.value,
            "track_age_s": _r(self.track_age_s, 6),
            "observation_age_s": _r(self.observation_age_s, 6),
            "prediction": self.prediction.as_dict(),
            "velocity_norm_s": [_r(self.velocity_norm_s[0], 6),
                                _r(self.velocity_norm_s[1], 6)],
            "uncertainty_norm": _r(self.uncertainty_norm, 6),
            "status": self.status.value,
            "selected": self.selected,
            "reason": self.reason,
            "selection_reason": self.selection_reason,
            "abandon_reason": self.abandon_reason,
            "abstain_reason": self.abstain_reason,
            "valid_until_mono": _r(self.valid_until_mono),
            "evidence": self.evidence.value,
            "extra": self.extra,
        }


@dataclass(frozen=True)
class PerceptionResult:
    frame: FrameIdentity
    frame_status: FrameStatus
    batch: DetectionBatch
    tracks: tuple[TrackSnapshot, ...]
    target: AimTarget | None
    selection_status: SelectionStatus
    selection_reason: str
    abstain_reason: str | None
    candidates: tuple[ScoredCandidate, ...] = ()
    timings_ms: dict[str, float] = field(default_factory=dict)
    live: bool = False
    actionable: bool = False
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self, *, now_mono: float | None = None) -> dict:
        return {
            "schema": SCHEMA_RESULT,
            "frame": self.frame.as_dict(),
            "frame_status": self.frame_status.value,
            "batch": self.batch.as_dict(now_mono=now_mono),
            "tracks": [t.as_dict() for t in self.tracks],
            "target": None if self.target is None else self.target.as_dict(),
            "selection_status": self.selection_status.value,
            "selection_reason": self.selection_reason,
            "abstain_reason": self.abstain_reason,
            "candidates": [c.as_dict() for c in self.candidates],
            "timings_ms": {k: _r(v, 4) for k, v in self.timings_ms.items()},
            "live": self.live,
            "actionable": self.actionable,
            "diagnostics": self.diagnostics,
        }

    # -- temporal integrity ------------------------------------------------
    def freshness(self, now_mono: float, *,
                  max_age_s: float | None = None) -> dict:
        """Age of this result's frame and target at an arbitrary instant."""
        limit = (DEFAULT_MAX_FRAME_AGE_S if max_age_s is None
                 else float(max_age_s))
        frame_age = self.frame.age_s(now_mono)
        target_age = None
        target_valid = None
        if self.target is not None:
            if self.target.valid_until_mono is not None:
                target_age = max(0.0, float(now_mono)
                                 - (self.target.valid_until_mono - limit))
                target_valid = float(now_mono) <= self.target.valid_until_mono
            else:
                target_age = self.target.observation_age_s + max(
                    0.0, float(now_mono) - self.frame.decode_mono)
        return {"frame_age_s": frame_age,
                "frame_fresh": frame_age <= limit,
                "target_age_s": target_age,
                "target_valid": target_valid,
                "max_age_s": limit,
                "age_reference": "observation_time"}

    def actionable_at(self, now_mono: float, *,
                      session_id: str | None = None,
                      geometry_id: str | None = None,
                      epoch_id: str | None = None,
                      max_age_s: float | None = None) -> tuple[bool, str]:
        """Re-check actionability at consumption time.

        The pipeline already marks a slow inference as non-actionable, but a
        consumer may hold the result for a while.  This method re-evaluates the
        frame/target age and, when supplied, the current session/geometry/epoch
        identity.  It never promotes a non-actionable result.
        """
        limit = (DEFAULT_MAX_FRAME_AGE_S if max_age_s is None
                 else float(max_age_s))
        if not self.actionable:
            return False, "result_not_actionable"
        if not self.frame.tracking_time_allowed:
            return False, "frame_time_invalid"
        if session_id is not None and self.frame.session_id != session_id:
            return False, "session_changed"
        if geometry_id is not None and self.frame.geometry_id != geometry_id:
            return False, "geometry_changed"
        if epoch_id is not None and self.frame.epoch_id != epoch_id:
            return False, "epoch_changed"
        if self.frame.age_s(now_mono) > limit:
            return False, "frame_stale"
        target = self.target
        if target is None:
            return False, "no_target"
        if target.status != SelectionStatus.SELECTED:
            return False, f"target_{target.status.value}"
        if target.track_state != TrackState.CONFIRMED:
            return False, f"track_{target.track_state.value}"
        if (target.valid_until_mono is not None
                and float(now_mono) > target.valid_until_mono):
            return False, "target_expired"
        if target.observation_age_s > limit:
            return False, "observation_too_old"
        return True, "ok"