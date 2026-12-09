"""Virtual plant and synthetic contracts for offline P14.1 validation.

This is explicitly a *simulation*.  It does not claim that Petit Planet moves
the landing indicator by any particular gain, sign or coupling.  Each scenario
is a mathematical hypothesis used to exercise the closed loop, cancellation,
stale frames and abstention.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from ..perception.types import (AimTarget, DetectionBatch, DetectionContext,
                                DetectorDescriptor, Evidence, FishClass,
                                FrameIdentity, FrameStatus, PerceptionResult,
                                Prediction, SelectionStatus, TrackState)
from ..trajectory import TouchTrajectory
from .types import ReticleObservation, ReticleState, ReticleType


class PlantBehavior(StrEnum):
    LINEAR = "linear"
    NONLINEAR = "nonlinear"
    UNKNOWN_GAIN = "unknown_gain"
    OPPOSITE = "opposite_sign"
    COUPLED = "coupled_axes"
    DELAY = "delayed"
    NO_EFFECT = "no_effect"
    SATURATING = "saturating"


@dataclass(frozen=True)
class PlantConfig:
    gain_x: float = 0.25
    gain_y: float = 0.25
    behavior: PlantBehavior = PlantBehavior.LINEAR
    saturation_norm: float = 0.06
    coupling_xy: float = 0.0
    coupling_yx: float = 0.0
    delay_s: float = 0.0
    deadband_finger_norm: float = 0.0
    fish_velocity_norm_s: tuple[float, float] = (0.0, 0.0)
    reticle_visible: bool = True
    noise_norm: float = 0.0
    calibration: str = "simulated_not_game_evidence"

    def as_dict(self) -> dict:
        return {
            "gain_x": self.gain_x, "gain_y": self.gain_y,
            "behavior": self.behavior.value,
            "saturation_norm": self.saturation_norm,
            "coupling_xy": self.coupling_xy,
            "coupling_yx": self.coupling_yx,
            "delay_s": self.delay_s,
            "deadband_finger_norm": self.deadband_finger_norm,
            "fish_velocity_norm_s": list(self.fish_velocity_norm_s),
            "reticle_visible": self.reticle_visible,
            "noise_norm": self.noise_norm,
            "calibration": self.calibration,
        }


@dataclass(frozen=True)
class PlantCommand:
    command_id: str
    apply_mono: float
    shift_norm: tuple[float, float]
    finger_norm: tuple[float, float]
    trajectory: TouchTrajectory | None = None


class VirtualAimPlant:
    """Deterministic plant for closed-loop replay.

    ``execute`` records a command and returns a virtual execution result with
    an explicit local end instant.  The shift is applied by ``step`` no earlier
    than that end (plus configured delay).  Acceptance is never movement.
    """

    def __init__(self, config: PlantConfig | None = None, *,
                 fish_position: tuple[float, float] = (0.58, 0.46),
                 reticle_position: tuple[float, float] = (0.75, 0.52),
                 state: ReticleState = ReticleState.SOLID) -> None:
        self.config = config or PlantConfig()
        self.fish_position = fish_position
        self.reticle_position = reticle_position
        self.reticle_state = state
        self.pending: list[PlantCommand] = []
        self.applied: list[dict] = []
        self.executions: list[dict] = []
        self.frames = 0
        self._last_step_mono: float | None = None
        self._busy = False
        self._t0 = 0.0

    def reset(self, *, fish_position: tuple[float, float] | None = None,
              reticle_position: tuple[float, float] | None = None) -> None:
        if fish_position is not None:
            self.fish_position = fish_position
        if reticle_position is not None:
            self.reticle_position = reticle_position
        self.pending.clear()
        self.applied.clear()
        self.executions.clear()
        self.frames = 0
        self._last_step_mono = None
        self._busy = False

    def execute(self, trajectory: TouchTrajectory, *, now_mono: float,
                duration_ms: int | None = None,
                latency_ms: float = 0.0) -> Any:
        from ..trajectory import TrajectoryStatus
        if self._busy:
            return _Execution(trajectory.action_id, TrajectoryStatus.BUSY,
                              now_mono, now_mono, None)
        self._busy = True
        duration_s = max(0.001,
                         (trajectory.duration_ms if duration_ms is None
                          else duration_ms) / 1000.0)
        ended = now_mono + duration_s + max(0.0, latency_ms) / 1000.0
        shift = self._shift(trajectory.delta_norm)
        self.pending.append(PlantCommand(
            command_id=trajectory.action_id, apply_mono=ended,
            shift_norm=shift, finger_norm=trajectory.delta_norm,
            trajectory=trajectory))
        self._busy = False
        self.executions.append({
            "command_id": trajectory.action_id,
            "status": "executed",
            "started_mono": now_mono, "ended_mono": ended,
            "shift_norm": list(shift),
            "simulated": True,
        })
        return _Execution(trajectory.action_id, TrajectoryStatus.COMPLETED,
                          now_mono, ended, shift)

    def cancel(self, command_id: str) -> bool:
        before = len(self.pending)
        self.pending = [c for c in self.pending if c.command_id != command_id]
        return len(self.pending) != before

    def step(self, now_mono: float, *, dt: float | None = None) -> None:
        if dt is None:
            dt = (0.0 if self._last_step_mono is None
                  else max(0.0, now_mono - self._last_step_mono))
        self._last_step_mono = now_mono
        vx, vy = self.config.fish_velocity_norm_s
        self.fish_position = (max(0.0, min(1.0, self.fish_position[0] + vx * dt)),
                              max(0.0, min(1.0, self.fish_position[1] + vy * dt)))
        due = [c for c in self.pending if c.apply_mono <= now_mono]
        self.pending = [c for c in self.pending if c.apply_mono > now_mono]
        for command in due:
            self.reticle_position = (
                max(0.0, min(1.0, self.reticle_position[0]
                             + command.shift_norm[0])),
                max(0.0, min(1.0, self.reticle_position[1]
                             + command.shift_norm[1])))
            self.applied.append({
                "command_id": command.command_id,
                "applied_mono": now_mono,
                "shift_norm": list(command.shift_norm),
                "reticle_norm": list(self.reticle_position),
            })
        self.frames += 1

    def _shift(self, finger: tuple[float, float]) -> tuple[float, float]:
        cfg = self.config
        gx, gy = cfg.gain_x, cfg.gain_y
        if cfg.behavior is PlantBehavior.OPPOSITE:
            gx, gy = -gx, -gy
        dx, dy = finger
        if abs(dx) < cfg.deadband_finger_norm:
            dx = 0.0
        if abs(dy) < cfg.deadband_finger_norm:
            dy = 0.0
        sx = gx * dx
        sy = gy * dy
        if cfg.behavior is PlantBehavior.COUPLED:
            sx, sy = (gx * dx + cfg.coupling_xy * gy * dy,
                      gy * dy + cfg.coupling_yx * gx * dx)
        if cfg.behavior in (PlantBehavior.NONLINEAR,
                            PlantBehavior.SATURATING):
            cap = max(1e-6, cfg.saturation_norm)
            sx = cap * math.tanh(sx / cap)
            sy = cap * math.tanh(sy / cap)
        if cfg.behavior is PlantBehavior.NO_EFFECT:
            sx = sy = 0.0
        sx = max(-cfg.saturation_norm, min(cfg.saturation_norm, sx))
        sy = max(-cfg.saturation_norm, min(cfg.saturation_norm, sy))
        if cfg.noise_norm > 0:
            sx += cfg.noise_norm * 0.5
            sy -= cfg.noise_norm * 0.5
        return (sx, sy)

    def observation(self, identity: FrameIdentity, *, now_mono: float,
                    target_jitter: tuple[float, float] = (0.0, 0.0),
                    fish_confidence: float = 0.88,
                    reticle_confidence: float = 0.82,
                    reticle_state: ReticleState | None = None,
                    reticle_uncertainty: float = 0.012,
                    capture_source: str = "simulation_clock"
                    ) -> tuple[PerceptionResult, ReticleObservation]:
        fx = max(0.0, min(1.0, self.fish_position[0] + target_jitter[0]))
        fy = max(0.0, min(1.0, self.fish_position[1] + target_jitter[1]))
        target = synthetic_target(identity, (fx, fy),
                                  confidence=fish_confidence,
                                  velocity=self.config.fish_velocity_norm_s)
        result = synthetic_perception(identity, target)
        state = self.reticle_state if reticle_state is None else reticle_state
        visible = bool(self.config.reticle_visible)
        er, ey = identity.decode_mono, identity.decode_mono
        obs = ReticleObservation(
            frame=identity, detected=visible,
            state=(state if visible else ReticleState.UNKNOWN),
            reticle_type=(ReticleType.CAST_LANDING if visible
                          else ReticleType.UNKNOWN),
            position_norm=((self.reticle_position if visible else None)),
            center_norm=(self.reticle_position if visible else None),
            bbox_norm=((max(0.0, self.reticle_position[0] - 0.045),
                        max(0.0, self.reticle_position[1] - 0.030),
                        min(1.0, self.reticle_position[0] + 0.045),
                        min(1.0, self.reticle_position[1] + 0.030))
                       if visible else None),
            confidence=(reticle_confidence if visible else 0.0),
            uncertainty_norm=(reticle_uncertainty if visible else 1.0),
            observation_mono=er,
            valid_until_mono=er + 0.35,
            provenance=("synthetic_reticle", "simulation") if visible else (),
            rejection_reasons=() if visible else ("simulated_reticle_loss",),
            candidate_count=(1 if visible else 0),
            track_id="sim-ret-1" if visible else None,
            tracked=visible, state_confidence=(0.9 if visible else 0.0),
            geometry_score=(0.8 if visible else 0.0))
        return result, obs

    def synthetic_execution(self, command_id: str, *, started: float,
                            ended: float) -> "_Execution":
        return _Execution(command_id, None, started, ended, None)


@dataclass(frozen=True)
class _Execution:
    command_id: str
    status: Any
    started_mono: float
    ended_mono: float
    simulated_scene_shift_norm: tuple[float, float] | None
    contact_state: str = "up"
    delivery: str = "virtual"

    @property
    def ok(self) -> bool:
        return str(getattr(self.status, "value", self.status)) in (
            "completed", "executed")


def synthetic_target(identity: FrameIdentity,
                     position: tuple[float, float], *,
                     confidence: float = 0.88,
                     velocity: tuple[float, float] = (0.0, 0.0),
                     bbox: tuple[float, float, float, float] | None = None,
                     target_id: str = "trk-sim-1") -> AimTarget:
    if bbox is None:
        bbox = (position[0] - 0.035, position[1] - 0.025,
                position[0] + 0.035, position[1] + 0.025)
    horizon = 0.25
    pred = (position[0] + velocity[0] * horizon,
            position[1] + velocity[1] * horizon)
    return AimTarget(
        target_id=target_id, fish_class=FishClass.FISH, frame=identity,
        position_norm=position, bbox_norm=bbox, confidence=confidence,
        track_confidence=confidence, track_state=TrackState.CONFIRMED,
        track_age_s=1.0, observation_age_s=0.0,
        prediction=Prediction(center_norm=pred, horizon_s=horizon,
                              uncertainty_norm=0.012),
        velocity_norm_s=velocity, uncertainty_norm=0.012,
        status=SelectionStatus.SELECTED, reason="synthetic_selected",
        selection_reason="simulation", valid_until_mono=identity.decode_mono + 1.0,
        evidence=Evidence.OBSERVED)


def synthetic_perception(identity: FrameIdentity,
                         target: AimTarget) -> PerceptionResult:
    batch = DetectionBatch(
        frame=identity, detections=(), rejected=(),
        descriptor=DetectorDescriptor(detector_id="synthetic"),
        status=FrameStatus.OK, raw_count=0,
        context=DetectionContext(source="synthetic"))
    return PerceptionResult(
        frame=identity, frame_status=FrameStatus.OK, batch=batch,
        tracks=(), target=target, selection_status=SelectionStatus.SELECTED,
        selection_reason="synthetic_selected", abstain_reason=None,
        live=False, actionable=True,
        diagnostics={"simulation": True, "calibration":
                     "simulated_not_game_evidence"})


def frame(frame_id: str, seq: int, t: float, *,
          capture_mono: float | None = None,
          capture_source: str = "simulation_clock",
          session: str = "sim-s", geometry: str = "1024x640",
          epoch: str = "sim-e") -> FrameIdentity:
    return FrameIdentity(
        frame_id=frame_id, seq=seq, session_id=session,
        geometry_id=geometry, epoch_id=epoch, decode_mono=t,
        width=1024, height=640, time_valid=True, geometry_valid=True,
        stream_state="live", temporal_provenance="replay_clock",
        replay=True,
        capture_mono=(t if capture_mono is None else capture_mono),
        capture_time_source=capture_source)
