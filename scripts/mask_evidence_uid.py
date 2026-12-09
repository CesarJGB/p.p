#!/usr/bin/env python3
"""Mask the game UID in published evidence images.

The project promises that captures have the game UID masked.  Real tablet
frames can show it in the bottom-right corner; this utility paints a black
rectangle over that corner for every JPEG/PNG under the given roots.

    PYTHONPATH=src .venv/bin/python scripts/mask_evidence_uid.py \
        artifacts/e03/physical artifacts/e02/physical_ab

It re-encodes JPEGs, so run it before generating contact sheets and reports.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]


def mask(path: Path) -> bool:
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        return False
    h, w = img.shape[:2]
    x0, y0 = int(0.895 * w), int(0.945 * h)
    cv2.rectangle(img, (x0, y0), (w - 1, h - 1), (0, 0, 0), -1)
    return bool(cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 95]
                            if path.suffix.lower() in (".jpg", ".jpeg")
                            else []))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("roots", nargs="+")
    args = ap.parse_args()
    count = 0
    for root in args.roots:
        base = Path(root)
        if not base.is_absolute():
            base = ROOT / base
        for path in sorted(base.rglob("*")):
            if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                continue
            if mask(path):
                count += 1
                print(f"masked {path.relative_to(ROOT)}")
    print(f"{count} images masked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())