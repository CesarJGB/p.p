"""Robust global camera-motion estimation from sparse optical flow (P12).

The estimator answers one narrow question: *how did the background appear to
move between these two frames?*  It does not claim a 3-D camera pose, an
angular velocity or a physical displacement.  When the evidence is weak it
returns ``MotionStatus.UNKNOWN`` with ``valid=False`` and no invented shift.

Pipeline:

1. grayscale + downscale to a small work width;
2. build a mask that removes configured HUD/exclusion regions, the fish
   bounding boxes and (optionally) the reticle area;
3. Shi-Tomasi features on the previous frame, pyramidal Lucas-Kanade to the
   current frame, and forward-backward consistency filtering;
4. robust estimation of a partial-affine (similarity) model with RANSAC,
   falling back to a robust median translation;
5. quality/abstention gates.

OpenCV is imported only in this module.  The controller and the contract stay
standard-library so they can be ported to Kotlin/C++ first.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import cv2
import numpy as np

from .types import CameraMotionEstimate, MotionStatus


@dataclass(frozen=True)
class CameraMotionConfig:
    work_width: int = 320
    max_features: int = 220
    feature_quality: float = 0.01
    feature_min_distance: int = 6
    min_features: int = 22
    min_inliers: int = 12
    min_inlier_ratio: float = 0.42
    max_rmse_norm: float = 0.0035
    fb_max_err_norm: float = 0.0045
    lk_window: int = 21
    lk_levels: int = 3
    ransac_reproj_norm: float = 0.0040
    max_translation_norm: float = 0.45
    #: A strong rotation/scale means the translation-only compensation model
    #: may not represent the scene; abstain instead of inventing a shift.
    max_rotation_rad: float = 0.06
    max_scale_deviation: float = 0.08
    model: str = "similarity"          # similarity | affine | translation
    #: Known HUD/button strips, normalised.  Conservative on purpose.
    exclusion_norm: tuple[tuple[float, float, float, float], ...] = (
        (0.00, 0.00, 1.00, 0.08),      # top status bar
        (0.00, 0.92, 1.00, 1.00),      # bottom controls
        (0.88, 0.00, 1.00, 0.95),      # right-hand icons
        (0.82, 0.72, 1.00, 0.94),      # action/tool buttons
        (0.00, 0.66, 0.26, 1.00),      # joystick zone
    )
    fish_exclusion_margin_norm: float = 0.02
    reticle_exclusion_norm: float = 0.06

    def as_dict(self) -> dict:
        return {
            "work_width": self.work_width,
            "max_features": self.max_features,
            "feature_quality": self.feature_quality,
            "feature_min_distance": self.feature_min_distance,
            "min_features": self.min_features,
            "min_inliers": self.min_inliers,
            "min_inlier_ratio": self.min_inlier_ratio,
            "max_rmse_norm": self.max_rmse_norm,
            "fb_max_err_norm": self.fb_max_err_norm,
            "lk_window": self.lk_window,
            "lk_levels": self.lk_levels,
            "ransac_reproj_norm": self.ransac_reproj_norm,
            "max_translation_norm": self.max_translation_norm,
            "max_rotation_rad": self.max_rotation_rad,
            "max_scale_deviation": self.max_scale_deviation,
            "model": self.model,
            "exclusion_norm": [list(r) for r in self.exclusion_norm],
            "fish_exclusion_margin_norm": self.fish_exclusion_margin_norm,
            "reticle_exclusion_norm": self.reticle_exclusion_norm,
            "status": "provisional",
        }


def _gray(frame: np.ndarray) -> np.ndarray:
    if frame is None:
        return None
    if frame.ndim == 2:
        return frame
    if frame.shape[2] == 4:
        return cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def _fill_exclusion(mask: np.ndarray, rects: Iterable[Sequence[float]],
                    width: int, height: int) -> None:
    for rect in rects:
        x1, y1, x2, y2 = (float(v) for v in rect)
        xa = max(0, min(width, int(round(x1 * width))))
        xb = max(0, min(width, int(round(x2 * width))))
        ya = max(0, min(height, int(round(y1 * height))))
        yb = max(0, min(height, int(round(y2 * height))))
        if xb > xa and yb > ya:
            mask[ya:yb, xa:xb] = 0


def _mask(width: int, height: int, *, config: CameraMotionConfig,
          fish_bboxes_norm: Iterable[Sequence[float]] = (),
          reticle_norm: tuple[float, float] | None = None,
          extra_masks_norm: Iterable[Sequence[float]] = (),
          ) -> tuple[np.ndarray, float]:
    mask = np.full((height, width), 255, np.uint8)
    _fill_exclusion(mask, config.exclusion_norm, width, height)
    _fill_exclusion(mask, extra_masks_norm, width, height)
    margin = config.fish_exclusion_margin_norm
    for bbox in fish_bboxes_norm:
        x1, y1, x2, y2 = (float(v) for v in bbox)
        _fill_exclusion(mask, ((x1 - margin, y1 - margin,
                                x2 + margin, y2 + margin),), width, height)
    if reticle_norm is not None:
        r = config.reticle_exclusion_norm
        _fill_exclusion(mask, ((reticle_norm[0] - r, reticle_norm[1] - r,
                                reticle_norm[0] + r, reticle_norm[1] + r),),
                        width, height)
    total = width * height
    kept = int(np.count_nonzero(mask))
    return mask, 1.0 - (kept / max(1, total))


def _median_translation(p0: np.ndarray, p1: np.ndarray,
                       threshold_px: float
                       ) -> tuple[float, float, np.ndarray, float]:
    """Robust translation from the median flow, with a MAD inlier gate."""
    delta = p1 - p0
    med = np.median(delta, axis=0)
    mad = np.median(np.abs(delta - med), axis=0)
    gate = np.maximum(threshold_px, 3.0 * 1.4826 * mad)
    keep = ((np.abs(delta[:, 0] - med[0]) <= gate[0])
            & (np.abs(delta[:, 1] - med[1]) <= gate[1]))
    if not np.any(keep):
        return 0.0, 0.0, keep, 0.0
    dx = float(np.median(delta[keep, 0]))
    dy = float(np.median(delta[keep, 1]))
    residual = delta[keep] - (dx, dy)
    rmse = float(np.sqrt(np.mean(np.sum(residual * residual, axis=1))))
    return dx, dy, keep, rmse


def estimate_camera_motion(prev_frame: np.ndarray, curr_frame: np.ndarray, *,
                           frame_from: str | None = None,
                           frame_to: str | None = None,
                           fish_bboxes_norm: Iterable[Sequence[float]] = (),
                           reticle_norm: tuple[float, float] | None = None,
                           extra_masks_norm: Iterable[Sequence[float]] = (),
                           config: CameraMotionConfig | None = None
                           ) -> CameraMotionEstimate:
    """Estimate the apparent background displacement ``prev -> curr``."""
    cfg = config or CameraMotionConfig()
    t0 = time.perf_counter()
    if prev_frame is None or curr_frame is None:
        return CameraMotionEstimate.unknown(
            reason="missing_frame", frame_from=frame_from, frame_to=frame_to,
            config=cfg.as_dict())
    prev = _gray(prev_frame)
    curr = _gray(curr_frame)
    if prev is None or curr is None or prev.size == 0 or curr.size == 0:
        return CameraMotionEstimate.unknown(
            reason="empty_frame", frame_from=frame_from, frame_to=frame_to,
            config=cfg.as_dict())
    if prev.shape != curr.shape:
        return CameraMotionEstimate.unknown(
            reason="shape_mismatch", frame_from=frame_from, frame_to=frame_to,
            config=cfg.as_dict())
    h, w = prev.shape[:2]
    work_w = max(64, min(int(cfg.work_width), w))
    work_h = max(48, int(round(work_w * h / max(1, w))))
    if (work_w, work_h) != (w, h):
        prev_small = cv2.resize(prev, (work_w, work_h),
                                interpolation=cv2.INTER_AREA)
        curr_small = cv2.resize(curr, (work_w, work_h),
                                interpolation=cv2.INTER_AREA)
    else:
        prev_small, curr_small = prev, curr

    mask, excluded = _mask(work_w, work_h, config=cfg,
                           fish_bboxes_norm=fish_bboxes_norm,
                           reticle_norm=reticle_norm,
                           extra_masks_norm=extra_masks_norm)
    if int(np.count_nonzero(mask)) < int(cfg.min_features) * 40:
        return CameraMotionEstimate.unknown(
            reason="mask_leaves_no_features", frame_from=frame_from,
            frame_to=frame_to, excluded_fraction=excluded,
            config=cfg.as_dict())

    corners = cv2.goodFeaturesToTrack(
        prev_small, maxCorners=int(cfg.max_features),
        qualityLevel=float(cfg.feature_quality),
        minDistance=int(cfg.feature_min_distance), mask=mask,
        blockSize=7)
    if corners is None or len(corners) < cfg.min_features:
        return CameraMotionEstimate.unknown(
            reason="insufficient_features", frame_from=frame_from,
            frame_to=frame_to,
            n_features=0 if corners is None else int(len(corners)),
            excluded_fraction=excluded, config=cfg.as_dict())

    lk = dict(winSize=(cfg.lk_window, cfg.lk_window), maxLevel=cfg.lk_levels,
              criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT,
                        30, 0.01))
    p0 = corners.reshape(-1, 2).astype(np.float32)
    p1, st1, _ = cv2.calcOpticalFlowPyrLK(prev_small, curr_small, p0, None, **lk)
    if p1 is None:
        return CameraMotionEstimate.unknown(
            reason="optical_flow_failed", frame_from=frame_from,
            frame_to=frame_to, n_features=int(len(p0)),
            excluded_fraction=excluded, config=cfg.as_dict())
    p0r, st2, _ = cv2.calcOpticalFlowPyrLK(curr_small, prev_small, p1, None, **lk)
    if p0r is None:
        return CameraMotionEstimate.unknown(
            reason="backward_flow_failed", frame_from=frame_from,
            frame_to=frame_to, n_features=int(len(p0)),
            excluded_fraction=excluded, config=cfg.as_dict())
    fb = np.linalg.norm(p0r.reshape(-1, 2) - p0, axis=1)
    fb_max_px = cfg.fb_max_err_norm * work_w
    good = ((st1.reshape(-1) == 1) & (st2.reshape(-1) == 1)
            & (fb <= fb_max_px))
    p0g = p0[good]
    p1g = p1.reshape(-1, 2)[good]
    n_features = int(len(p0))
    if len(p0g) < cfg.min_features:
        return CameraMotionEstimate.unknown(
            reason="insufficient_consistent_features", frame_from=frame_from,
            frame_to=frame_to, n_features=n_features,
            n_inliers=int(len(p0g)), excluded_fraction=excluded,
            config=cfg.as_dict())

    thresh_px = max(0.75, cfg.ransac_reproj_norm * work_w)
    dx = dy = 0.0
    rot = 0.0
    scale = 1.0
    n_in = 0
    ratio = 0.0
    rmse = 0.0
    model = "none"
    status = MotionStatus.UNKNOWN
    reason = "estimation_failed"
    inlier_mask = np.zeros(len(p0g), bool)

    if cfg.model in ("similarity", "affine"):
        if cfg.model == "affine":
            matrix, raw_mask = cv2.estimateAffine2D(
                p0g, p1g, method=cv2.RANSAC,
                ransacReprojThreshold=thresh_px, maxIters=2000,
                confidence=0.995, refineIters=10)
            model_name = "affine"
        else:
            matrix, raw_mask = cv2.estimateAffinePartial2D(
                p0g, p1g, method=cv2.RANSAC,
                ransacReprojThreshold=thresh_px, maxIters=2000,
                confidence=0.995, refineIters=10)
            model_name = "similarity"
        if matrix is not None and raw_mask is not None:
            inlier_mask = raw_mask.reshape(-1).astype(bool)
            n_in = int(np.count_nonzero(inlier_mask))
            ratio = n_in / max(1, len(p0g))
            if n_in >= 3:
                a, b = float(matrix[0, 0]), float(matrix[0, 1])
                scale = math.hypot(a, b)
                rot = math.atan2(-b, a)
                dx = float(matrix[0, 2])
                dy = float(matrix[1, 2])
                transformed = (p0g @ matrix[:, :2].T) + matrix[:, 2]
                residual = p1g - transformed
                rmse = float(np.sqrt(np.mean(np.sum(residual * residual,
                                                    axis=1))))
                model = model_name
                if (n_in >= cfg.min_inliers
                        and ratio >= cfg.min_inlier_ratio
                        and rmse <= cfg.max_rmse_norm * work_w):
                    status = MotionStatus.VALID
                    reason = "ok"
                elif (n_in >= max(8, cfg.min_inliers // 2)
                      and ratio >= cfg.min_inlier_ratio * 0.7
                      and rmse <= cfg.max_rmse_norm * work_w * 2.0):
                    status = MotionStatus.DEGRADED
                    reason = "weak_similarity_fit"

    if status is MotionStatus.UNKNOWN:
        tdx, tdy, tmask, trmse = _median_translation(
            p0g, p1g, thresh_px)
        tn = int(np.count_nonzero(tmask))
        tratio = tn / max(1, len(p0g))
        if (tn >= cfg.min_inliers and tratio >= cfg.min_inlier_ratio * 0.8
                and trmse <= cfg.max_rmse_norm * work_w * 1.8):
            dx, dy = tdx, tdy
            rot, scale = 0.0, 1.0
            n_in, ratio, rmse = tn, tratio, trmse
            inlier_mask = tmask
            model = "translation_fallback"
            status = MotionStatus.DEGRADED
            reason = "similarity_rejected_translation_fallback"
        elif model == "none":
            # No model passed: report the best diagnostics but no shift.
            n_in, ratio, rmse = tn, tratio, trmse
            inlier_mask = tmask
            model = "translation_unverified"
            reason = "no_robust_model"

    valid = status in (MotionStatus.VALID, MotionStatus.DEGRADED)
    if valid and (abs(rot) > cfg.max_rotation_rad
                  or abs(scale - 1.0) > cfg.max_scale_deviation):
        return CameraMotionEstimate(
            status=MotionStatus.UNKNOWN, valid=False,
            reason="non_translational_global_motion",
            model=model, n_features=n_features, n_inliers=n_in,
            inlier_ratio=ratio, rmse_norm=rmse / work_w,
            rotation_rad=rot, scale=scale,
            processing_ms=(time.perf_counter() - t0) * 1000.0,
            excluded_fraction=excluded, config=cfg.as_dict(),
            frame_from=frame_from, frame_to=frame_to)

    dx_norm = dx / work_w
    dy_norm = dy / work_h
    if (abs(dx_norm) > cfg.max_translation_norm
            or abs(dy_norm) > cfg.max_translation_norm):
        return CameraMotionEstimate.unknown(
            reason="implausible_translation", frame_from=frame_from,
            frame_to=frame_to, n_features=n_features, n_inliers=n_in,
            inlier_ratio=ratio, rmse_norm=rmse / work_w,
            processing_ms=(time.perf_counter() - t0) * 1000.0,
            excluded_fraction=excluded, config=cfg.as_dict())

    if n_in > 0:
        delta = p1g[inlier_mask] - p0g[inlier_mask]
        median = np.median(delta, axis=0)
        mad = np.median(np.abs(delta - median), axis=0) * 1.4826
        dx_std = float(mad[0]) / work_w
        dy_std = float(mad[1]) / work_h
    else:
        dx_std = dy_std = 0.0

    rmse_norm = rmse / work_w
    quality = max(0.0, min(1.0,
                           0.45 * ratio
                           + 0.35 * min(1.0, n_in / 60.0)
                           + 0.20 * max(0.0, 1.0 - rmse_norm
                                        / max(1e-9, cfg.max_rmse_norm * 2))))
    if status is MotionStatus.DEGRADED:
        quality = min(quality, 0.6)
    return CameraMotionEstimate(
        status=status, dx_norm=dx_norm if valid else 0.0,
        dy_norm=dy_norm if valid else 0.0,
        rotation_rad=rot if valid else 0.0,
        scale=scale if valid else 1.0,
        model=model, n_features=n_features, n_inliers=n_in,
        inlier_ratio=ratio, rmse_norm=rmse_norm,
        dx_std_norm=dx_std, dy_std_norm=dy_std, quality=quality,
        valid=valid, reason=reason, frame_from=frame_from, frame_to=frame_to,
        processing_ms=(time.perf_counter() - t0) * 1000.0,
        coverage=n_in / max(1, cfg.max_features),
        excluded_fraction=excluded, config=cfg.as_dict())


def shift_frame(frame: np.ndarray, dx_norm: float, dy_norm: float, *,
                border: int = cv2.BORDER_REPLICATE) -> np.ndarray:
    """Return ``frame`` translated by ``(dx,dy)`` normalised units.

    Used only by the offline replay to *simulate* the camera response to a
    drag.  It is a controlled image transformation, not evidence about the
    game.
    """
    if frame is None:
        return None
    h, w = frame.shape[:2]
    matrix = np.array([[1.0, 0.0, dx_norm * w],
                       [0.0, 1.0, dy_norm * h]], np.float32)
    return cv2.warpAffine(frame, matrix, (w, h), flags=cv2.INTER_LINEAR,
                          borderMode=border)


def motion_summary(estimates: Iterable[CameraMotionEstimate]) -> dict:
    items = list(estimates)
    valid = [e for e in items if e.valid]
    return {
        "frames": len(items),
        "valid": len(valid),
        "unknown": len(items) - len(valid),
        "valid_ratio": round(len(valid) / max(1, len(items)), 4),
        "median_abs_dx_norm": round(
            float(np.median([abs(e.dx_norm) for e in valid])), 6)
        if valid else None,
        "median_abs_dy_norm": round(
            float(np.median([abs(e.dy_norm) for e in valid])), 6)
        if valid else None,
        "mean_quality": round(sum(e.quality for e in valid)
                             / max(1, len(valid)), 4),
        "mean_processing_ms": round(
            sum(e.processing_ms for e in items) / max(1, len(items)), 4),
    }