"""E03 visual signal adapter: pixels -> :class:`petit.observable.VisualSignals`.

The detector layer is intentionally thin.  E03 owns the *contract* (which
signals exist, when they are affirmative and how they reduce to a world state);
it does not recalibrate the E05/E06/E07 detectors.  Three real signals are
added here because the live HUD exposes them and the state machine needs them:

``hud_free``
    Cream fraction of the tool badge (existing E01/E02

    signal; used only as one affirmative input).
``bite_glow`` / ``action_similarity``
    The action button turns gold and changes its icon when a fish bites.  The
    operator confirmed this on the tablet.  ``action_similarity`` compares the
    live icon crop against a template captured from a real idle frame; a
    changed icon is the "tension minigame" cue, not a catch.
``reel_side_view`` / ``reel_button`` / ``reel_line`` / ``red_tension``
    Minigame signals.  During the minigame these outrank the generic HUD.

``positive_catch`` is always ``False``: the verified positive is E07.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .android_vision import (ACTION_BTN, AndroidFishingVision, px_roi)

REPO = Path(__file__).resolve().parents[2]
TEMPLATES = REPO / "config" / "templates"


@dataclass
class SignalMetrics:
    """Continuous measurements kept for the evidence, never for "looking good"."""

    hud_free: float = 0.0
    bite_glow: float = 0.0
    action_white: float = 0.0
    action_similarity: float | None = None
    action_crop: tuple[int, int, int, int] | None = None
    top_mean_v: float = 0.0
    top_sky_fraction: float = 0.0
    mean_v: float = 0.0
    bobber: tuple[float, float, float] | None = None
    red_segment: tuple[int, int, int, int] | None = None

    def as_dict(self) -> dict:
        return {
            "hud_free": round(self.hud_free, 4),
            "bite_glow": round(self.bite_glow, 4),
            "action_white": round(self.action_white, 4),
            "action_similarity": (None if self.action_similarity is None
                                  else round(self.action_similarity, 4)),
            "action_crop": self.action_crop,
            "top_mean_v": round(self.top_mean_v, 1),
            "top_sky_fraction": round(self.top_sky_fraction, 4),
            "mean_v": round(self.mean_v, 1),
            "bobber": (None if self.bobber is None
                       else [round(v, 1) for v in self.bobber]),
            "red_segment": self.red_segment,
        }


@dataclass
class StateVision:
    """Extract E03 signals from one BGR frame.

    Thresholds are deliberately conservative and documented next to the real
    measurements that motivated them.  A missing measurement is reported as
    ``None`` rather than guessed.
    """

    hud_threshold: float = 0.20
    bite_glow_threshold: float = 0.12
    action_similarity_threshold: float = 0.80
    reel_white_threshold: float = 0.09
    side_view_top_v: float = 185.0
    blocking_mean_v: float = 45.0
    template_path: Path = field(default_factory=lambda: TEMPLATES / "action_idle.png")

    def __post_init__(self) -> None:
        self._template = cv2.imread(str(self.template_path), cv2.IMREAD_COLOR)
        self._vision = AndroidFishingVision(log=lambda *_a, **_k: None)

    # -- public -----------------------------------------------------------
    def signals(self, frame: np.ndarray, *, include_bobber: bool = True,
                include_red: bool = True
                ) -> tuple["VisualSignals", SignalMetrics]:
        from .observable import VisualSignals

        metrics = SignalMetrics()
        if frame is None or frame.ndim != 3 or frame.size == 0:
            return VisualSignals(), metrics

        h, w = frame.shape[:2]
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        metrics.mean_v = float(hsv[:, :, 2].mean())

        metrics.hud_free = float(AndroidFishingVision.tool_panel_score(frame))

        r = max(12, int(round(0.078 * min(w, h))))
        cx, cy = int(ACTION_BTN[0] * w), int(ACTION_BTN[1] * h)
        x0, y0 = max(0, cx - r), max(0, cy - r)
        x1, y1 = min(w, cx + r), min(h, cy + r)
        crop = frame[y0:y1, x0:x1]
        metrics.action_crop = (x0, y0, x1 - x0, y1 - y0)
        if crop.size:
            ch = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            s = ch[:, :, 1].astype(np.int16)
            v = ch[:, :, 2].astype(np.int16)
            metrics.bite_glow = float(
                ((ch[:, :, 0] >= 18) & (ch[:, :, 0] <= 40)
                 & (s > 90) & (v > 140)).mean())
            metrics.action_white = float(((s < 45) & (v > 185)).mean())
            if self._template is not None:
                tpl = cv2.resize(self._template, (crop.shape[1], crop.shape[0]),
                                 interpolation=cv2.INTER_AREA)
                match = cv2.matchTemplate(crop, tpl, cv2.TM_CCOEFF_NORMED)
                metrics.action_similarity = float(match[0, 0])

        top = hsv[:max(1, int(0.15 * h)), :]
        metrics.top_mean_v = float(top[:, :, 2].mean())
        metrics.top_sky_fraction = float(
            ((top[:, :, 2] > 150) & (top[:, :, 1] < 140)
             & (top[:, :, 0] > 85) & (top[:, :, 0] < 115)).mean())

        bobber = self._vision.detect_bobber(frame) if include_bobber else None
        metrics.bobber = bobber
        line_cast = bool(bobber is not None
                         and bobber[0] > 0.15 * w
                         and bobber[1] > 0.20 * h)

        red = self._vision.detect_red_line(frame) if include_red else None
        metrics.red_segment = None if red is None else tuple(int(x) for x in red)

        side_view = bool(metrics.top_mean_v > self.side_view_top_v
                         and metrics.top_sky_fraction > 0.03)

        similarity = metrics.action_similarity
        changed_icon = (similarity is not None
                        and similarity < self.action_similarity_threshold)
        bite = bool(metrics.bite_glow >= self.bite_glow_threshold)
        reel_button = bool(changed_icon and not bite
                           and metrics.action_white > self.reel_white_threshold)

        blocked = bool(metrics.mean_v < self.blocking_mean_v)

        rod_equipped = bool(metrics.hud_free < self.hud_threshold
                            and not line_cast and not bite
                            and not side_view and not red
                            and (similarity is None
                                 or similarity >= self.action_similarity_threshold))

        signals = VisualSignals(
            hud_free=metrics.hud_free,
            rod_equipped=rod_equipped,
            line_cast=line_cast,
            bite=bite,
            bite_glow=metrics.bite_glow,
            action_similarity=similarity,
            reel_side_view=side_view,
            reel_button=reel_button,
            reel_line=bool(red is not None),
            red_tension=bool(red is not None),
            blocking_overlay=blocked,
            # E03 never accredits a positive catch.  E07 owns that evidence.
            positive_catch=False,
        )
        return signals, metrics

    # -- compatibility ----------------------------------------------------
    def observe(self, frame: np.ndarray, *, observed_mono: float,
                frame_ref: "FrameRef | None" = None):
        """Return a full :class:`ObservableObservation` for a frame."""
        from .observable import FrameRef, Observation

        signals, _metrics = self.signals(frame)
        return Observation(frame=frame_ref, signals=signals,
                           observed_mono=float(observed_mono))