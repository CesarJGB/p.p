#!/usr/bin/env python3
"""Measure P12 motion-estimation error over controlled translations.

A real P11 frame is translated by known normalised amounts.  This calibrates
the estimator's numerical error and abstention behaviour; it says nothing about
the game's camera sensitivity.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.orientation import (CameraMotionConfig,  # noqa: E402
                               estimate_camera_motion, shift_frame)

OUT = ROOT / "artifacts" / "p12"
BASE = ROOT / "artifacts" / "p11" / "replay_manual2" / "frames" / "source_00000.jpg"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    img = cv2.imread(str(BASE))
    if img is None:
        rs = np.random.RandomState(5)
        img = (rs.rand(480, 640, 3) * 255).astype(np.uint8)
    img = cv2.resize(img, (512, 320), interpolation=cv2.INTER_AREA)
    h, w = img.shape[:2]
    cv2.rectangle(img, (int(0.86 * w), int(0.93 * h)), (w - 1, h - 1),
                  (0, 0, 0), -1)
    cfg = CameraMotionConfig(exclusion_norm=(),
                             fish_exclusion_margin_norm=0.0,
                             reticle_exclusion_norm=0.0,
                             min_features=15, min_inliers=10)
    cases = []
    errors = []
    for dx in (-0.12, -0.06, -0.03, 0.0, 0.03, 0.06, 0.12):
        for dy in (-0.08, 0.0, 0.08):
            shifted = shift_frame(img, dx, dy)
            est = estimate_camera_motion(
                img, shifted, frame_from="base",
                frame_to=f"shift({dx},{dy})", config=cfg)
            err = (math.hypot(est.dx_norm - dx, est.dy_norm - dy)
                   if est.valid else None)
            if err is not None:
                errors.append(err)
            cases.append({
                "dx_true": dx, "dy_true": dy,
                "dx_est": round(est.dx_norm, 6),
                "dy_est": round(est.dy_norm, 6),
                "status": est.status.value,
                "valid": est.valid,
                "error_norm": None if err is None else round(err, 6),
                "inliers": est.n_inliers,
                "features": est.n_features,
                "quality": round(est.quality, 4),
                "processing_ms": round(est.processing_ms, 3),
                "reason": est.reason,
            })
    # Featureless frame must abstain.
    flat = np.full_like(img, 127)
    flat_est = estimate_camera_motion(flat, flat, config=cfg)
    report = {
        "schema": "petit.p12.motion_sweep.v1",
        "offline_only": True,
        "controlled_transformations_only": True,
        "source_frame": str(BASE.relative_to(ROOT)),
        "work_size": [w, h],
        "cases": cases,
        "featureless": {
            "status": flat_est.status.value,
            "valid": flat_est.valid,
            "reason": flat_est.reason,
        },
        "summary": {
            "cases": len(cases),
            "valid": sum(1 for c in cases if c["valid"]),
            "unknown": sum(1 for c in cases if not c["valid"]),
            "max_error_norm": round(max(errors), 6) if errors else None,
            "mean_error_norm": round(sum(errors) / len(errors), 6)
            if errors else None,
            "mean_processing_ms": round(
                sum(c["processing_ms"] for c in cases) / len(cases), 3),
            "p95_processing_ms": round(
                sorted(c["processing_ms"] for c in cases)[
                    int(0.95 * (len(cases) - 1))], 3),
        },
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (OUT / "motion_sweep.json").write_text(json.dumps(report, indent=2),
                                           encoding="utf-8")
    lines = [
        "# P12 controlled motion sweep",
        "",
        "Controlled translations of a real P11 frame; not game evidence.",
        "",
        f"- Cases: {report['summary']['cases']}, valid "
        f"{report['summary']['valid']}, unknown "
        f"{report['summary']['unknown']}",
        f"- Max error: {report['summary']['max_error_norm']} "
        f"(normalised), mean {report['summary']['mean_error_norm']}",
        f"- Cost: mean {report['summary']['mean_processing_ms']} ms, p95 "
        f"{report['summary']['p95_processing_ms']} ms",
        "",
        "| dx true | dy true | dx est | dy est | error | inliers | status |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for c in cases:
        lines.append(
            f"| {c['dx_true']:+.3f} | {c['dy_true']:+.3f} | "
            f"{c['dx_est']:+.4f} | {c['dy_est']:+.4f} | "
            f"{c['error_norm'] if c['error_norm'] is not None else '—'} | "
            f"{c['inliers']} | {c['status']} |")
    (OUT / "motion_sweep.md").write_text("\n".join(lines) + "\n",
                                         encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
