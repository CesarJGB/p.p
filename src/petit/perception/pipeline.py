"""P11 orchestration: frame identity -> detector -> tracker -> selector.

One canonical object owns the perception pipeline.  Acquisition (scrcpy or
offline replay) is outside this module, as is touch control.  The output is a
single :class:`PerceptionResult` consumable by P12/P14.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .detector import (DetectionConfig, DetectorBackend,
                       postprocess_detections)
from .selector import FishSelector, SelectionOutcome, SelectorConfig
from .tracker import FishTracker, TrackerConfig
from .types import (AimTarget, DetectionBatch, DetectionContext, Evidence,
                    FrameIdentity, FrameStatus, PerceptionResult,
                    SelectionStatus, TrackState)


@dataclass
class PerceptionConfig:
    max_frame_age_s: float = 1.0
    publish_rejected: bool = True
    live: bool | None = None

    def as_dict(self) -> dict:
        return {"max_frame_age_s": self.max_frame_age_s,
                "publish_rejected": self.publish_rejected,
                "live": self.live}


class FishPerception:
    def __init__(self, detector: DetectorBackend, *,
                 detection_config: DetectionConfig | None = None,
                 tracker: FishTracker | None = None,
                 selector: FishSelector | None = None,
                 config: PerceptionConfig | None = None,
                 context_provider: Callable[[Any, FrameIdentity],
                                             DetectionContext] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.detector = detector
        self.detection_config = detection_config or DetectionConfig()
        self.tracker = tracker or FishTracker(TrackerConfig())
        self.selector = selector or FishSelector(SelectorConfig())
        self.config = config or PerceptionConfig()
        self.context_provider = context_provider
        self._clock = clock
        self._last_frame_id: str | None = None
        self._last_seq: int | None = None
        self._last_decode_mono: float | None = None
        self._last_identity_key: tuple[str, str, str] | None = None
        self._last_result: PerceptionResult | None = None
        self.frames = 0
        self.duplicates = 0
        self.stale = 0

    def reset(self, *, reason: str = "reset") -> None:
        self.tracker.reset(reason=reason)
        self.selector.reset(reason=reason)
        self._last_frame_id = None
        self._last_seq = None
        self._last_decode_mono = None
        self._last_identity_key = None
        self._last_result = None

    # -- public API -------------------------------------------------------
    def process(self, frame: Any, packet: Any = None, *,
                identity: FrameIdentity | None = None,
                now_mono: float | None = None,
                context: DetectionContext | None = None) -> PerceptionResult:
        if identity is None:
            if packet is None:
                raise ValueError("process() needs a FrameIdentity or packet")
            identity = FrameIdentity.from_packet(
                packet, replay=self.config.live is False,
                temporal_provenance=(
                    "replay_clock" if self.config.live is False else None))
        now = float(now_mono if now_mono is not None else self._clock())
        if context is None and self.context_provider is not None:
            context = self.context_provider(frame, identity)
        context = context or DetectionContext()
        descriptor = self.detector.descriptor()

        # -- identity gates: no detector work on unusable frames ---------
        status = self._precheck(identity, now)
        if status is not FrameStatus.OK:
            return self._finish_no_inference(
                identity, status, descriptor, context, now)

        # -- detector ----------------------------------------------------
        t0 = time.perf_counter()
        try:
            run = self.detector.infer(frame, identity, context)
        except Exception as exc:  # noqa: BLE001 - report, never invent dets
            return self._finish_no_inference(
                identity, FrameStatus.DETECTOR_ERROR, descriptor, context,
                now, detail=f"{type(exc).__name__}: {exc}")
        valid, rejected = postprocess_detections(
            run, identity=identity, context=context,
            config=self.detection_config, observed_mono=identity.decode_mono,
            detector_id=descriptor.detector_id)
        t1 = time.perf_counter()
        detect_ms = (t1 - t0) * 1000.0
        stage_ms = dict(run.stage_ms)
        stage_ms["total_detector"] = detect_ms

        # -- tracker -----------------------------------------------------
        t2 = time.perf_counter()
        track_update = self.tracker.update(
            identity, valid, now_mono=now)
        t3 = time.perf_counter()
        track_ms = (t3 - t2) * 1000.0
        batch = DetectionBatch(
            frame=identity, detections=valid,
            rejected=(rejected if self.config.publish_rejected else ()),
            descriptor=descriptor, status=track_update.status,
            raw_count=len(run.raw), stage_ms=stage_ms, context=context,
            detail=run.detail)

        # A duplicate/out-of-order frame never advances the tracker, but the
        # selector may explicitly hold the previous target.
        selector_status = track_update.status
        selection = self.selector.select(
            track_update.tracks, identity, now_mono=now,
            frame_status=selector_status)
        t4 = time.perf_counter()

        self._remember(identity)
        self.frames += 1
        if selector_status == FrameStatus.DUPLICATE:
            self.duplicates += 1
        elif selector_status == FrameStatus.STALE:
            self.stale += 1

        live = (self.config.live if self.config.live is not None
                else (not identity.replay and identity.time_valid))
        actionable = bool(
            live and selector_status == FrameStatus.OK
            and selection.target is not None
            and selection.target.status == SelectionStatus.SELECTED
            and selection.target.track_state == TrackState.CONFIRMED
            and selection.target.observation_age_s <= self.config.max_frame_age_s)
        timings = {
            "detector_total": detect_ms,
            "tracker": track_ms,
            "selector": (t4 - t3) * 1000.0,
            "total": (t4 - t0) * 1000.0,
            **{f"detector_{k}": v for k, v in stage_ms.items()
               if k != "total_detector"},
        }
        result = PerceptionResult(
            frame=identity, frame_status=selector_status, batch=batch,
            tracks=track_update.tracks, target=selection.target,
            selection_status=selection.status,
            selection_reason=selection.reason,
            abstain_reason=selection.abstain_reason,
            candidates=selection.candidates, timings_ms=timings,
            live=bool(live), actionable=actionable,
            diagnostics={
                "raw_detections": len(run.raw),
                "valid_detections": len(valid),
                "rejected_detections": len(rejected),
                "frame_age_s": round(identity.age_s(now), 6),
                "tracker": track_update.as_dict(),
                "selection": selection.as_dict(),
                "detector_detail": run.detail,
            })
        self._last_result = result
        return result

    def _remember(self, identity: FrameIdentity) -> None:
        self._last_frame_id = identity.frame_id
        self._last_seq = identity.seq
        self._last_decode_mono = identity.decode_mono
        self._last_identity_key = identity.identity_key

    # -- gates ------------------------------------------------------------
    def _precheck(self, identity: FrameIdentity,
                  now: float) -> FrameStatus:
        if not identity.geometry_valid:
            return FrameStatus.INVALID_GEOMETRY
        if identity.stream_state != "live":
            return FrameStatus.STREAM_NOT_LIVE
        if not identity.tracking_time_allowed:
            return FrameStatus.INVALID_TIME
        if identity.age_s(now) > self.config.max_frame_age_s:
            return FrameStatus.STALE
        same_identity = (self._last_identity_key == identity.identity_key)
        if same_identity and (identity.frame_id == self._last_frame_id
                              or identity.seq == self._last_seq):
            return FrameStatus.DUPLICATE
        if (same_identity and self._last_decode_mono is not None
                and identity.decode_mono < self._last_decode_mono - 1e-9):
            return FrameStatus.OUT_OF_ORDER
        return FrameStatus.OK

    def _finish_no_inference(self, identity: FrameIdentity,
                             status: FrameStatus, descriptor, context,
                             now: float, detail: str = ""
                             ) -> PerceptionResult:
        t0 = time.perf_counter()
        # Gated frames never advance association, misses or velocity.  The
        # tracker only exposes its current snapshots with growing ages.
        tracks = self.tracker.snapshots(now)
        selection = self.selector.select(
            tracks, identity, now_mono=now, frame_status=status)
        batch = DetectionBatch(
            frame=identity, detections=(), rejected=(),
            descriptor=descriptor, status=status,
            raw_count=0, stage_ms={}, context=context, detail=detail)
        self.frames += 1
        if status == FrameStatus.DUPLICATE:
            self.duplicates += 1
        elif status == FrameStatus.STALE:
            self.stale += 1
        live = (self.config.live if self.config.live is not None
                else (not identity.replay and identity.time_valid))
        result = PerceptionResult(
            frame=identity, frame_status=status, batch=batch,
            tracks=tracks, target=selection.target,
            selection_status=selection.status,
            selection_reason=selection.reason,
            abstain_reason=selection.abstain_reason,
            candidates=selection.candidates,
            timings_ms={"total": (time.perf_counter() - t0) * 1000.0},
            live=bool(live), actionable=False,
            diagnostics={"gated": True, "detail": detail or status.value,
                         "selection": selection.as_dict()})
        self._remember(identity)
        self._last_result = result
        return result

    @property
    def last_result(self) -> PerceptionResult | None:
        return self._last_result
