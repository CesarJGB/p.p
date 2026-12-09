"""Android port of MaaPetit's fishing loop.

Ported concepts (see docs/04-port-maapetit.md for the file:line references):
  * hold-to-charge cast + reticle steering           (action/fishing.py)
  * bite detection before reeling                    (fishing_vision.py)
  * legacy reeling concepts, now removed in favour of E04 (no second policy)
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


# --- E04: the parallel recovery loop was removed ---------------------------
#
# This module used to carry a second, independently executable reel policy
# ported from MaaPetit (host-side hold/release constants, its own idle rule and
# its own frame handling).  E04 makes :class:`petit.semiauto.SemiAutoFisher`
# the single executable recovery policy and leaves this shim so old scripts
# fail loudly instead of silently running a second policy.
#
# The historical 1.10 s / 0.45 s / 0.14 s values are kept in
# ``petit.recovery.RecoveryConfig.game_provisional_uncalibrated`` only as a
# labelled, non-authoritative compatibility profile.  E05/E06 own the real
# game windows.

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable

import numpy as np

from .scrcpy import ScrcpyClient


class ParallelRecoveryRemoved(RuntimeError):
    """Raised when an old caller tries to execute the removed reel policy."""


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
    """Removed E02/E03 parallel policy.  Kept only as a hard diagnostic gate.

    Old callers get :class:`ParallelRecoveryRemoved` before any touch is sent.
    Use :class:`petit.semiauto.SemiAutoFisher` with a
    :class:`petit.actuator.TouchActuator`; that is the only executable recovery
    policy in this tree.
    """

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs

    def _raise(self) -> None:
        raise ParallelRecoveryRemoved(
            "ReelController was removed in E04. The only executable recovery "
            "policy is petit.semiauto.SemiAutoFisher with a TouchActuator "
            "(backend A or B). Aiming-only scripts must stop before reeling.")

    def hold(self, want: bool) -> bool:
        self._raise()
        return False

    def flush_and_rehold(self, release_s: float) -> bool:
        self._raise()
        return False

    def run(self, **kwargs) -> ReelOutcome:
        self._raise()
        raise AssertionError("unreachable")
