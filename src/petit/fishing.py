"""Android port of MaaPetit's fishing loop.

Ported concepts (see docs/04-port-maapetit.md for the file:line references):
  * hold-to-charge cast + reticle steering           (action/fishing.py)
  * bite detection before reeling                    (fishing_vision.py)
  * continuous-hold reeling with red-line anti-snap  (fishing_vision.py run_reel_loop)
  * idle-HUD / catch-dialogue exit conditions        (fishing_vision.py)

Windows primitives are replaced by the Android compatibility layer:
  set_left_hold(mouse)     -> touch DOWN/UP on the action button
  capture_frame()          -> latest decoded scrcpy frame
  keyboard tools ring      -> touch on the tool button

Constants below are copied from MaaPetit's reel loop on purpose: they encode
measured game behaviour (snap timing, duty cycle) and must not be "improved".
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable

import cv2
import numpy as np

from .scrcpy import ScrcpyClient


# --- ported timing constants (fishing_vision.py) ---------------------------
INITIAL_LIFT_HOLD_S = 1.10      # unconditional hold after the bite (hookset)
RED_HOLD_S = 0.16               # max continuous hold while the line is red
RED_RELEASE_S = 0.045           # crisp release that flushes the snap timer
RED_CLEAR_CONFIRM_FRAMES = 1    # one clear frame is enough to resume
RED_EVENT_DEBOUNCE_S = 0.35
RED_ENTRY_MIN_HOLD_S = 0.08
REEL_TIMEOUT_S = 45.0
TAB_CONFIRM_FRAMES = 2          # idle HUD must be seen twice -> caught


class State(StrEnum):
    IDLE = "idle"
    AIMING = "aiming"
    CAST = "cast"
    WAIT_BITE = "wait_bite"
    REEL = "reel"
    RESULT = "result"
    BLOCKED = "blocked"


@dataclass
class Layout:
    """Normalized touch targets measured on the 2800x1752 tablet (16:10)."""

    action_btn: tuple[float, float] = (0.874, 0.766)
    tool_btn: tuple[float, float] = (0.898, 0.554)
    joystick: tuple[float, float] = (0.215, 0.78)
    camera_zone: tuple[float, float] = (0.62, 0.62)

    def px(self, frame: np.ndarray, point: tuple[float, float]) -> tuple[float, float]:
        h, w = frame.shape[:2]
        return point[0] * w, point[1] * h


@dataclass
class ReelOutcome:
    outcome: str
    red_events: int = 0
    frames: int = 0
    stopped_at: float | None = None
    notes: list[str] = field(default_factory=list)


class ReelController:
    """Continuous-hold reel with red-line anti-snap, ported from MaaPetit.

    Android equivalent of `set_left_hold`: keep one finger pressed on the cast
    button; a "release" is a real touch-up for `release_s` and a re-press.
    """

    def __init__(self, client: ScrcpyClient, layout: Layout,
                 red_detector: Callable[[np.ndarray], object | None],
                 idle_detector: Callable[[np.ndarray], bool],
                 stop_check: Callable[[], bool] = lambda: False,
                 *, log: Callable[[str], None] = print) -> None:
        self.client = client
        self.layout = layout
        self.red_detector = red_detector
        self.idle_detector = idle_detector
        self.stop_check = stop_check
        self.log = log
        self._down = False
        self._down_at = 0.0

    # -- touch primitives (Android equivalents of set_left_hold) -----------
    def _btn(self) -> tuple[float, float]:
        frame = self.client.frame()
        if frame is None:
            return 0.0, 0.0
        return self.layout.px(frame, self.layout.action_btn)

    def hold(self, want: bool) -> bool:
        if want and not self._down:
            x, y = self._btn()
            self.client.hold_start(x, y)
            self._down = True
            self._down_at = time.monotonic()
            return True
        if not want and self._down:
            x, y = self._btn()
            self.client.hold_end(x, y)
            self._down = False
            return True
        return True

    def flush_and_rehold(self, release_s: float) -> bool:
        self.hold(False)
        time.sleep(release_s)
        if self.stop_check():
            return False
        return self.hold(True)

    # -- main loop (structure mirrors run_reel_loop) -----------------------
    def run(self, *, timeout_s: float = REEL_TIMEOUT_S,
            initial_lift_s: float = INITIAL_LIFT_HOLD_S,
            red_hold_s: float = RED_HOLD_S,
            red_release_s: float = RED_RELEASE_S) -> ReelOutcome:
        t0 = time.monotonic()
        deadline = t0 + timeout_s
        red_active = False
        red_clear = 0
        red_events = 0
        last_red = -1e9
        idle_streak = 0
        frames = 0
        self.hold(True)
        try:
            while time.monotonic() < deadline:
                if self.stop_check():
                    return ReelOutcome("stopped", red_events, frames)
                frame = self.client.frame(max_age_s=2.0)
                if frame is None:
                    time.sleep(0.03)
                    continue
                now = time.monotonic()
                elapsed = now - t0
                frames += 1

                if elapsed >= 0.80 and self.idle_detector(frame):
                    idle_streak += 1
                    if idle_streak >= TAB_CONFIRM_FRAMES:
                        self.hold(False)
                        return ReelOutcome("caught", red_events, frames)
                else:
                    idle_streak = 0

                if elapsed < initial_lift_s:
                    self.hold(True)
                    time.sleep(0.05)
                    continue

                if idle_streak:
                    time.sleep(0.05)
                    continue

                red = self.red_detector(frame)
                if red is not None:
                    red_clear = 0
                    held_s = now - self._down_at if self._down else 0.0
                    if not red_active:
                        red_active = True
                        if now - last_red >= RED_EVENT_DEBOUNCE_S:
                            red_events += 1
                        last_red = now
                        if held_s >= RED_ENTRY_MIN_HOLD_S:
                            if not self.flush_and_rehold(red_release_s):
                                return ReelOutcome("stopped", red_events, frames)
                            continue
                    else:
                        last_red = now
                    if held_s >= red_hold_s:
                        if not self.flush_and_rehold(red_release_s):
                            return ReelOutcome("stopped", red_events, frames)
                    else:
                        self.hold(True)
                        time.sleep(min(0.05, max(0.015, red_hold_s - held_s)))
                else:
                    if red_active:
                        red_clear += 1
                        if red_clear >= RED_CLEAR_CONFIRM_FRAMES:
                            red_active = False
                            red_clear = 0
                    self.hold(True)
                    time.sleep(0.05)
        finally:
            self.hold(False)
        return ReelOutcome("timeout", red_events, frames)