"""Virtual joystick / touch-trajectory construction for fine aiming.

The game exposes several different touch meanings.  They are *not*
interchangeable and this module keeps them separate:

``camera_drag``
    A drag on the world/camera area (used by P12 to rotate the camera).
``character_move``
    The left virtual joystick moves the avatar, not the landing indicator.
``aim_indicator_drag``
    While the cast control is held, the action button becomes a stick and a
    drag displaces the projected landing indicator (Android evidence: the
    indicator moves but saturates, roughly 0.2 px/px horizontally in the
    earlier measurements).
``stationary``
    A contact intended to hold a control without displacement.

No absolute screen coordinate is scattered through the code: every geometry is
a normalised config value, and a trajectory is only a proposal.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..perception.types import _r
from ..trajectory import (TouchPoint, TouchPhase, TouchTrajectory, TouchOwner,
                          densify)


class JoystickMode(StrEnum):
    CAMERA_DRAG = "camera_drag"
    CHARACTER_MOVE = "character_move"
    AIM_INDICATOR = "aim_indicator_drag"
    STATIONARY = "stationary"


class TrajectoryStrategy(StrEnum):
    LINEAR = "linear"
    EASE_OUT = "ease_out"
    TWO_PHASE = "two_phase_hold"
    MICRO_STEP = "micro_step"


@dataclass(frozen=True)
class JoystickConfig:
    #: Action button / cast stick centre (normalised).  Provisional; measured
    #: on the 1024x640 reference layout.
    aim_origin_norm: tuple[float, float] = (0.874, 0.766)
    aim_radius_norm: float = 0.105
    aim_active_zone_norm: tuple[float, float, float, float] = (
        0.72, 0.52, 0.99, 0.95)
    #: Left virtual joystick centre/radius (character movement).
    move_origin_norm: tuple[float, float] = (0.215, 0.780)
    move_radius_norm: float = 0.120
    move_active_zone_norm: tuple[float, float, float, float] = (
        0.06, 0.60, 0.40, 0.96)
    #: Camera drag area used by P12 (provisional central zone).
    camera_origin_norm: tuple[float, float] = (0.55, 0.44)
    camera_radius_norm: float = 0.160
    camera_active_zone_norm: tuple[float, float, float, float] = (
        0.30, 0.24, 0.78, 0.68)
    deadzone_norm: float = 0.008
    default_duration_ms: int = 260
    min_duration_ms: int = 80
    max_duration_ms: int = 700
    max_points: int = 12
    max_path_norm: float = 0.35
    calibration: str = "provisional"

    def origin_for(self, mode: JoystickMode) -> tuple[float, float]:
        return {
            JoystickMode.AIM_INDICATOR: self.aim_origin_norm,
            JoystickMode.CHARACTER_MOVE: self.move_origin_norm,
            JoystickMode.CAMERA_DRAG: self.camera_origin_norm,
            JoystickMode.STATIONARY: self.aim_origin_norm,
        }[mode]

    def radius_for(self, mode: JoystickMode) -> float:
        return {
            JoystickMode.AIM_INDICATOR: self.aim_radius_norm,
            JoystickMode.CHARACTER_MOVE: self.move_radius_norm,
            JoystickMode.CAMERA_DRAG: self.camera_radius_norm,
            JoystickMode.STATIONARY: 0.0,
        }[mode]

    def zone_for(self, mode: JoystickMode) -> tuple[float, float, float, float]:
        return {
            JoystickMode.AIM_INDICATOR: self.aim_active_zone_norm,
            JoystickMode.CHARACTER_MOVE: self.move_active_zone_norm,
            JoystickMode.CAMERA_DRAG: self.camera_active_zone_norm,
            JoystickMode.STATIONARY: self.aim_active_zone_norm,
        }[mode]

    def as_dict(self) -> dict:
        return {
            "aim_origin_norm": list(self.aim_origin_norm),
            "aim_radius_norm": self.aim_radius_norm,
            "aim_active_zone_norm": list(self.aim_active_zone_norm),
            "move_origin_norm": list(self.move_origin_norm),
            "move_radius_norm": self.move_radius_norm,
            "move_active_zone_norm": list(self.move_active_zone_norm),
            "camera_origin_norm": list(self.camera_origin_norm),
            "camera_radius_norm": self.camera_radius_norm,
            "camera_active_zone_norm": list(self.camera_active_zone_norm),
            "deadzone_norm": self.deadzone_norm,
            "default_duration_ms": self.default_duration_ms,
            "max_points": self.max_points,
            "calibration": self.calibration,
            "provisional": ("all origins/radii", "gain per mode",
                            "saturation", "hold strategy"),
        }


@dataclass(frozen=True)
class JoystickInput:
    """Declarative joystick displacement before it becomes a trajectory."""

    mode: JoystickMode
    direction_norm: tuple[float, float]
    intensity: float
    duration_ms: int
    strategy: TrajectoryStrategy = TrajectoryStrategy.TWO_PHASE
    hold_fraction: float = 0.45
    reason: str = ""

    @property
    def magnitude_norm(self) -> float:
        return max(0.0, min(1.0, self.intensity))

    def as_dict(self) -> dict:
        return {
            "mode": self.mode.value,
            "direction_norm": [_r(v) for v in self.direction_norm],
            "intensity": _r(self.intensity, 4),
            "duration_ms": self.duration_ms,
            "strategy": self.strategy.value,
            "hold_fraction": _r(self.hold_fraction, 4),
            "reason": self.reason,
        }


def build_trajectory(inp: JoystickInput, *, config: JoystickConfig,
                     action_id: str, created_mono: float,
                     valid_until_mono: float, session_id: str,
                     geometry_id: str, epoch_id: str,
                     owner: TouchOwner = TouchOwner.AIM,
                     expected_shift_norm: tuple[float, float] | None = None,
                     metadata: dict[str, Any] | None = None
                     ) -> TouchTrajectory:
    origin = config.origin_for(inp.mode)
    radius = config.radius_for(inp.mode)
    dx, dy = inp.direction_norm
    norm = math.hypot(dx, dy)
    if norm <= 1e-12:
        dx, dy = 0.0, 0.0
    else:
        dx, dy = dx / norm, dy / norm
    magnitude = max(0.0, min(1.0, inp.intensity)) * radius
    if magnitude <= config.deadzone_norm:
        magnitude = 0.0
    end = (max(0.0, min(1.0, origin[0] + dx * magnitude)),
           max(0.0, min(1.0, origin[1] + dy * magnitude)))
    duration = int(max(config.min_duration_ms,
                       min(config.max_duration_ms, inp.duration_ms)))
    phase = {
        JoystickMode.AIM_INDICATOR: TouchPhase.AIM_INDICATOR_DRAG,
        JoystickMode.CAMERA_DRAG: TouchPhase.CAMERA_DRAG,
        JoystickMode.CHARACTER_MOVE: TouchPhase.CHARACTER_MOVE,
        JoystickMode.STATIONARY: TouchPhase.STATIONARY,
    }[inp.mode]

    raw: list[tuple[float, float]] = [origin]
    if inp.mode is JoystickMode.STATIONARY or magnitude <= 1e-9:
        raw.append(origin)
    elif inp.strategy is TrajectoryStrategy.LINEAR:
        midpoint = midpoint_path(origin, end, config.max_points - 1)
        raw.extend(midpoint[1:])
    elif inp.strategy is TrajectoryStrategy.EASE_OUT:
        steps = max(3, min(config.max_points, 6))
        hold = max(0.0, min(0.8, inp.hold_fraction))
        move_steps = max(2, int(round(steps * (1.0 - hold))))
        for i in range(1, move_steps + 1):
            t = 1.0 - (1.0 - i / move_steps) ** 2
            raw.append((origin[0] + (end[0] - origin[0]) * t,
                        origin[1] + (end[1] - origin[1]) * t))
        raw.append(end)
    elif inp.strategy is TrajectoryStrategy.MICRO_STEP:
        steps = max(3, min(config.max_points - 1, 5))
        for i in range(1, steps + 1):
            t = i / steps
            raw.append((origin[0] + (end[0] - origin[0]) * t,
                        origin[1] + (end[1] - origin[1]) * t))
        raw.append(end)
    else:  # TWO_PHASE
        hold = max(0.0, min(0.8, inp.hold_fraction))
        move_steps = max(2, int(round((config.max_points - 2) * (1.0 - hold))))
        for i in range(1, move_steps + 1):
            t = i / move_steps
            raw.append((origin[0] + (end[0] - origin[0]) * t,
                        origin[1] + (end[1] - origin[1]) * t))
        raw.append(end)  # explicit dwell point
    points = densify(raw, max_segment_norm=0.09)
    if len(points) > config.max_points:
        # Keep the start, evenly sample the interior, always keep the end.
        idx = [0]
        step = (len(points) - 2) / max(1, config.max_points - 2)
        for k in range(1, config.max_points - 1):
            idx.append(min(len(points) - 2, int(round(k * step))))
        idx.append(len(points) - 1)
        points = tuple(points[i] for i in sorted(set(idx)))
    return TouchTrajectory(
        action_id=action_id, phase=phase, points=points,
        duration_ms=duration, created_mono=created_mono,
        valid_until_mono=valid_until_mono,
        session_id=session_id, geometry_id=geometry_id, epoch_id=epoch_id,
        owner=owner, reason=inp.reason or inp.strategy.value,
        expected_shift_norm=expected_shift_norm,
        metadata={"joystick": inp.as_dict(),
                  "origin_norm": list(origin),
                  "radius_norm": radius,
                  "calibration": config.calibration,
                  **(metadata or {})},
        max_points=max(config.max_points, 4),
        max_duration_ms=max(config.max_duration_ms, 200),
        max_path_norm=config.max_path_norm)


def midpoint_path(start: tuple[float, float], end: tuple[float, float],
                  segments: int) -> list[tuple[float, float]]:
    segments = max(1, int(segments))
    return [(start[0] + (end[0] - start[0]) * i / segments,
             start[1] + (end[1] - start[1]) * i / segments)
            for i in range(segments + 1)]


def trajectory_from_error(error_norm: tuple[float, float], *,
                          config: JoystickConfig, action_id: str,
                          created_mono: float, valid_until_mono: float,
                          session_id: str, geometry_id: str, epoch_id: str,
                          gain: tuple[float, float] = (1.0, 1.0),
                          duration_ms: int | None = None,
                          max_step_norm: float | None = None,
                          strategy: TrajectoryStrategy = TrajectoryStrategy.TWO_PHASE,
                          owner: TouchOwner = TouchOwner.AIM) -> TouchTrajectory:
    """Build an indicator drag that opposes ``error_norm``.

    ``error_norm`` is ``reticle - aim_point``.  The finger must move in the
    opposite direction.  ``gain`` maps finger displacement to indicator
    displacement; provisional until measured.
    """
    gx = gain[0] if abs(gain[0]) >= 1e-6 else 1.0
    gy = gain[1] if abs(gain[1]) >= 1e-6 else 1.0
    finger = (-error_norm[0] / gx, -error_norm[1] / gy)
    mag = math.hypot(*finger)
    limit = (config.aim_radius_norm if max_step_norm is None
             else max_step_norm)
    if mag > limit and mag > 1e-9:
        finger = (finger[0] * limit / mag, finger[1] * limit / mag)
        mag = limit
    direction = (finger[0] / mag, finger[1] / mag) if mag > 1e-9 else (0.0, 0.0)
    radius = config.aim_radius_norm or 1.0
    inp = JoystickInput(
        mode=JoystickMode.AIM_INDICATOR, direction_norm=direction,
        intensity=min(1.0, mag / radius),
        duration_ms=(config.default_duration_ms if duration_ms is None
                     else duration_ms),
        strategy=strategy, reason="aim_error_correction")
    return build_trajectory(
        inp, config=config, action_id=action_id, created_mono=created_mono,
        valid_until_mono=valid_until_mono, session_id=session_id,
        geometry_id=geometry_id, epoch_id=epoch_id, owner=owner,
        expected_shift_norm=(-finger[0] * gx, -finger[1] * gy),
        metadata={"gain": list(gain), "error_norm": list(error_norm)})
