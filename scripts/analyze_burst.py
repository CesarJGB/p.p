#!/usr/bin/env python3
"""Analyze a burst: temporal difference profile to locate events/state changes.

Prints the frames with the largest frame-to-frame change and writes a profile
plot as text plus a labelled contact sheet around the peaks.
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

import cv2
import numpy as np


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--pattern", default="*.jpg")
    ap.add_argument("--roi", type=int, nargs=4, default=None)
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    files = sorted(glob.glob(str(Path(args.dir) / args.pattern)))
    if len(files) < 2:
        print("need >=2 frames"); return 1
    prev = None
    scores = []
    for f in files:
        img = cv2.imread(f)
        if img is None:
            scores.append(0.0); continue
        if args.roi:
            x, y, w, h = args.roi
            img = img[y:y + h, x:x + w]
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if prev is None:
            scores.append(0.0)
        else:
            scores.append(float(np.abs(g.astype(np.int16) - prev.astype(np.int16)).mean()))
        prev = g
    arr = np.array(scores)
    order = np.argsort(arr)[::-1][:args.top]
    print("frames:", len(files), "mean diff:", round(float(arr.mean()), 2))
    print("top changes:")
    for i in sorted(order.tolist()):
        print(f"  {Path(files[i]).name:14s} diff={arr[i]:6.2f}")
    # ascii profile
    mx = arr.max() or 1.0
    step = max(1, len(arr) // 60)
    bars = "".join(" .:-=+*#@"[min(8, int(8 * arr[i] / mx))] for i in range(0, len(arr), step))
    print("profile:", bars)
    if args.out:
        rows = []
        for i in sorted(order.tolist()):
            img = cv2.imread(files[i])
            lab = f"{Path(files[i]).stem} d={arr[i]:.1f}"
            cv2.putText(img, lab, (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(img, lab, (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2, cv2.LINE_AA)
            rows.append(img)
        cols = 2
        h, w = rows[0].shape[:2]
        r = (len(rows) + cols - 1) // cols
        sheet = np.zeros((r * h, cols * w, 3), np.uint8)
        for i, im in enumerate(rows):
            rr, cc = divmod(i, cols)
            sheet[rr * h:(rr + 1) * h, cc * w:(cc + 1) * w] = im
        cv2.imwrite(args.out, sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
        print("sheet:", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())