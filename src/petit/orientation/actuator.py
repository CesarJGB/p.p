"""Virtual drag actuator for P12 (offline only).

The existing E04.1 helper implements a *stationary* hold (``PULSE`` →
DOWN, local wait, UP).  It does not implement a DOWN/MOVE/UP trajectory, so P12
must not pretend the real actuator can rotate the camera.  This module defines
the declarative command/result contract and a virtual backend used by the
offline replay.

It is deliberately separate from :mod:`petit.actuator`:

* no device, ADB, scrcpy or ``app_process`` is touched;
* the virtual backend is the only backend enabled for orientation;
* a future E04 extension must provide the same guarantees (single owner,
  absolute deadline, cancellation, watchdog, STOP and safe release) before a
  real drag backend can be enabled.

A future real contract is documented in ``docs/p12-orientacion-camara.md``:
``DRAG <token> <id> <x0> <y0> <x1> <y1> <duration_ms> <expiry_uptime_ms>
<uncertainty_ms>`` with DOWN at ``(x0,y0)``, bounded MOVE samples, UP at
``(x1,y1)`` and the same ACCEPTED/DOWN/UP/CANCELLED/REJECT semantics.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Iterable, Protocol

from .types import DragCommand, DragExecutionResult, DragStatus


class DragActuator(Protocol):
    def execute(self, command: DragCommand, *, now_mono: float
                ) -> DragExecutionResult: ...

    def stop(self, *, reason: str = "stop") -> None: ...

    def health(self) -> dict: ...


@dataclass(frozen=True)
class VirtualDragConfig:
    #: Simulated background shift per unit finger displacement.  Provisional
    #: sign hypothesis; the controller must learn the real value.
    gain_x: float = -0.85
    gain_y: float = -0.85
    deadband_norm: float = 0.004
    saturation_norm: float = 0.30
    noise_norm: float = 0.0
    max_delta_norm: float = 0.30
    max_duration_ms: int = 800
    min_duration_ms: int = 30
    behavior: str = "normal"   # normal | no_effect | reject | expire | opposite
    latency_ms: float = 0.0

    def as_dict(self) -> dict:
        return {
            "gain_x": self.gain_x, "gain_y": self.gain_y,
            "deadband_norm": self.deadband_norm,
            "saturation_norm": self.saturation_norm,
            "noise_norm": self.noise_norm,
            "max_delta_norm": self.max_delta_norm,
            "max_duration_ms": self.max_duration_ms,
            "min_duration_ms": self.min_duration_ms,
            "behavior": self.behavior,
            "latency_ms": self.latency_ms,
            "calibration": "simulated_not_game_evidence",
        }


def validate_command(command: DragCommand, *, now_mono: float,
                     config: VirtualDragConfig | None = None) -> str | None:
    """Return a rejection reason, or ``None`` when the command is admissible."""
    cfg = config or VirtualDragConfig()
    if command.duration_ms < cfg.min_duration_ms:
        return "duration_too_short"
    if command.duration_ms > cfg.max_duration_ms:
        return "duration_too_long"
    if now_mono > command.valid_until_mono:
        return "expired"
    dx, dy = command.delta_norm
    if not (math.isfinite(dx) and math.isfinite(dy)):
        return "non_finite_delta"
    if math.hypot(dx, dy) > cfg.max_delta_norm:
        return "delta_too_large"
    for x, y in (command.origin_norm, command.end_norm):
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            return "outside_frame"
    if command.origin_norm == command.end_norm:
        return "zero_length"
    return None


class VirtualDragActuator:
    """Deterministic simulated drag backend.

    ``execute`` returns ``EXECUTED`` for an admissible command and reports the
    simulated scene shift for the replay plant.  That field is *simulation
    telemetry*; nothing in the controller reads it.
    """

    def __init__(self, config: VirtualDragConfig | None = None, *,
                 expected_identity: tuple[str, str, str] | None = None,
                 clock=time.monotonic) -> None:
        self.config = config or VirtualDragConfig()
        self.expected_identity = expected_identity
        self._clock = clock
        self._busy = False
        self._stopped = False
        self._stop_reason = ""
        self._last_shift = (0.0, 0.0)
        self.executions: list[dict] = []
        self.accepted = 0
        self.rejected = 0
        self.expired = 0

    def stop(self, *, reason: str = "stop") -> None:
        self._stopped = True
        self._stop_reason = reason

    def resume(self) -> None:
        self._stopped = False
        self._stop_reason = ""

    def health(self) -> dict:
        return {
            "backend": "virtual",
            "device_used": False,
            "stopped": self._stopped,
            "stop_reason": self._stop_reason,
            "busy": self._busy,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "expired": self.expired,
            "config": self.config.as_dict(),
            "supports": ["drag"],
            "movement_evidence": "none",
        }

    def _shift_for(self, command: DragCommand) -> tuple[float, float]:
        cfg = self.config
        dx, dy = command.delta_norm
        if cfg.behavior == "no_effect":
            return (0.0, 0.0)
        if abs(dx) <= cfg.deadband_norm:
            dx = 0.0
        if abs(dy) <= cfg.deadband_norm:
            dy = 0.0
        gx, gy = cfg.gain_x, cfg.gain_y
        if cfg.behavior == "opposite":
            gx, gy = -gx, -gy
        sx, sy = gx * dx, gy * dy
        if cfg.noise_norm > 0:
            # Deterministic pseudo-noise derived from the command id, so the
            # replay remains reproducible.
            seed = sum(ord(c) for c in command.command_id)
            sx += (((seed * 37) % 100) / 100.0 - 0.5) * 2 * cfg.noise_norm
            sy += (((seed * 53) % 100) / 100.0 - 0.5) * 2 * cfg.noise_norm
        sx = max(-cfg.saturation_norm, min(cfg.saturation_norm, sx))
        sy = max(-cfg.saturation_norm, min(cfg.saturation_norm, sy))
        return (sx, sy)

    def execute(self, command: DragCommand, *, now_mono: float
                ) -> DragExecutionResult:
        started = float(now_mono)
        if self._stopped:
            self.rejected += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.STOPPED,
                contact_state="up", started_mono=started,
                ended_mono=started, detail=self._stop_reason or "stopped")
            self.executions.append(result.as_dict())
            return result
        if self._busy:
            self.rejected += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.BUSY,
                contact_state="down", started_mono=started,
                ended_mono=started, detail="single owner violated")
            self.executions.append(result.as_dict())
            return result
        reason = validate_command(command, now_mono=started,
                                  config=self.config)
        if reason == "expired":
            self.expired += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.EXPIRED,
                contact_state="up", started_mono=started,
                ended_mono=started, detail="command deadline passed")
            self.executions.append(result.as_dict())
            return result
        if reason is not None:
            self.rejected += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.REJECTED,
                contact_state="up", started_mono=started,
                ended_mono=started, detail=reason)
            self.executions.append(result.as_dict())
            return result
        if (self.expected_identity is not None
                and command.identity_key != self.expected_identity):
            self.rejected += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.REJECTED,
                contact_state="up", started_mono=started,
                ended_mono=started, detail="identity_mismatch")
            self.executions.append(result.as_dict())
            return result
        if self.config.behavior == "reject":
            self.rejected += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.REJECTED,
                contact_state="up", started_mono=started,
                ended_mono=started, detail="configured_rejection")
            self.executions.append(result.as_dict())
            return result
        if self.config.behavior == "expire":
            self.expired += 1
            result = DragExecutionResult(
                command_id=command.command_id, status=DragStatus.EXPIRED,
                contact_state="up", started_mono=started,
                ended_mono=started, detail="configured_expiry")
            self.executions.append(result.as_dict())
            return result

        self._busy = True
        shift = self._shift_for(command)
        self._last_shift = shift
        # A synchronous virtual execution: DOWN -> bounded move -> UP.
        duration_s = command.duration_ms / 1000.0
        latency_s = max(0.0, self.config.latency_ms) / 1000.0
        ended = started + duration_s + latency_s
        self._busy = False
        self.accepted += 1
        result = DragExecutionResult(
            command_id=command.command_id, status=DragStatus.EXECUTED,
            delivery="virtual", contact_state="up",
            started_mono=started, ended_mono=ended,
            detail=("simulated DOWN/MOVE/UP; acceptance is not movement "
                    "evidence"),
            simulated_scene_shift_norm=shift)
        self.executions.append(result.as_dict())
        return result

    @property
    def last_shift(self) -> tuple[float, float]:
        return self._last_shift


class DragLog:
    """Append-only diagnostics for replay traces."""

    def __init__(self) -> None:
        self.entries: list[dict] = []

    def add(self, entry: dict) -> None:
        self.entries.append(dict(entry))

    def as_list(self) -> list[dict]:
        return list(self.entries)

    def extend(self, entries: Iterable[dict]) -> None:
        for entry in entries:
            self.add(entry)