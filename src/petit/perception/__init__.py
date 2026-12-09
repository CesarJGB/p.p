"""P11 fish perception: canonical detector, tracker, selector and contract."""
from .detector import (CachedDetections, DetectionConfig, DetectorBackend,
                       FixtureDetector, OnnxFishDetector,
                       postprocess_detections)
from .pipeline import FishPerception, PerceptionConfig
from .selector import FishSelector, SelectionOutcome, SelectorConfig
from .tracker import FishTracker, TrackerConfig, TrackUpdate
from .types import (AimTarget, CameraMotionHint, Detection, DetectionBatch,
                    DetectionContext, DetectionValidity, DetectorDescriptor,
                    Evidence, FishClass, FrameIdentity, FrameStatus, Occluder,
                    PerceptionResult, Prediction, RawDetection,
                    ScoredCandidate, SelectionStatus, TrackSnapshot,
                    TrackState, bbox_iou)

__all__ = [
    "AimTarget", "CachedDetections", "CameraMotionHint", "Detection",
    "DetectionBatch",
    "DetectionConfig", "DetectionContext", "DetectionValidity",
    "DetectorBackend", "DetectorDescriptor", "Evidence", "FishClass",
    "FishPerception", "FishSelector", "FishTracker", "FixtureDetector",
    "FrameIdentity", "FrameStatus", "Occluder", "OnnxFishDetector",
    "PerceptionConfig", "PerceptionResult", "Prediction", "RawDetection",
    "ScoredCandidate", "SelectionOutcome", "SelectionStatus", "SelectorConfig",
    "TrackSnapshot", "TrackState", "TrackUpdate", "TrackerConfig",
    "bbox_iou", "postprocess_detections",
]