"""P11 canonical fish detector and post-processing.

The ONNX graph is the existing ``fish_det.onnx`` (YOLOv8n, 640x384, classes
``fish``/``gold_fish``).  It is *not* replaced or retrained here.  The audit
showed that its raw output is useful but that the old integration lacked
context gating, a class-specific threshold and temporal identity.  This module
therefore separates:

* preprocessing (ROI crop + letterbox 114 + RGB/NCHW + 1/255),
* inference (ONNX Runtime CPU, explicit input/output contract),
* post-processing (geometry inversion, NMS, HUD/ROI/occluder/water gates),
* the canonical :class:`~petit.perception.types.Detection` contract.

Only this module imports OpenCV/NumPy/ONNX Runtime.  The tracker and selector
are stdlib-only, which keeps the future Android port of those layers small.
"""
from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Protocol

from .types import (Detection, DetectionContext, DetectionValidity,
                    DetectorDescriptor, Evidence, FishClass, FrameIdentity,
                    RawDetection, bbox_iou)

DEFAULT_INPUT_SIZE = (640, 384)
DEFAULT_CLASSES = ("fish", "gold_fish")

#: Conservative default exclusions derived from the measured false positives
#: (right-hand action icon and top HUD).  They are configuration, not game
#: rules, and can be disabled or extended per session.
DEFAULT_EXCLUSION_ROIS: tuple[tuple[float, float, float, float], ...] = (
    (0.00, 0.00, 0.36, 0.13),   # top-left notification area
    (0.62, 0.00, 1.00, 0.14),   # top-right HUD
    (0.84, 0.42, 1.00, 0.92),   # right action-button column
    (0.00, 0.93, 1.00, 1.00),   # bottom UI strip
)


@dataclass(frozen=True)
class DetectionConfig:
    input_size: tuple[int, int] = DEFAULT_INPUT_SIZE
    fish_conf: float = 0.28
    gold_conf: float = 0.35
    nms_iou: float = 0.45
    min_area_norm: float = 0.00015
    min_side_px: float = 6.0
    max_detections: int = 32
    use_default_exclusions: bool = True
    exclusion_rois: tuple[tuple[float, float, float, float], ...] = ()
    occluder_margin: float = 0.008
    occluder_iou: float = 0.30
    require_water_when_mask: bool = True
    threads: int = 4

    def threshold_for(self, fish_class: FishClass) -> float:
        if fish_class == FishClass.GOLD_FISH:
            return float(self.gold_conf)
        return float(self.fish_conf)

    def as_dict(self) -> dict:
        return {
            "input_size": list(self.input_size),
            "fish_conf": self.fish_conf,
            "gold_conf": self.gold_conf,
            "nms_iou": self.nms_iou,
            "min_area_norm": self.min_area_norm,
            "min_side_px": self.min_side_px,
            "max_detections": self.max_detections,
            "use_default_exclusions": self.use_default_exclusions,
            "exclusion_rois": [list(r) for r in self.exclusion_rois],
            "occluder_margin": self.occluder_margin,
            "occluder_iou": self.occluder_iou,
            "require_water_when_mask": self.require_water_when_mask,
            "threads": self.threads,
        }


@dataclass(frozen=True)
class InferenceRun:
    raw: tuple[RawDetection, ...]
    stage_ms: dict[str, float] = field(default_factory=dict)
    detail: str = ""
    descriptor: DetectorDescriptor | None = None


class DetectorBackend(Protocol):
    def infer(self, frame: Any, identity: FrameIdentity,
              context: DetectionContext) -> InferenceRun:
        ...

    def descriptor(self) -> DetectorDescriptor:
        ...


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class OnnxFishDetector:
    """YOLOv8n ONNX fish detector with an explicit, auditable contract."""

    def __init__(self, model_path: Path | str,
                 config: DetectionConfig | None = None,
                 *, class_names: Iterable[str] = DEFAULT_CLASSES,
                 detector_id: str = "fish_det.onnx") -> None:
        self.model_path = Path(model_path)
        self.config = config or DetectionConfig()
        self.class_names = tuple(class_names)
        self.detector_id = detector_id
        self._session = None
        self._cv2 = None
        self._np = None
        self._input_name: str | None = None
        self._input_shape: tuple[int, ...] | None = None
        self._output_shape: tuple[int, ...] | None = None
        self._metadata: dict[str, str] = {}
        self._sha256: str | None = None
        self._bytes: int | None = None
        self._load_error: str | None = None

    # -- lifecycle --------------------------------------------------------
    def load(self) -> None:
        if self._session is not None:
            return
        if not self.model_path.exists():
            raise FileNotFoundError(self.model_path)
        import cv2  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415
        import onnxruntime as ort  # noqa: PLC0415

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = int(self.config.threads)
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(
            str(self.model_path), opts, providers=["CPUExecutionProvider"])
        self._session = session
        self._cv2 = cv2
        self._np = np
        self._input_name = session.get_inputs()[0].name
        self._input_shape = tuple(session.get_inputs()[0].shape)
        self._output_shape = tuple(session.get_outputs()[0].shape)
        self._metadata = dict(session.get_modelmeta().custom_metadata_map or {})
        self._bytes = self.model_path.stat().st_size
        self._sha256 = _sha256_file(self.model_path)

    @property
    def sha256(self) -> str | None:
        self.load()
        return self._sha256

    @property
    def metadata(self) -> dict[str, str]:
        self.load()
        return dict(self._metadata)

    def descriptor(self) -> DetectorDescriptor:
        self.load()
        return DetectorDescriptor(
            detector_id=self.detector_id,
            model_path=str(self.model_path),
            model_sha256=self._sha256,
            model_bytes=self._bytes,
            input_shape=self._input_shape,
            output_shape=self._output_shape,
            classes=self.class_names,
            thresholds={"fish": self.config.fish_conf,
                        "gold_fish": self.config.gold_conf},
            nms_iou=self.config.nms_iou,
            preprocessing="roi-letterbox-114-rgb-nchw-1/255",
            postprocessing_version="p11-postprocess-v1",
            model_metadata=self._metadata,
            source="onnxruntime-cpu",
        )

    # -- inference --------------------------------------------------------
    def _letterbox(self, bgr, input_w: int, input_h: int):
        cv2, np = self._cv2, self._np
        h, w = bgr.shape[:2]
        scale = min(input_w / max(1, w), input_h / max(1, h))
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        pad_x = (input_w - nw) // 2
        pad_y = (input_h - nh) // 2
        canvas = np.full((input_h, input_w, 3), 114, np.uint8)
        canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
        return canvas, scale, pad_x, pad_y

    def infer(self, frame: Any, identity: FrameIdentity,
              context: DetectionContext, *,
              conf_override: float | None = None,
              iou_override: float | None = None) -> InferenceRun:
        t0 = time.perf_counter()
        self.load()
        cv2, np = self._cv2, self._np
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
            return InferenceRun((), {"preprocess": 0.0, "inference": 0.0,
                                     "postprocess": 0.0}, "empty_frame")
        h, w = frame.shape[:2]
        roi = context.roi_norm
        if roi is None:
            x0, y0, x1, y1 = 0, 0, w, h
        else:
            x0 = max(0, min(w - 1, int(round(roi[0] * w))))
            y0 = max(0, min(h - 1, int(round(roi[1] * h))))
            x1 = max(x0 + 1, min(w, int(round(roi[2] * w))))
            y1 = max(y0 + 1, min(h, int(round(roi[3] * h))))
        crop = frame[y0:y1, x0:x1]
        input_w, input_h = self.config.input_size
        canvas, scale, pad_x, pad_y = self._letterbox(crop, input_w, input_h)
        blob = cv2.dnn.blobFromImage(
            canvas, 1.0 / 255.0, (input_w, input_h),
            swapRB=True, crop=False)
        t1 = time.perf_counter()
        out = self._session.run(None, {self._input_name: blob})[0]
        t2 = time.perf_counter()
        if out.ndim == 3:
            out = out[0]
        if out.shape[0] < out.shape[1]:
            out = out.T
        if out.ndim != 2 or out.shape[1] < 5:
            return InferenceRun((), {
                "preprocess": (t1 - t0) * 1000.0,
                "inference": (t2 - t1) * 1000.0,
                "postprocess": (time.perf_counter() - t2) * 1000.0,
            }, f"unexpected_output_shape:{out.shape}")

        boxes = out[:, :4]
        scores = out[:, 4:]
        class_ids = np.argmax(scores, axis=1)
        confs = scores[np.arange(scores.shape[0]), class_ids]
        # Class-specific thresholds are applied after argmax; this is the same
        # two-class contract used by MaaPetit but with an explicit gate here.
        fish_conf = (self.config.fish_conf if conf_override is None
                     else float(conf_override))
        gold_conf = (self.config.gold_conf if conf_override is None
                     else float(conf_override))
        thresholds = np.array([
            gold_conf if int(c) == 1 else fish_conf
            for c in class_ids
        ], dtype=np.float32)
        keep = confs >= thresholds
        if not np.any(keep):
            return InferenceRun((), {
                "preprocess": (t1 - t0) * 1000.0,
                "inference": (t2 - t1) * 1000.0,
                "postprocess": (time.perf_counter() - t2) * 1000.0,
            }, "no_candidates")
        boxes, class_ids, confs = boxes[keep], class_ids[keep], confs[keep]

        cx = (boxes[:, 0] - pad_x) / max(scale, 1e-9) + x0
        cy = (boxes[:, 1] - pad_y) / max(scale, 1e-9) + y0
        bw = boxes[:, 2] / max(scale, 1e-9)
        bh = boxes[:, 3] / max(scale, 1e-9)
        x1a = np.clip(cx - bw * 0.5, 0.0, float(w))
        y1a = np.clip(cy - bh * 0.5, 0.0, float(h))
        x2a = np.clip(cx + bw * 0.5, 0.0, float(w))
        y2a = np.clip(cy + bh * 0.5, 0.0, float(h))
        rects = np.stack([x1a, y1a, x2a - x1a, y2a - y1a], axis=1).tolist()
        nms_iou = (self.config.nms_iou if iou_override is None
                   else float(iou_override))
        idxs = cv2.dnn.NMSBoxes(
            rects, confs.tolist(),
            float(min(fish_conf, gold_conf)), nms_iou)
        raw: list[RawDetection] = []
        if len(idxs):
            for i in np.asarray(idxs).reshape(-1):
                cls_id = int(class_ids[i])
                name = (self.class_names[cls_id]
                        if 0 <= cls_id < len(self.class_names) else "unknown")
                raw.append(RawDetection(
                    bbox_px=(float(x1a[i]), float(y1a[i]),
                             float(x2a[i]), float(y2a[i])),
                    confidence=float(confs[i]),
                    class_id=cls_id, class_name=name,
                    source=self.detector_id, raw_index=int(i)))
        raw.sort(key=lambda d: d.confidence, reverse=True)
        raw = raw[:max(1, self.config.max_detections)]
        return InferenceRun(tuple(raw), {
            "preprocess": (t1 - t0) * 1000.0,
            "inference": (t2 - t1) * 1000.0,
            "postprocess": (time.perf_counter() - t2) * 1000.0,
        }, "ok", self.descriptor())


class FixtureDetector:
    """Deterministic detector for semantic tests / cached detections.

    This is **not** accuracy evidence.  It replays detections that were
    produced elsewhere (or hand-authored for a unit test) so tracker and
    selector semantics can be exercised without model weights.
    """

    def __init__(self, detections_by_frame: dict[str, list[dict]],
                 *, detector_id: str = "fixture",
                 source: str = "fixture",
                 classes: Iterable[str] = DEFAULT_CLASSES) -> None:
        self._by_frame = {str(k): list(v)
                          for k, v in detections_by_frame.items()}
        self.detector_id = detector_id
        self.source = source
        self.class_names = tuple(classes)

    def descriptor(self) -> DetectorDescriptor:
        return DetectorDescriptor(
            detector_id=self.detector_id,
            classes=self.class_names,
            thresholds={"fish": 0.0, "gold_fish": 0.0},
            nms_iou=0.45,
            preprocessing="none-fixture",
            postprocessing_version="p11-postprocess-v1",
            source=self.source,
        )

    def infer(self, frame: Any, identity: FrameIdentity,
              context: DetectionContext, *,
              conf_override: float | None = None,
              iou_override: float | None = None) -> InferenceRun:
        t0 = time.perf_counter()
        raw: list[RawDetection] = []
        h = max(1, int(identity.height))
        w = max(1, int(identity.width))
        for i, item in enumerate(self._by_frame.get(identity.frame_id, ())):
            bbox = item.get("bbox_norm")
            if bbox is None:
                bbox_px = item.get("bbox_px")
                if bbox_px is None:
                    continue
                bbox_norm = (bbox_px[0] / w, bbox_px[1] / h,
                             bbox_px[2] / w, bbox_px[3] / h)
            else:
                bbox_norm = tuple(float(v) for v in bbox)
            raw.append(RawDetection(
                bbox_px=(bbox_norm[0] * w, bbox_norm[1] * h,
                         bbox_norm[2] * w, bbox_norm[3] * h),
                confidence=float(item.get("confidence", 0.0)),
                class_id=int(item.get("class_id",
                                      1 if item.get("class") == "gold_fish" else 0)),
                class_name=str(item.get("class") or "fish"),
                source=self.source, raw_index=i))
        return InferenceRun(tuple(raw),
                            {"preprocess": (time.perf_counter() - t0) * 1000.0,
                             "inference": 0.0, "postprocess": 0.0},
                            "fixture", self.descriptor())


def _inside_any(point: tuple[float, float],
                rois: Iterable[tuple[float, float, float, float]]) -> bool:
    x, y = point
    return any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rois)


def postprocess_detections(
    run: InferenceRun,
    *,
    identity: FrameIdentity,
    context: DetectionContext,
    config: DetectionConfig,
    observed_mono: float,
    detector_id: str | None = None,
) -> tuple[tuple[Detection, ...], tuple[Detection, ...]]:
    """Convert raw boxes into canonical detections, retaining rejections.

    Gates are explicit and ordered so the diagnostics explain *why* a raw
    detection was discarded.  A rejected detection is never silently dropped:
    it is returned separately for the replay report.
    """
    w = max(1, int(identity.width))
    h = max(1, int(identity.height))
    exclusions = list(context.exclusion_rois)
    if config.use_default_exclusions:
        exclusions = list(DEFAULT_EXCLUSION_ROIS) + exclusions
    valid: list[Detection] = []
    rejected: list[Detection] = []
    source = detector_id or (run.descriptor.detector_id if run.descriptor else "detector")

    for i, raw in enumerate(run.raw):
        x1, y1, x2, y2 = raw.bbox_px
        x1 = max(0.0, min(float(w), x1)) / w
        x2 = max(0.0, min(float(w), x2)) / w
        y1 = max(0.0, min(float(h), y1)) / h
        y2 = max(0.0, min(float(h), y2)) / h
        bbox = (x1, y1, x2, y2)
        center = ((x1 + x2) * 0.5, (y1 + y2) * 0.5)
        fish_class = FishClass.parse(raw.class_name)
        reason: str | None = None
        if fish_class == FishClass.UNKNOWN:
            reason = "unknown_class"
        elif x2 <= x1 or y2 <= y1:
            reason = "degenerate_bbox"
        elif (x2 - x1) * w < config.min_side_px or (y2 - y1) * h < config.min_side_px:
            reason = "too_small"
        elif (x2 - x1) * (y2 - y1) < config.min_area_norm:
            reason = "area_below_minimum"
        elif not (0.0 <= center[0] <= 1.0 and 0.0 <= center[1] <= 1.0):
            reason = "center_outside_frame"
        elif _inside_any(center, exclusions):
            reason = "excluded_region"
        else:
            for occ in context.occluders:
                if (occ.contains(center, config.occluder_margin)
                        or bbox_iou(bbox, occ.bbox_norm) >= config.occluder_iou):
                    reason = f"occluded_by_{occ.label}"
                    break
        if reason is None and context.water_mask is not None and \
                config.require_water_when_mask:
            try:
                mask = context.water_mask
                mx = int(round(center[0] * (mask.shape[1] - 1)))
                my = int(round(center[1] * (mask.shape[0] - 1)))
                if not bool(mask[my, mx]):
                    reason = "outside_water"
            except (AttributeError, IndexError, TypeError):
                reason = "water_mask_invalid"
        detection = Detection(
            detection_id=f"det:{identity.frame_id}:{i}",
            frame=identity,
            observed_mono=float(observed_mono),
            bbox_norm=bbox,
            center_norm=center,
            aim_point_norm=center,
            confidence=float(raw.confidence),
            fish_class=fish_class,
            validity=(DetectionValidity.REJECTED if reason
                      else DetectionValidity.VALID),
            source=raw.source or source,
            aim_point_source="bbox_center",
            evidence=Evidence.OBSERVED,
            rejection_reason=reason,
            bbox_px=raw.bbox_px,
            roi_norm=context.roi_norm,
            extra={"class_id": raw.class_id, "raw_index": raw.raw_index,
                   "raw_class_name": raw.class_name},
        )
        (rejected if reason else valid).append(detection)
    valid.sort(key=lambda d: d.confidence, reverse=True)
    return tuple(valid), tuple(rejected)


class CachedDetections:
    """Replay canonical detections from a JSONL/JSON cache.

    Cache format (per frame), produced by ``scripts/p11_replay.py``::

        {"frame_id": "...", "detections": [
            {"bbox_norm": [...], "confidence": 0.8, "class": "fish"}]}

    The cache is a reproducibility aid, not a substitute for running the
    model when the weights are available.
    """

    def __init__(self, cache_path: Path | str,
                 *, source: str = "cache") -> None:
        import json  # noqa: PLC0415
        self.path = Path(cache_path)
        self.source = source
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        frames = raw.get("frames", raw)
        self._by_frame = {
            str(k): [d for d in (v.get("detections", []) if isinstance(v, dict)
                                 else v)]
            for k, v in frames.items()
        }
        self._descriptor = DetectorDescriptor(
            detector_id=raw.get("detector", {}).get("detector_id", "cache"),
            classes=tuple(raw.get("detector", {}).get("classes", DEFAULT_CLASSES)),
            thresholds=raw.get("detector", {}).get("thresholds", {}),
            nms_iou=float(raw.get("detector", {}).get("nms_iou", 0.45)),
            preprocessing="cached",
            postprocessing_version="p11-postprocess-v1",
            source=source,
        )

    def descriptor(self) -> DetectorDescriptor:
        return self._descriptor

    def infer(self, frame: Any, identity: FrameIdentity,
              context: DetectionContext, *,
              conf_override: float | None = None,
              iou_override: float | None = None) -> InferenceRun:
        t0 = time.perf_counter()
        raw: list[RawDetection] = []
        w = max(1, int(identity.width))
        h = max(1, int(identity.height))
        for i, item in enumerate(self._by_frame.get(identity.frame_id, ())):
            bbox = tuple(float(v) for v in item["bbox_norm"])
            raw.append(RawDetection(
                bbox_px=(bbox[0] * w, bbox[1] * h, bbox[2] * w, bbox[3] * h),
                confidence=float(item.get("confidence", 0.0)),
                class_id=int(item.get("class_id",
                                      1 if item.get("class") == "gold_fish" else 0)),
                class_name=str(item.get("class") or "fish"),
                source=item.get("source", self.source), raw_index=i))
        return InferenceRun(tuple(raw),
                            {"preprocess": (time.perf_counter() - t0) * 1000.0,
                             "inference": 0.0, "postprocess": 0.0},
                            "cache", self._descriptor)