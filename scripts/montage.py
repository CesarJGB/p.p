#!/usr/bin/env python3
"""Build a labelled contact sheet from a burst directory (or explicit files)."""
from __future__ import annotations

import argparse
import glob
import sys
from pathlib import Path

import cv2
import numpy as np


def label(img: np.ndarray, text: str) -> np.ndarray:
    out = img.copy()
    cv2.rectangle(out, (0, 0), (110, 26), (0, 0, 0), -1)
    cv2.putText(out, text, (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", nargs="?", default=None)
    ap.add_argument("--files", nargs="*", default=None)
    ap.add_argument("--pattern", default="*.jpg")
    ap.add_argument("--cols", type=int, default=5)
    ap.add_argument("--thumb-w", type=int, default=400)
    ap.add_argument("--out", default=None)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--limit", type=int, default=60)
    args = ap.parse_args()

    if args.files:
        files = args.files
    else:
        files = sorted(glob.glob(str(Path(args.dir) / args.pattern)))
    files = files[args.start::args.step][:args.limit]
    if not files:
        print("no files"); return 1

    thumbs = []
    for f in files:
        img = cv2.imread(f)
        if img is None:
            continue
        h, w = img.shape[:2]
        tw = args.thumb_w
        th = int(round(h * tw / w))
        small = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        thumbs.append(label(small, Path(f).stem))

    cols = args.cols
    rows = (len(thumbs) + cols - 1) // cols
    h, w = thumbs[0].shape[:2]
    sheet = np.zeros((rows * h, cols * w, 3), dtype=np.uint8)
    for i, t in enumerate(thumbs):
        r, c = divmod(i, cols)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = t
    out = args.out or str(Path(files[0]).parent / "montage.jpg")
    cv2.imwrite(out, sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])
    print(f"{out} ({len(thumbs)} frames, {cols}x{rows})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())