"""Canonical touch-trajectory contract (P14.1 / E04-B extension).

This module is standard-library only.  A trajectory is expressed in normalised
frame coordinates and is *declarative*: creating one does not inject anything.
The Android helper receives a validated pixel trajectory; the offline virtual
plant receives the same object.

Distinctions kept explicit:

* a camera drag, a character move, an aiming-indicator drag and a stationary
  hold are different game controls and different phases;
* a trajectory is bounded by duration, point count, geometry and an absolute
  start deadline;
* the gesture is executed locally on Android once DOWN is accepted, so losing
  the host link cannot leave an unbounded contact.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable

SCHEMA_TRAJECTORY = "petit.p14.touch_trajectory.v1"


class TouchPhase(StrEnum):
    CAMERA_DRAG = "camera_drag"
    CHARACTER_MOVE = "character_move"
    AIM_INDICATOR_DRAG = "aim_indicator_drag"
    STATIONARY = "stationary"
    RELEASE = "release"
    UNKNOWN = "unknown"


class TouchOwner(StrEnum):
    NONE = "none"
    ORIENTATION = "orientation"
    AIM = "aim"
    MANUAL = "manual"


class TrajectoryStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    DOWN = "down"
    MOVING = "moving"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    BUSY = "busy"
    STOPPED = "stopped"
    FAULT = "fault"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class TouchPoint:
    x_norm: float
    y_norm: float

    def as_dict(self) -> dict:
        return {"x": _r(self.x_norm), "y": _r(self.y_norm)}


@dataclass(frozen=True)
class TouchTrajectory:
    action_id: str
    phase: TouchPhase
    points: tuple[TouchPoint, ...]
    duration_ms: int
    created_mono: float
    valid_until_mono: float
    session_id: str
    geometry_id: str
    epoch_id: str
    owner: TouchOwner = TouchOwner.AIM
    reason: str = ""
    calibration: str = "provisional"
    expected_shift_norm: tuple[float, float] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    max_points: int = 16
    max_duration_ms: int = 2000
    max_path_norm: float = 0.75

    # -- geometry ---------------------------------------------------------
    @property
    def identity_key(self) -> tuple[str, str, str]:
        return (self.session_id, self.geometry_id, self.epoch_id)

    @property
    def start(self) -> TouchPoint:
        return self.points[0]

    @property
    def end(self) -> TouchPoint:
        return self.points[-1]

    @property
    def path_length_norm(self) -> float:
        total = 0.0
        for a, b in zip(self.points, self.points[1:]):
            total += math.hypot(b.x_norm - a.x_norm, b.y_norm - a.y_norm)
        return total

    @property
    def delta_norm(self) -> tuple[float, float]:
        return (self.end.x_norm - self.start.x_norm,
                self.end.y_norm - self.start.y_norm)

    def to_pixels(self, width: int, height: int,
                  *, bounds: tuple[int, int, int, int] | None = None
                  ) -> tuple[tuple[int, int], ...]:
        """Convert to integer pixels, optionally clamped to an exclusive box."""
        if width <= 0 or height <= 0:
            raise ValueError("invalid_geometry")
        out: list[tuple[int, int]] = []
        for point in self.points:
            x = int(round(point.x_norm * (width - 1)))
            y = int(round(point.y_norm * (height - 1)))
            if bounds is not None:
                x0, y0, x1, y1 = bounds
                x = max(x0, min(x1 - 1, x))
                y = max(y0, min(y1 - 1, y))
            out.append((x, y))
        return tuple(out)

    # -- validation -------------------------------------------------------
    def validate(self, *, now_mono: float, width: int, height: int,
                 expected_identity: tuple[str, str, str] | None = None,
                 active_contact_known: bool = True,
                 min_duration_ms: int = 24,
                 min_step_interval_ms: float = 4.0,
                 zone_norm: tuple[float, float, float, float] | None = None
                 ) -> str | None:
        """Return a rejection reason, or ``None`` when admissible.

        The same checks are duplicated (not weakened) on the Android helper:
        a host bug must not be able to inject an unbounded trajectory.
        """
        if not self.action_id or len(self.action_id) > 64:
            return "invalid_action_id"
        if not self.points:
            return "empty_trajectory"
        if len(self.points) < 2:
            return "trajectory_too_short"
        if len(self.points) > self.max_points:
            return "too_many_points"
        if not (min_duration_ms <= self.duration_ms <= self.max_duration_ms):
            return "duration_out_of_bounds"
        if now_mono > self.valid_until_mono:
            return "expired_before_start"
        if not math.isfinite(self.valid_until_mono):
            return "invalid_deadline"
        if not active_contact_known:
            return "contact_state_unknown"
        if expected_identity is not None and self.identity_key != expected_identity:
            return "identity_mismatch"
        if width <= 0 or height <= 0:
            return "invalid_geometry"
        coords = []
        for point in self.points:
            if not (math.isfinite(point.x_norm) and math.isfinite(point.y_norm)):
                return "non_finite_point"
            if not (0.0 <= point.x_norm <= 1.0 and 0.0 <= point.y_norm <= 1.0):
                return "point_outside_frame"
            coords.append((point.x_norm, point.y_norm))
        if zone_norm is not None:
            x0, y0, x1, y1 = zone_norm
            for x, y in coords:
                if not (x0 <= x <= x1 and y0 <= y <= y1):
                    return "point_outside_active_zone"
        if self.path_length_norm > self.max_path_norm + 1e-9:
            return "path_too_long"
        if self.path_length_norm <= 1e-9 and self.phase is not TouchPhase.STATIONARY:
            return "zero_length"
        interval = self.duration_ms / max(1, len(self.points) - 1)
        if interval < min_step_interval_ms:
            return "move_interval_too_short"
        return None

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_TRAJECTORY,
            "action_id": self.action_id,
            "phase": self.phase.value,
            "owner": self.owner.value,
            "points": [p.as_dict() for p in self.points],
            "start_norm": [self.start.x_norm, self.start.y_norm],
            "end_norm": [self.end.x_norm, self.end.y_norm],
            "delta_norm": [_r(v) for v in self.delta_norm],
            "path_length_norm": _r(self.path_length_norm),
            "duration_ms": self.duration_ms,
            "created_mono": _r(self.created_mono),
            "valid_until_mono": _r(self.valid_until_mono),
            "identity_key": list(self.identity_key),
            "reason": self.reason,
            "calibration": self.calibration,
            "expected_shift_norm": (
                None if self.expected_shift_norm is None
                else [_r(v) for v in self.expected_shift_norm]),
            "metadata": dict(self.metadata),
            "bounds": {"max_points": self.max_points,
                       "max_duration_ms": self.max_duration_ms,
                       "max_path_norm": self.max_path_norm},
        }


def _r(value: float | None, ndigits: int = 6) -> float | None:
    if value is None:
        return None
    return round(float(value), ndigits)


def densify(points: Iterable[tuple[float, float]], *,
            max_segment_norm: float = 0.12) -> tuple[TouchPoint, ...]:
    """Insert intermediate points so no segment exceeds ``max_segment_norm``."""
    raw = [(float(x), float(y)) for x, y in points]
    if not raw:
        return ()
    out = [raw[0]]
    for x, y in raw[1:]:
        px, py = out[-1]
        distance = math.hypot(x - px, y - py)
        steps = max(1, int(math.ceil(distance / max(1e-6, max_segment_norm))))
        for i in range(1, steps + 1):
            out.append((px + (x - px) * i / steps,
                        py + (y - py) * i / steps))
    return tuple(TouchPoint(x, y) for x, y in out)
