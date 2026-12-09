"""Canonical cast-landing-indicator recognition (P14.1).

What the visual indicators are (evidence and hypotheses):

* The **cast landing indicator** is the white ripple/teardrop marker rendered
  on the water while the cast control is held.  Its state is ``solid`` when
  the projected landing point is valid/on a fish, ``miss`` when the ring is
  dashed, and ``red`` when the projected point falls on dry land.  This is the
  indicator MaaPetit's ``CastReticle``/``ReticleClassifier`` model describes.
* It is **not** the player, the rod tip, the bobber after the cast, the charge
  ring around the action button, the yellow feet/position marker, or any HUD
  icon.  Those are rejected explicitly (and the published evidence contains
  many such look-alikes).
* The ONNX model ``reticle_cls.onnx`` classifies a crop (none/miss/solid/red);
  it does **not** localise the indicator.  Localisation here is geometric
  (whiteness high-pass + multi-scale arc template + elliptical ring
  verification) and the classifier is only corroboration.

The recogniser abstains with ``detected=False``/``state=unknown`` when the
evidence is insufficient.  It never returns a position inferred only from a
classifier label.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from ..perception.types import FrameIdentity, FrameStatus
from .types import (ReticleObservation, ReticleState, ReticleType, unit)

REPO = Path(__file__).resolve().parents[3]
DEFAULT_RING_TEMPLATE = REPO / "config" / "templates" / "reticle_ring.png"
DEFAULT_RETICLE_MODEL = (REPO / "research" / "MaaPetit" / "resource" /
                         "model" / "coastal" / "reticle_cls.onnx")
DEFAULT_BOBBER_DIR = (REPO / "research" / "MaaPetit" / "resource" / "image" /
                      "fishing")


@dataclass(frozen=True)
class ReticleConfig:
    # -- search area / exclusions -----------------------------------------
    search_roi_norm: tuple[float, float, float, float] = (0.02, 0.10, 0.98, 0.92)
    exclusion_rois: tuple[tuple[float, float, float, float], ...] = (
        (0.00, 0.00, 0.36, 0.27),   # top-left HUD / quest text block
        (0.62, 0.00, 1.00, 0.16),   # top-right HUD
        (0.84, 0.42, 1.00, 0.92),   # action / tool column
        (0.00, 0.93, 1.00, 1.00),   # bottom UI strip
    )
    character_suppression: bool = True
    character_box_norm: tuple[float, float, float, float] = (0.30, 0.45, 0.62, 0.90)

    # -- template / ring geometry -----------------------------------------
    ring_template: str = str(DEFAULT_RING_TEMPLATE)
    bobber_dir: str = str(DEFAULT_BOBBER_DIR)
    template_scales: tuple[float, ...] = (0.55, 0.70, 0.85, 1.0, 1.2, 1.4, 1.7, 2.0)
    min_template_score: float = 0.48
    ring_rx_frac: tuple[float, float] = (0.028, 0.095)
    ring_aspects: tuple[float, ...] = (0.42, 0.52, 0.62, 0.72, 0.82)
    ring_samples: int = 48
    min_ring_coverage: float = 0.48
    min_ring_contrast: float = 16.0
    min_candidate_score: float = 0.55
    max_candidates: int = 24

    # -- state classification ---------------------------------------------
    classifier_path: str = str(DEFAULT_RETICLE_MODEL)
    classifier_crop_norm: tuple[float, float] = (0.18, 0.16)
    classifier_weight: float = 0.35
    red_hue_low: int = 8
    red_hue_high: int = 172
    red_sat_min: int = 110
    red_val_min: int = 140
    min_red_coverage: float = 0.40
    reject_line_through: bool = True
    line_min_length_frac: float = 1.15
    line_max_center_distance_frac: float = 0.38
    solid_min_coverage: float = 0.52
    solid_max_transitions: int = 9
    miss_min_coverage: float = 0.28
    miss_min_transitions: int = 7

    # -- temporal ----------------------------------------------------------
    max_age_s: float = 0.35
    max_jump_norm: float = 0.14
    jump_penalty: float = 0.35
    acquire_min_confidence: float = 0.55
    keep_min_confidence: float = 0.45
    track_gate_norm: float = 0.20

    # -- output ------------------------------------------------------------
    default_uncertainty_norm: float = 0.08
    calibration: str = "provisional"

    def as_dict(self) -> dict:
        return {
            "search_roi_norm": list(self.search_roi_norm),
            "exclusion_rois": [list(r) for r in self.exclusion_rois],
            "ring_template": self.ring_template,
            "template_scales": list(self.template_scales),
            "min_template_score": self.min_template_score,
            "ring_rx_frac": list(self.ring_rx_frac),
            "ring_aspects": list(self.ring_aspects),
            "min_ring_coverage": self.min_ring_coverage,
            "min_ring_contrast": self.min_ring_contrast,
            "min_candidate_score": self.min_candidate_score,
            "classifier_path": self.classifier_path,
            "max_age_s": self.max_age_s,
            "max_jump_norm": self.max_jump_norm,
            "calibration": self.calibration,
            "provisional": (
                "ring_rx_frac", "min_ring_coverage", "min_ring_contrast",
                "min_template_score", "max_jump_norm", "solid thresholds",
                "red thresholds", "classifier weight"),
        }


@dataclass
class _Candidate:
    x: float
    y: float
    rx: float
    ry: float
    score: float
    ring_coverage: float
    ring_contrast: float
    transitions: int
    white_fraction: float
    red_fraction: float
    template_score: float
    source: str
    red_ring: bool = False
    state: ReticleState = ReticleState.UNKNOWN
    state_confidence: float = 0.0
    classifier_label: str | None = None
    classifier_confidence: float = 0.0
    reasons: tuple[str, ...] = ()

    def as_debug(self) -> dict:
        return {
            "position_norm": [round(self.x, 6), round(self.y, 6)],
            "radius_norm": [round(self.rx, 6), round(self.ry, 6)],
            "score": round(self.score, 4),
            "ring_coverage": round(self.ring_coverage, 4),
            "ring_contrast": round(self.ring_contrast, 3),
            "transitions": self.transitions,
            "white_fraction": round(self.white_fraction, 4),
            "red_fraction": round(self.red_fraction, 4),
            "template_score": round(self.template_score, 4),
            "source": self.source,
            "state": self.state.value,
            "classifier": [self.classifier_label,
                           round(self.classifier_confidence, 4)],
            "reasons": list(self.reasons),
        }


class ReticleRecognizer:
    """Localise and classify the cast landing indicator in one frame."""

    def __init__(self, config: ReticleConfig | None = None, *,
                 load_classifier: bool = True) -> None:
        self.config = config or ReticleConfig()
        self._cv2 = None
        self._ring_templates: list[tuple[float, np.ndarray]] = []
        self._bobber_templates: list[tuple[str, float, np.ndarray]] = []
        self._classifier = None
        self._classifier_failed = ""
        self._load_templates()
        if load_classifier:
            self._load_classifier()
        self._last: ReticleObservation | None = None
        self._velocity = (0.0, 0.0)
        self._track_id: str | None = None
        self._misses = 0
        self._track_counter = 0
        self.stats = {"frames": 0, "detected": 0, "unknown": 0,
                      "rejected": 0, "classifier_calls": 0}

    # -- lazy OpenCV -------------------------------------------------------
    def _cv(self):
        if self._cv2 is None:
            import cv2
            self._cv2 = cv2
        return self._cv2

    def _load_templates(self) -> None:
        cv2 = self._cv()
        path = Path(self.config.ring_template)
        base = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if base is not None:
            for scale in self.config.template_scales:
                h, w = base.shape[:2]
                size = (max(8, int(round(w * scale))),
                        max(8, int(round(h * scale))))
                tpl = cv2.resize(base, size, interpolation=(
                    cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC))
                self._ring_templates.append((scale, np.ascontiguousarray(tpl)))
        # Optional stronger localisation templates.  They come from the
        # external MaaPetit checkout (AGPL, not redistributed) and are used only
        # when present; the project-owned ring template remains sufficient to
        # run the recogniser.
        bobber_dir = Path(self.config.bobber_dir)
        for name in ("cast_bobber_hit.png", "cast_bobber_miss.png"):
            path = bobber_dir / name
            if not path.exists():
                continue
            img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            for scale in (0.9, 1.0, 1.15, 1.3, 1.5, 1.7, 1.9, 2.2, 2.5, 2.8):
                h, w = img.shape[:2]
                size = (max(8, int(round(w * scale))),
                        max(8, int(round(h * scale))))
                tpl = cv2.resize(img, size, interpolation=cv2.INTER_CUBIC)
                self._bobber_templates.append((name, scale,
                                               np.ascontiguousarray(tpl)))

    def _load_classifier(self) -> None:
        path = Path(self.config.classifier_path)
        if not path.exists():
            self._classifier_failed = "model_missing"
            return
        try:
            from ..vision import ReticleClassifier
            self._classifier = ReticleClassifier(path)
        except Exception as exc:  # noqa: BLE001 - classifier is corroboration
            self._classifier = None
            self._classifier_failed = f"{type(exc).__name__}:{exc}"

    # -- main entry --------------------------------------------------------
    def detect(self, frame: np.ndarray, identity: FrameIdentity, *,
               now_mono: float | None = None) -> ReticleObservation:
        cv2 = self._cv()
        now = float(now_mono if now_mono is not None else identity.decode_mono)
        self.stats["frames"] += 1
        if frame is None or getattr(frame, "size", 0) == 0:
            return self._unknown(identity, ("empty_frame",), now)
        h, w = frame.shape[:2]
        if w < 64 or h < 48:
            return self._unknown(identity, ("frame_too_small",), now)
        if not identity.geometry_valid:
            return self._unknown(identity, ("geometry_invalid",), now)
        if not identity.tracking_time_allowed:
            return self._unknown(identity, ("frame_time_unverified",), now)

        if (self._last is not None
                and self._last.frame.identity_key != identity.identity_key):
            # A new session/geometry/epoch invalidates the old track; never
            # carry a position or velocity across identities.
            self.reset()
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        hp = self._whiteness_highpass(frame, hsv)
        hud = self._hud_mask(h, w)
        search = self._roi_px(self.config.search_roi_norm, w, h)
        if (self._last is not None and self._last.position_norm is not None
                and now - (self._last.observation_mono
                           or self._last.frame.decode_mono) <= 0.6):
            # Local tracking ROI: a full-frame multi-scale search is too costly
            # for a closed loop.  On loss the next call falls back to global.
            px, py = self._last.position_norm
            margin_x = 0.16
            margin_y = 0.14
            lx0 = max(0, int((px - margin_x) * w))
            ly0 = max(0, int((py - margin_y) * h))
            lx1 = min(w, int((px + margin_x) * w))
            ly1 = min(h, int((py + margin_y) * h))
            if lx1 - lx0 >= 96 and ly1 - ly0 >= 96:
                search = (lx0, ly0, lx1 - lx0, ly1 - ly0)
        candidates = self._candidates(hp, gray, hsv, hud, search, w, h)
        self.stats["rejected"] += max(0, len(candidates) -
                                      1 if candidates else 0)
        if not candidates:
            return self._unknown(identity, ("no_candidate",), now)

        prior = self._last
        if prior is not None and prior.position_norm is not None:
            px, py = prior.position_norm
            dt = max(1e-6, identity.decode_mono - (
                prior.observation_mono or identity.decode_mono))
            vx, vy = self._velocity
            predicted = (px + vx * dt, py + vy * dt)
            for cand in candidates:
                jump = math.hypot(cand.x - predicted[0], cand.y - predicted[1])
                cand.score -= self.config.jump_penalty * min(
                    1.0, jump / max(1e-6, self.config.max_jump_norm))
                if jump > self.config.track_gate_norm:
                    cand.reasons += ("temporal_jump",)
            candidates.sort(key=lambda c: c.score, reverse=True)
        best = candidates[0]
        threshold = (self.config.keep_min_confidence
                     if prior is not None else
                     self.config.acquire_min_confidence)
        if best.score < threshold:
            self._misses += 1
            return self._unknown(
                identity, ("score_below_threshold",
                           f"score={best.score:.3f}"), now,
                candidate_count=len(candidates))

        # Temporal consistency: a large jump is only accepted with a clearly
        # stronger candidate; otherwise abstain instead of teleporting.
        tracked = False
        if prior is not None and prior.position_norm is not None:
            jump = math.hypot(best.x - prior.position_norm[0],
                              best.y - prior.position_norm[1])
            if jump <= self.config.track_gate_norm and (
                    "temporal_jump" not in best.reasons):
                tracked = True
            elif best.score < threshold + 0.18:
                self._misses += 1
                return self._unknown(
                    identity, ("temporal_jump_without_strong_evidence",),
                    now, candidate_count=len(candidates))

        if best.state is ReticleState.UNKNOWN:
            self._misses += 1
            return self._unknown(
                identity, ("state_ambiguous",), now,
                candidate_count=len(candidates))
        if best.state is ReticleState.RED:
            # Red is a valid observation of an invalid landing point.  It is
            # still useful to the controller (it must move back to water).
            pass

        if not tracked:
            self._track_counter += 1
            self._track_id = f"ret-{self._track_counter:04d}"
            self._velocity = (0.0, 0.0)
        else:
            if prior is not None and prior.position_norm is not None:
                dt = max(1e-6, identity.decode_mono - (
                    prior.observation_mono or identity.decode_mono))
                inst = ((best.x - prior.position_norm[0]) / dt,
                        (best.y - prior.position_norm[1]) / dt)
                if math.hypot(*inst) <= 2.0:
                    self._velocity = (0.5 * self._velocity[0] + 0.5 * inst[0],
                                      0.5 * self._velocity[1] + 0.5 * inst[1])
        self._misses = 0
        confidence = max(0.0, min(1.0, best.score))
        uncertainty = max(0.004, min(
            self.config.default_uncertainty_norm,
            0.018 + (1.0 - confidence) * 0.10))
        bbox = (max(0.0, best.x - best.rx), max(0.0, best.y - best.ry),
                min(1.0, best.x + best.rx), min(1.0, best.y + best.ry))
        provenance = tuple(dict.fromkeys(best.source.split("+")))
        obs = ReticleObservation(
            frame=identity, detected=True, state=best.state,
            reticle_type=ReticleType.CAST_LANDING,
            position_norm=(best.x, best.y),
            center_norm=(best.x, best.y),
            bbox_norm=bbox,
            confidence=confidence,
            uncertainty_norm=uncertainty,
            observation_mono=identity.decode_mono,
            valid_until_mono=identity.decode_mono + self.config.max_age_s,
            provenance=provenance,
            rejection_reasons=best.reasons,
            candidate_count=len(candidates),
            track_id=self._track_id,
            tracked=tracked,
            predicted_position_norm=(best.x + self._velocity[0] * 0.1,
                                     best.y + self._velocity[1] * 0.1),
            state_confidence=best.state_confidence,
            geometry_score=best.ring_coverage,
            classifier_label=best.classifier_label,
            classifier_confidence=best.classifier_confidence,
            debug={"best": best.as_debug(),
                   "classifier_error": self._classifier_failed,
                   "top": [c.as_debug() for c in candidates[:3]]})
        self._last = obs
        self.stats["detected"] += 1
        return obs

    def reset(self) -> None:
        self._last = None
        self._velocity = (0.0, 0.0)
        self._track_id = None
        self._misses = 0

    # -- candidate generation ---------------------------------------------
    def _candidates(self, hp: np.ndarray, gray: np.ndarray, hsv: np.ndarray,
                    hud: np.ndarray, search: tuple[int, int, int, int],
                    w: int, h: int) -> list[_Candidate]:
        cv2 = self._cv()
        x, y, rw, rh = search
        crop = hp[y:y + rh, x:x + rw]
        if crop.size == 0:
            return []
        peaks: list[tuple[float, float, float, str]] = []
        # Ring arc template.
        for scale, tpl in self._ring_templates:
            th, tw = tpl.shape[:2]
            if crop.shape[0] < th or crop.shape[1] < tw:
                continue
            res = cv2.matchTemplate(crop, tpl, cv2.TM_CCOEFF_NORMED)
            # Keep a few strong local maxima per scale instead of only one.
            work = res.copy()
            for _ in range(5):
                _, score, _, loc = cv2.minMaxLoc(work)
                if score < self.config.min_template_score:
                    break
                px = x + loc[0] + tw / 2.0
                py = y + loc[1] + th / 2.0 + 0.30 * th
                peaks.append((float(score), px, py, "ring_template"))
                x0 = max(0, loc[0] - tw // 2)
                y0 = max(0, loc[1] - th // 2)
                work[y0:loc[1] + th // 2 + 1, x0:loc[0] + tw // 2 + 1] = -1.0
        # Optional teardrop templates (stronger when the external checkout is
        # present).  Their bounding-box centre is already the marker centre.
        for name, scale, tpl in self._bobber_templates:
            th, tw = tpl.shape[:2]
            if crop.shape[0] < th or crop.shape[1] < tw:
                continue
            res = cv2.matchTemplate(crop, tpl, cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(res)
            if score >= 0.52:
                peaks.append((float(score), x + loc[0] + tw / 2.0,
                              y + loc[1] + th / 2.0,
                              "bobber_template:" + name))
        # Structural candidates from connected white/red components.  A ring
        # is a closed-ish contour; fitEllipse gives its centre directly and is
        # much less ambiguous than a single arc template on textured water.
        # Dashed rings are handled by closing the mask before contouring.
        contours = self._contour_centers(hsv, search, w, h)
        for cx, cy, label in contours:
            peaks.append((0.30, cx, cy, "contour:" + label))
        if not peaks:
            return []
        # Structural evidence is verified first; template-only peaks still
        # need a real ring score to survive.
        peaks.sort(key=lambda item: (item[3].startswith("contour"),
                                     item[0]), reverse=True)
        kept: list[tuple[float, float, float, str]] = []
        min_sep = 0.030 * min(w, h)
        for item in peaks:
            _, px, py, _ = item
            if any(math.hypot(px - kx, py - ky) < min_sep
                   for _, kx, ky, _ in kept):
                continue
            kept.append(item)
            if len(kept) >= self.config.max_candidates:
                break

        out: list[_Candidate] = []
        seen: list[tuple[float, float]] = []
        for template_score, px, py, source in kept:
            if self._masked(hud, px, py):
                continue
            if self.config.character_suppression and self._in_character_box(
                    px / w, py / h):
                continue
            ring = self._best_ring(hp, hsv, px, py, w, h)
            if ring is None:
                continue
            rx, ry, coverage, contrast, transitions, white_fraction, red_fraction, red_ring = ring
            if coverage < self.config.min_ring_coverage:
                continue
            if contrast < self.config.min_ring_contrast:
                continue
            if (self.config.reject_line_through
                    and self._line_through(hsv, px, py, rx, ry, w, h)):
                continue
            # Reject thin-line/rod pixels: a ring must have material on many
            # angles, not just a bright segment.
            score = (0.50 * coverage + 0.20 * min(1.0, contrast / 40.0)
                     + 0.20 * template_score
                     + 0.10 * min(1.0, white_fraction / 0.35))
            if red_ring:
                score = max(score, 0.55 + 0.35 * min(1.0, coverage))
            if score < self.config.min_candidate_score:
                continue
            if any(math.hypot(px - sx, py - sy) < min_sep for sx, sy in seen):
                continue
            seen.append((px, py))
            cand = _Candidate(
                x=px / w, y=py / h, rx=rx / w, ry=ry / h,
                score=score, ring_coverage=coverage, ring_contrast=contrast,
                transitions=transitions, white_fraction=white_fraction,
                red_fraction=red_fraction, template_score=template_score,
                source=source + "+ring")
            self._classify_state(cand, gray, hsv, w, h)
            out.append(cand)
        out.sort(key=lambda c: c.score, reverse=True)
        return out

    def _line_through(self, hsv: np.ndarray, cx: float, cy: float,
                      rx: float, ry: float, w: int, h: int) -> bool:
        """Reject a candidate pierced by a rod/fishing-line-like segment.

        The real landing indicator is an isolated world marker; the rod tip
        and the line can form a convincing white loop in some frames (an
        observed false positive).  A long high-contrast segment crossing the
        candidate centre is treated as line evidence, not a reticle.
        """
        cv2 = self._cv()
        pad = int(max(rx, ry) * 2.2) + 6
        x0 = max(0, int(cx) - pad)
        y0 = max(0, int(cy) - pad)
        x1 = min(w, int(cx) + pad + 1)
        y1 = min(h, int(cy) + pad + 1)
        if x1 - x0 < 12 or y1 - y0 < 12:
            return False
        crop = hsv[y0:y1, x0:x1]
        mask = ((crop[:, :, 1] < 95)
                & (crop[:, :, 2] > 150)).astype(np.uint8) * 255
        if int(cv2.countNonZero(mask)) < 8:
            return False
        min_len = max(10.0, self.config.line_min_length_frac
                      * min(rx, ry) * 2.0)
        lines = cv2.HoughLinesP(mask, 1, np.pi / 180, threshold=18,
                                minLineLength=int(min_len),
                                maxLineGap=max(2, int(min(rx, ry) * 0.35)))
        if lines is None:
            return False
        lx = cx - x0
        ly = cy - y0
        limit = self.config.line_max_center_distance_frac * max(rx, ry)
        raw_lines = lines.reshape(-1, 4)
        for line in raw_lines:
            ax, ay, bx, by = (float(line[0]), float(line[1]),
                              float(line[2]), float(line[3]))
            dx, dy = bx - ax, by - ay
            seg = math.hypot(dx, dy)
            if seg < min_len:
                continue
            # Distance from centre to the infinite line, plus projection
            # containment so a far parallel edge is not rejected.
            t = ((lx - ax) * dx + (ly - ay) * dy) / max(1e-9, seg * seg)
            if not (-0.15 <= t <= 1.15):
                continue
            px = ax + t * dx
            py = ay + t * dy
            if math.hypot(lx - px, ly - py) <= limit:
                return True
        return False

    def _contour_centers(self, hsv: np.ndarray,
                         search: tuple[int, int, int, int],
                         w: int, h: int) -> list[tuple[float, float, str]]:
        cv2 = self._cv()
        min_dim = min(w, h)
        x0, y0, rw, rh = search
        hsv_roi = hsv[y0:y0 + rh, x0:x0 + rw]
        white = ((hsv_roi[:, :, 1] < 110)
                 & (hsv_roi[:, :, 2] > 145)).astype(np.uint8) * 255
        h_ch = hsv_roi[:, :, 0].astype(np.int16)
        s_ch = hsv_roi[:, :, 1].astype(np.int16)
        v_ch = hsv_roi[:, :, 2].astype(np.int16)
        red = (((h_ch <= self.config.red_hue_low)
                | (h_ch >= self.config.red_hue_high))
               & (s_ch >= self.config.red_sat_min)
               & (v_ch >= self.config.red_val_min)).astype(np.uint8) * 255
        scored: list[tuple[float, float, float, str]] = []
        for label, mask in (("white", white), ("red", red)):
            for kernel in (3, 9, 15):
                closed = cv2.morphologyEx(
                    mask, cv2.MORPH_CLOSE,
                    cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                              (kernel, kernel)))
                contours, _ = cv2.findContours(
                    closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
                for contour in contours:
                    if len(contour) < 24:
                        continue
                    area = cv2.contourArea(contour)
                    if area < 40:
                        continue
                    try:
                        (cx, cy), (a, b), _angle = cv2.fitEllipse(contour)
                    except cv2.error:
                        continue
                    lo, hi = min(a, b), max(a, b)
                    if lo < 12 or hi > 0.42 * min_dim:
                        continue
                    if lo / max(1.0, hi) < 0.24:
                        continue
                    cxg, cyg = cx + x0, cy + y0
                    if not (x0 <= cxg <= x0 + rw and y0 <= cyg <= y0 + rh):
                        continue
                    if self._in_character_box(cxg / w, cyg / h):
                        continue
                    # Prefer closed components with a ring-like size/aspect;
                    # full ring verification still has the final say.
                    aspect = lo / max(1.0, hi)
                    size_score = min(area, 12000.0) / 12000.0
                    aspect_score = max(0.0, 1.0 - abs(aspect - 0.62) / 0.62)
                    scored.append((size_score + 0.6 * aspect_score,
                                   cxg, cyg, label))
        # Structural candidates are cheap to enumerate but expensive to
        # verify; keep the most ring-like ones first.
        scored.sort(key=lambda item: item[0], reverse=True)
        out: list[tuple[float, float, str]] = []
        seen: list[tuple[float, float]] = []
        for _rank, cx, cy, label in scored:
            if any(math.hypot(cx - px, cy - py) < 8.0
                   for px, py in seen):
                continue
            seen.append((cx, cy))
            out.append((cx, cy, label))
            if len(out) >= 24:
                break
        return out

    def _best_ring(self, hp: np.ndarray, hsv: np.ndarray,
                   cx: float, cy: float, w: int, h: int
                   ) -> tuple[float, float, float, float, int, float, float, bool] | None:
        cv2 = self._cv()
        min_dim = min(w, h)
        rx_lo = max(6.0, self.config.ring_rx_frac[0] * min_dim)
        rx_hi = max(rx_lo + 2.0, self.config.ring_rx_frac[1] * min_dim)
        best = None
        theta = np.linspace(0.0, 2.0 * math.pi, self.config.ring_samples,
                            endpoint=False)
        cos_t = np.cos(theta)
        sin_t = np.sin(theta)
        # Work in a local crop large enough for the largest ellipse.
        pad = int(rx_hi * 1.5) + 4
        x0 = max(0, int(cx) - pad)
        y0 = max(0, int(cy) - pad)
        x1 = min(w, int(cx) + pad + 1)
        y1 = min(h, int(cy) + pad + 1)
        if x1 - x0 < 10 or y1 - y0 < 10:
            return None
        hp_crop = hp[y0:y1, x0:x1].astype(np.float32)
        hsv_crop = hsv[y0:y1, x0:x1]
        lx = cx - x0
        ly = cy - y0
        for rx in np.linspace(rx_lo, rx_hi, 7):
            for aspect in self.config.ring_aspects:
                ry = rx * aspect
                xs = np.clip(np.round(lx + rx * cos_t).astype(int),
                             0, hp_crop.shape[1] - 1)
                ys = np.clip(np.round(ly + ry * sin_t).astype(int),
                             0, hp_crop.shape[0] - 1)
                vals = hp_crop[ys, xs]
                # Inner/outer local baseline: a real ring rises above both.
                xi = np.clip(np.round(lx + rx * 0.66 * cos_t).astype(int),
                             0, hp_crop.shape[1] - 1)
                yi = np.clip(np.round(ly + ry * 0.66 * sin_t).astype(int),
                             0, hp_crop.shape[0] - 1)
                xo = np.clip(np.round(lx + rx * 1.30 * cos_t).astype(int),
                             0, hp_crop.shape[1] - 1)
                yo = np.clip(np.round(ly + ry * 1.30 * sin_t).astype(int),
                             0, hp_crop.shape[0] - 1)
                base = np.maximum(hp_crop[yi, xi], hp_crop[yo, xo])
                contrast = vals - base
                on = contrast >= 10.0
                coverage = float(on.mean())
                transitions = int(np.sum(on != np.roll(on, 1)))
                mean_c = float(contrast.mean())
                white = float(((hsv_crop[ys, xs, 1] < 95)
                               & (hsv_crop[ys, xs, 2] > 145)).mean())
                red = self._red_mask_pixels(hsv_crop, ys, xs)
                red_cov = float(red.mean())
                candidate = (float(rx), float(ry), coverage, mean_c,
                             transitions, white, red_cov,
                             red_cov >= self.config.min_red_coverage)
                if best is None:
                    best = candidate
                else:
                    # Prefer more coverage, then higher contrast, then fewer
                    # transitions (solid rings are marginally better).
                    if (candidate[2], candidate[3], -candidate[4]) > (
                            best[2], best[3], -best[4]):
                        best = candidate
        return best

    def _classify_state(self, cand: _Candidate, gray: np.ndarray,
                        hsv: np.ndarray, w: int, h: int) -> None:
        cfg = self.config
        cov = cand.ring_coverage
        tr = cand.transitions
        red = cand.red_fraction
        if red >= cfg.min_red_coverage and cand.ring_contrast >= 8.0:
            cand.state = ReticleState.RED
            cand.state_confidence = min(1.0, 0.55 + 0.45 * red)
            cand.reasons += ("red_ring_geometry",)
            return
        if cov >= cfg.solid_min_coverage and tr <= cfg.solid_max_transitions:
            cand.state = ReticleState.SOLID
            cand.state_confidence = min(1.0, 0.5 + 0.5 * cov)
        elif cov >= cfg.miss_min_coverage and tr >= cfg.miss_min_transitions:
            cand.state = ReticleState.MISS
            cand.state_confidence = min(1.0, 0.45 + 0.35 * cov
                                        + 0.02 * min(tr, 20))
        else:
            cand.state = ReticleState.UNKNOWN
            cand.state_confidence = 0.25
        # ONNX classifier corroborates or vetoes; it never provides position.
        if self._classifier is not None:
            crop_w = max(32, int(round(cfg.classifier_crop_norm[0] * w)))
            crop_h = max(32, int(round(cfg.classifier_crop_norm[1] * h)))
            x0 = int(round(cand.x * w - crop_w / 2))
            y0 = int(round(cand.y * h - crop_h / 2))
            x0 = max(0, min(w - crop_w, x0))
            y0 = max(0, min(h - crop_h, y0))
            crop = gray[y0:y0 + crop_h, x0:x0 + crop_w]
            if crop.size:
                try:
                    import cv2
                    crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
                    label, conf, _ = self._classifier.classify_crop(crop)
                    self.stats["classifier_calls"] += 1
                    cand.classifier_label = label
                    cand.classifier_confidence = conf
                    mapped = {"solid": ReticleState.SOLID,
                              "miss": ReticleState.MISS,
                              "red": ReticleState.RED,
                              "none": ReticleState.NONE}.get(label,
                                                            ReticleState.UNKNOWN)
                    if conf >= 0.62 and mapped is not ReticleState.UNKNOWN:
                        if mapped is ReticleState.NONE:
                            if cand.state is not ReticleState.UNKNOWN and conf >= 0.82:
                                cand.state = ReticleState.UNKNOWN
                                cand.state_confidence = conf
                                cand.reasons += ("classifier_none_veto",)
                        elif mapped is ReticleState.RED:
                            cand.state = ReticleState.RED
                            cand.state_confidence = max(cand.state_confidence,
                                                        conf)
                            cand.reasons += ("classifier_red",)
                        elif cand.state in (ReticleState.UNKNOWN,
                                            ReticleState.NONE,
                                            ReticleState.SOLID,
                                            ReticleState.MISS):
                            cand.state = mapped
                            cand.state_confidence = max(cand.state_confidence,
                                                        conf)
                            cand.reasons += (f"classifier_{label}",)
                except Exception as exc:  # noqa: BLE001
                    self._classifier_failed = f"infer:{type(exc).__name__}"
        if cand.state in (ReticleState.SOLID, ReticleState.MISS):
            cand.score += self.config.classifier_weight * (
                cand.state_confidence - 0.5)
        if cand.state is ReticleState.UNKNOWN:
            cand.reasons += ("state_not_resolved",)

    # -- helpers -----------------------------------------------------------
    def _whiteness_highpass(self, frame: np.ndarray,
                            hsv: np.ndarray | None = None) -> np.ndarray:
        cv2 = self._cv()
        if hsv is None:
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        v = hsv[:, :, 2].astype(np.float32)
        s = hsv[:, :, 1].astype(np.float32)
        base = np.clip(v - 0.45 * s, 0.0, 255.0)
        blur = cv2.GaussianBlur(base, (0, 0), 5.0)
        return np.clip(base - blur + 128.0, 0.0, 255.0).astype(np.uint8)

    def _red_mask_pixels(self, hsv: np.ndarray, ys: np.ndarray,
                         xs: np.ndarray) -> np.ndarray:
        h = hsv[ys, xs, 0].astype(np.int16)
        s = hsv[ys, xs, 1].astype(np.int16)
        v = hsv[ys, xs, 2].astype(np.int16)
        return (((h <= self.config.red_hue_low)
                 | (h >= self.config.red_hue_high))
                & (s >= self.config.red_sat_min)
                & (v >= self.config.red_val_min))

    def _hud_mask(self, h: int, w: int) -> np.ndarray:
        mask = np.zeros((h, w), np.uint8)
        for x0, y0, x1, y1 in self.config.exclusion_rois:
            mask[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)] = 1
        return mask

    @staticmethod
    def _roi_px(roi: tuple[float, float, float, float], w: int, h: int
                ) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = roi
        return (max(0, int(x0 * w)), max(0, int(y0 * h)),
                max(1, min(w, int(x1 * w)) - max(0, int(x0 * w))),
                max(1, min(h, int(y1 * h)) - max(0, int(y0 * h))))

    @staticmethod
    def _masked(mask: np.ndarray, x: float, y: float) -> bool:
        xi = int(max(0, min(mask.shape[1] - 1, round(x))))
        yi = int(max(0, min(mask.shape[0] - 1, round(y))))
        return bool(mask[yi, xi])

    def _in_character_box(self, x: float, y: float) -> bool:
        x0, y0, x1, y1 = self.config.character_box_norm
        return x0 <= x <= x1 and y0 <= y <= y1

    def _unknown(self, identity: FrameIdentity, reasons: Iterable[str],
                 now: float, *, candidate_count: int = 0
                 ) -> ReticleObservation:
        self.stats["unknown"] += 1
        obs = ReticleObservation(
            frame=identity, detected=False, state=ReticleState.UNKNOWN,
            reticle_type=ReticleType.UNKNOWN,
            confidence=0.0, uncertainty_norm=1.0,
            observation_mono=identity.decode_mono,
            valid_until_mono=identity.decode_mono + self.config.max_age_s,
            rejection_reasons=tuple(reasons),
            candidate_count=candidate_count,
            track_id=self._track_id,
            debug={"classifier_error": self._classifier_failed,
                   "misses": self._misses})
        self._last = None
        return obs
