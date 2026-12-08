"""Android detectors ported from MaaPetit's fishing vision.

Reference frames are the scrcpy stream (default 1024x640, 16:10).  All ROIs are
expressed as fractions of the frame so the same code works at any capture size;
the calibrated pixel values come from real tablet screenshots in
artifacts/frames/ (see docs/04-port-maapetit.md).

Ported algorithms and thresholds:
  detect_bite        <- fishing_vision.py:790-900  (gold prefilter + 8-scale
                        TM_CCOEFF_NORMED, CC>=0.78, SQ>=0.70)
  detect_red_line    <- fishing_vision.py:1031-1223 (5 HSV masks + HoughLinesP
                        + ridge/thickness/continuity verification)
  score_catch_toast  <- fishing_vision.py:225-263  (white text + dark pill +
                        Canny edge badge), adapted to the mobile toast ROIs
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

REPO = Path(__file__).resolve().parents[2]
TEMPLATES = REPO / "config" / "templates"
MAAPETIT_IMG = REPO / "research" / "MaaPetit" / "resource" / "image" / "fishing"


# ---------------------------------------------------------------- fractions
# Calibrated on the Android HUD (1024x640 and 1600x1000 captures agree).
WATER_ROI = (0.06, 0.10, 0.88, 0.55)      # x, y, w, h  (fraction of frame)
CHARACTER_ROI = (0.22, 0.55, 0.40, 0.40)  # area to ignore (avatar + shadow)
ACTION_BTN = (0.874, 0.766)               # normalised centre of cast button
TOOL_BTN = (0.898, 0.554)

# HUD state: the bottom-right round *tool* badge is cream-coloured while the
# player is idle and disappears completely while aiming / with the line cast.
# Measured on real frames: cream fraction 0.46-0.54 idle vs 0.00 cast.  This is
# a much stronger signal than the action button (idle/cast NCC = 0.955, i.e.
# indistinguishable).  MaaPetit uses the `Tab` badge for the same purpose.
TOOL_PANEL_RADIUS_FRAC = 0.069             # radius = frac * min(w, h)  (~44 px @1024x640)
TOOL_PANEL_CREAM_MIN = 0.20
TOOL_PANEL_S_MAX = 60
TOOL_PANEL_V_MIN = 190

# Purple hair is a very stable landmark for the avatar on this game; it lets us
# exclude the character's orange clothes from bobber candidates.
HAIR_HSV_LO = np.array([120, 50, 60])
HAIR_HSV_HI = np.array([155, 255, 255])


def px_roi(frame: np.ndarray, roi: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    h, w = frame.shape[:2]
    x, y, rw, rh = roi
    return (int(x * w), int(y * h), int(rw * w), int(rh * h))


def crop_roi(frame: np.ndarray, roi: tuple[float, float, float, float]) -> np.ndarray:
    x, y, w, h = px_roi(frame, roi)
    return frame[y:y + h, x:x + w]


@dataclass
class BiteHit:
    cx: int
    cy: int
    cc: float
    sq: float
    scale: float


class AndroidFishingVision:
    """Templates + detectors for the mobile HUD."""

    def __init__(self, *, bite_scales: tuple[float, ...] | None = None,
                 log=print) -> None:
        self.log = log
        # bite icon: same in-game asset as on PC, but the mobile HUD renders it
        # at a different size -> wider multi-scale pyramid.
        bite = cv2.imread(str(MAAPETIT_IMG / "bite_icon.png"), cv2.IMREAD_UNCHANGED)
        self.bite_templates: list[tuple[float, np.ndarray]] = []
        self._max_bite_dim = 0
        if bite is not None:
            if bite.ndim == 3 and bite.shape[2] == 4:
                bite = bite[:, :, :3]
            bite = np.ascontiguousarray(bite)
            bh, bw = bite.shape[:2]
            scales = bite_scales or (0.6, 0.75, 0.9, 1.0, 1.15, 1.3, 1.5, 1.8, 2.1, 2.5)
            for s in scales:
                sw, sh = max(6, int(round(bw * s))), max(6, int(round(bh * s)))
                interp = cv2.INTER_AREA if s < 1.0 else cv2.INTER_CUBIC
                tpl = bite if abs(s - 1.0) < 1e-6 else cv2.resize(bite, (sw, sh), interpolation=interp)
                self.bite_templates.append((s, np.ascontiguousarray(tpl)))
                self._max_bite_dim = max(self._max_bite_dim, sw, sh)
        self.reticle_tpl = cv2.imread(str(TEMPLATES / "reticle_ring.png"), cv2.IMREAD_GRAYSCALE)

    # ------------------------------------------------------------- HUD state
    @staticmethod
    def tool_panel_score(frame: np.ndarray) -> float:
        """Fraction of cream pixels in the bottom-right tool badge.

        Idle: ~0.46-0.54.  While aiming or with the line in the water: 0.00.
        This replaces the old action-button NCC comparison, which measured 0.955
        between idle and cast frames and therefore ended reeling after 0.8 s.
        """
        if frame is None or frame.ndim != 3 or frame.size == 0:
            return 0.0
        h, w = frame.shape[:2]
        r = max(12, int(round(TOOL_PANEL_RADIUS_FRAC * min(w, h))))
        cx, cy = int(TOOL_BTN[0] * w), int(TOOL_BTN[1] * h)
        x0, y0 = max(0, cx - r), max(0, cy - r)
        x1, y1 = min(w, cx + r), min(h, cy + r)
        crop = frame[y0:y1, x0:x1]
        if crop.size == 0:
            return 0.0
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        cream = (hsv[:, :, 1] < TOOL_PANEL_S_MAX) & (hsv[:, :, 2] > TOOL_PANEL_V_MIN)
        return float(cream.mean())

    def is_idle_hud(self, frame: np.ndarray) -> bool:
        return self.tool_panel_score(frame) >= TOOL_PANEL_CREAM_MIN

    # -------------------------------------------------------- avatar landmark
    @staticmethod
    def character_box(frame: np.ndarray) -> tuple[int, int, int, int] | None:
        """Generous box around the avatar, from its purple hair.

        Excluding this box removes the character's orange/brown clothing, which
        otherwise matches the bobber's red colour almost exactly (HSV
        H=12-15, S=130-155 vs the bobber H=10, S=136).
        """
        if frame is None or frame.ndim != 3 or frame.size == 0:
            return None
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, HAIR_HSV_LO, HAIR_HSV_HI)
        if cv2.countNonZero(mask) < 300:
            return None
        mask = cv2.dilate(mask, np.ones((5, 5), np.uint8))
        n, _lab, stats, cents = cv2.connectedComponentsWithStats(mask)
        best = None
        for i in range(1, n):
            area = int(stats[i, 4])
            if area < 300:
                continue
            if best is None or area > best[0]:
                best = (area, float(cents[i][0]), float(cents[i][1]))
        if best is None:
            return None
        h, w = frame.shape[:2]
        _a, hx, hy = best
        dx, up, down = 0.095 * w, 0.075 * h, 0.27 * h
        return (int(max(0, hx - dx)), int(max(0, hy - up)),
                int(min(w - 1, hx + dx)), int(min(h - 1, hy + down)))

    @staticmethod
    def _water_fraction(frame: np.ndarray, x: int, y: int,
                        r0: int = 11, r1: int = 26) -> float:
        h, w = frame.shape[:2]
        x0, y0 = max(0, x - r1), max(0, y - r1)
        x1, y1 = min(w, x + r1), min(h, y + r1)
        crop = frame[y0:y1, x0:x1]
        if crop.size == 0:
            return 0.0
        yy, xx = np.mgrid[y0:y1, x0:x1]
        sel = (np.hypot(xx - x, yy - y) >= r0) & (np.hypot(xx - x, yy - y) <= r1)
        if not sel.any():
            return 0.0
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        b = crop[:, :, 0].astype(np.int16)
        g = crop[:, :, 1].astype(np.int16)
        r = crop[:, :, 2].astype(np.int16)
        water = ((b > r + 10) & (g >= r - 5)
                 & (hsv[:, :, 1] > 40) & (hsv[:, :, 2] > 60))
        return float(water[sel].mean())

    # ------------------------------------------------------------- bobber
    def detect_bobber(self, frame: np.ndarray, *,
                      character_box: tuple[int, int, int, int] | None = None,
                      water_min: float = 0.55) -> tuple[float, float, float] | None:
        """Round orange/white float on the water (the cast landing marker).

        The float is the only small, round, saturated orange blob surrounded by
        blue-green water.  The avatar's clothes share the same hue, so they are
        rejected by (a) a box around the purple hair and (b) a water-ring test;
        flowers on the shore fail the water test.
        """
        if frame is None or frame.ndim != 3 or frame.size == 0:
            return None
        h, w = frame.shape[:2]
        box = character_box if character_box is not None else self.character_box(frame)
        b = frame[:, :, 0].astype(np.int16)
        g = frame[:, :, 1].astype(np.int16)
        r = frame[:, :, 2].astype(np.int16)
        red = ((r - b) > 45) & ((r - g) > 25) & (r > 150)
        mask = cv2.dilate(red.astype(np.uint8) * 255, np.ones((3, 3), np.uint8))
        n, _lab, stats, cents = cv2.connectedComponentsWithStats(mask)
        best: tuple[float, float, float, float] | None = None
        for i in range(1, n):
            area = int(stats[i, 4])
            bw, bh = int(stats[i, 2]), int(stats[i, 3])
            if not (60 <= area <= 260 and 8 <= bw <= 24 and 8 <= bh <= 24):
                continue
            fill = area / float(max(1, bw * bh))
            aspect = bw / float(max(1, bh))
            if fill < 0.58 or not (0.55 <= aspect <= 1.9):
                continue
            x, y = float(cents[i][0]), float(cents[i][1])
            if x > 0.82 * w or y < 0.10 * h:
                continue
            if box is not None and box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                continue
            wf = self._water_fraction(frame, int(round(x)), int(round(y)))
            if wf < water_min:
                continue
            score = wf + fill + min(area, 180) / 180.0
            if best is None or score > best[0]:
                best = (score, x, y, float(area))
        if best is None:
            return None
        return best[1], best[2], best[3]

    # --------------------------------------------------------------- bite
    def detect_bite(self, frame: np.ndarray, *, cc_thr: float = 0.78,
                    sq_thr: float = 0.70, exclude_bobber: tuple[float, float] | None = None,
                    radius: int = 0) -> BiteHit | None:
        """Golden hook bite icon, ported from MaaPetit's detect_bite.

        Gold prefilter at half resolution narrows the search to a few boxes,
        then exact multi-scale TM_CCOEFF_NORMED + SQDIFF verification runs only
        inside those boxes (same order of operations as the original).

        NOTE: `exclude_bobber` is kept for API compatibility but defaults to a
        zero-radius mask.  The original Android port masked a 240x240 square
        around the float, which erased precisely the area where the bite icon
        pops up; MaaPetit never excludes the bobber from the bite search.
        """
        if not self.bite_templates:
            return None
        x, y, w, h = px_roi(frame, WATER_ROI)
        crop = frame[y:y + h, x:x + w]
        ch, cw = crop.shape[:2]
        if ch < 16 or cw < 16:
            return None
        if exclude_bobber is not None:
            bx = int(exclude_bobber[0] - x)
            by = int(exclude_bobber[1] - y)
            pad = radius
            x0, y0 = max(0, bx - pad), max(0, by - pad)
            x1, y1 = min(cw, bx + pad), min(ch, by + pad)
            crop_s = crop.copy()
            crop_s[y0:y1, x0:x1] = 0
            crop = crop_s

        crop_half = cv2.resize(crop, (max(8, cw // 2), max(8, ch // 2)),
                               interpolation=cv2.INTER_AREA)
        hh_c, hw_c = crop_half.shape[:2]
        sx, sy = cw / float(hw_c), ch / float(hh_c)
        hb = crop_half[:, :, 0].astype(np.int16)
        hg = crop_half[:, :, 1].astype(np.int16)
        hr = crop_half[:, :, 2].astype(np.int16)
        gold = ((hr >= 200) & (hg >= 150) & ((hr - hb) >= 65) & ((hg - hb) >= 35))
        gold_u8 = gold.astype(np.uint8) * 255
        if int(cv2.countNonZero(gold_u8)) < 8:
            return None
        gold_dil = cv2.dilate(gold_u8, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
        num, _, stats, _ = cv2.connectedComponentsWithStats(gold_dil)
        pad = self._max_bite_dim + 12
        boxes = []
        for lbl in range(1, num):
            gx, gy, gw, gh, _ = stats[lbl]
            raw = int(cv2.countNonZero(gold_u8[gy:gy + gh, gx:gx + gw]))
            if raw < 8:
                continue
            boxes.append((max(0, int(gx * sx) - pad), max(0, int(gy * sy) - pad),
                          min(cw, int((gx + gw) * sx) + pad), min(ch, int((gy + gh) * sy) + pad)))
        if not boxes:
            return None
        merged: list[list[int]] = []
        for x0, y0, x1, y1 in sorted(boxes):
            for mb in merged:
                if x0 <= mb[2] and x1 >= mb[0] and y0 <= mb[3] and y1 >= mb[1]:
                    mb[0], mb[1] = min(mb[0], x0), min(mb[1], y0)
                    mb[2], mb[3] = max(mb[2], x1), max(mb[3], y1)
                    break
            else:
                merged.append([x0, y0, x1, y1])
        if len(merged) > 12:
            merged = merged[:12]

        best: BiteHit | None = None
        for x0, y0, x1, y1 in merged:
            sub = crop[y0:y1, x0:x1]
            sh, sw = sub.shape[:2]
            if sh < 8 or sw < 8:
                continue
            for scale, tpl in self.bite_templates:
                th, tw = tpl.shape[:2]
                if sh < th or sw < tw:
                    continue
                cc = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
                _, cc_v, _, cc_l = cv2.minMaxLoc(cc)
                if cc_v < cc_thr:
                    continue
                patch = sub[cc_l[1]:cc_l[1] + th, cc_l[0]:cc_l[0] + tw]
                sq_v = 1.0 - float(cv2.matchTemplate(patch, tpl, cv2.TM_SQDIFF_NORMED)[0, 0])
                if sq_v < sq_thr:
                    continue
                if best is None or cc_v > best.cc:
                    best = BiteHit(int(x + x0 + cc_l[0] + tw / 2),
                                   int(y + y0 + cc_l[1] + th / 2),
                                   float(cc_v), float(sq_v), scale)
        return best

    # ----------------------------------------------------------- red line
    def detect_red_line(self, frame: np.ndarray, *, roi: tuple[float, float, float, float] | None = None
                        ) -> tuple[int, int, int, int] | None:
        """Tension line (line turns red just before it snaps).

        Faithful port of MaaPetit's detect_red_line (5 HSV masks, HoughLinesP,
        thickness/ridge/flank rejection, 9-bin continuity check).
        """
        x, y, w, h = px_roi(frame, roi or WATER_ROI)
        crop = frame[y:y + h, x:x + w]
        if crop.size == 0:
            return None
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        masks = [
            cv2.inRange(hsv, np.array([166, 110, 140]), np.array([179, 255, 255])),
            cv2.inRange(hsv, np.array([0, 130, 150]), np.array([2, 255, 255])),
            cv2.inRange(hsv, np.array([3, 185, 180]), np.array([8, 255, 255])),
            cv2.inRange(hsv, np.array([170, 75, 165]), np.array([179, 255, 255])),
            cv2.inRange(hsv, np.array([0, 95, 180]), np.array([2, 255, 255])),
        ]
        red_mask = masks[0]
        for m in masks[1:]:
            red_mask = cv2.bitwise_or(red_mask, m)
        if int(cv2.countNonZero(red_mask)) < 60:
            return None
        dilated = cv2.dilate(red_mask, np.ones((3, 3), np.uint8), iterations=1)
        lines = cv2.HoughLinesP(dilated, 1, np.pi / 180, threshold=22,
                                minLineLength=55, maxLineGap=16)
        if lines is None:
            return None
        cands = []
        for ln in lines.reshape(-1, 4):
            x1, y1, x2, y2 = [int(v) for v in ln]
            cands.append((float(np.hypot(x2 - x1, y2 - y1)), x1, y1, x2, y2))
        cands.sort(reverse=True)
        b = crop[:, :, 0].astype(np.int16)
        g = crop[:, :, 1].astype(np.int16)
        r = crop[:, :, 2].astype(np.int16)
        redness = r - np.maximum(g, b)
        for best_len, x1, y1, x2, y2 in cands[:4]:
            if best_len < 75.0:
                break
            ux, uy = (x2 - x1) / best_len, (y2 - y1) / best_len
            px, py = -uy, ux
            hit = 0
            thick = []
            flanks = 0
            ridges = []
            for t in np.linspace(0.0, 1.0, 40):
                bxp, byp = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                center_red = None
                found = False
                for d in (0, -1, 1, -2, 2):
                    ix, iy = int(round(bxp + px * d)), int(round(byp + py * d))
                    if 0 <= ix < crop.shape[1] and 0 <= iy < crop.shape[0]:
                        if red_mask[iy, ix]:
                            found = True
                            val = int(redness[iy, ix])
                            center_red = val if center_red is None else max(center_red, val)
                if not found or center_red is None:
                    continue
                hit += 1
                tk = 1
                for sgn in (1, -1):
                    for step in range(1, 11):
                        ix = int(round(bxp + px * sgn * step))
                        iy = int(round(byp + py * sgn * step))
                        if 0 <= ix < crop.shape[1] and 0 <= iy < crop.shape[0] and red_mask[iy, ix]:
                            tk += 1
                        else:
                            break
                thick.append(tk)
                pos, neg = [], []
                for sgn, store in ((1, pos), (-1, neg)):
                    for d in (7, 9, 12):
                        ix = int(round(bxp + px * sgn * d))
                        iy = int(round(byp + py * sgn * d))
                        if 0 <= ix < crop.shape[1] and 0 <= iy < crop.shape[0]:
                            if red_mask[iy, ix]:
                                flanks += 1
                            store.append(int(redness[iy, ix]))
                if pos and neg:
                    ridges.append(min(center_red - float(np.median(pos)),
                                      center_red - float(np.median(neg))))
            if hit < 26 or not thick:
                continue
            if float(np.median(thick)) > 6.5:
                continue
            if flanks / max(1, hit * 6) > 0.18:
                continue
            if not ridges or float(np.median(ridges)) < 45.0:
                continue
            ys, xs = np.nonzero(red_mask)
            proj = (xs - x1) * ux + (ys - y1) * uy
            perp = np.abs(-(xs - x1) * uy + (ys - y1) * ux)
            sel = (perp <= 6.0) & (proj >= 0.0) & (proj <= best_len)
            if int(sel.sum()) < 25:
                continue
            bins = np.bincount(np.clip((proj[sel] / max(best_len, 1e-6) * 9).astype(int), 0, 8),
                               minlength=9)
            min_px = 4 if best_len < 130 else 5
            min_bins = 6 if best_len < 130 else 4
            if int((bins >= min_px).sum()) < min_bins:
                continue
            return (x + x1, y + y1, x + x2, y + y2)
        return None

    # ------------------------------------------------------------ toast
    def score_catch_toast(self, frame: np.ndarray) -> float:
        """Left-side item gain banner ("+1 <fish>").  Mobile-adapted ROI.

        Keeps the original scoring idea: white text mass + dark pill behind it +
        edge-rich icon, but with fractions instead of 1280x720 pixel boxes.
        """
        if frame is None or frame.ndim != 3:
            return 0.0
        h, w = frame.shape[:2]
        # left edge, vertically around 55-75% of the height (measured on tablet)
        x0, y0 = int(w * 0.02), int(h * 0.56)
        x1, y1 = int(w * 0.30), int(h * 0.80)
        crop = frame[y0:y1, x0:x1]
        if crop.size == 0:
            return 0.0
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        white = ((hsv[:, :, 1] < 55) & (hsv[:, :, 2] > 205))
        white_px = int(white.sum())
        if white_px < 40 or white_px > 6000:
            return 0.0
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        edge = int((cv2.Canny(gray, 50, 140) > 0).sum())
        if edge < 60:
            return 0.0
        return min(white_px, 600) * 1.0 + min(edge, 250) * 0.5


def draw_overlay(frame: np.ndarray, *, bobber=None, bite=None, red=None,
                 text: str | None = None) -> np.ndarray:
    out = frame.copy()
    if bobber is not None:
        cv2.circle(out, (int(bobber[0]), int(bobber[1])), 14, (0, 140, 255), 2)
        cv2.putText(out, "bobber", (int(bobber[0]) + 16, int(bobber[1])), cv2.FONT_HERSHEY_SIMPLEX,
                    0.45, (0, 140, 255), 1)
    if bite is not None:
        cv2.circle(out, (bite.cx, bite.cy), 18, (0, 255, 255), 2)
        cv2.putText(out, f"BITE {bite.cc:.2f}", (bite.cx + 20, bite.cy), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, (0, 255, 255), 2)
    if red is not None:
        cv2.line(out, red[:2], red[2:], (0, 0, 255), 2)
    if text:
        cv2.putText(out, text, (12, out.shape[0] - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (255, 255, 255), 3, cv2.LINE_AA)
        cv2.putText(out, text, (12, out.shape[0] - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (20, 20, 20), 1, cv2.LINE_AA)
    return out