"""Semi-automatic fishing session for Petit Planet on Android (P01).

Design contract
---------------
The player positions, aims and **casts manually** on the tablet.  From the
moment the cast is released this module owns the loop:

    IDLE --(user casts)--> CASTING --> WAIT_BITE --> REEL --> RESULT --> IDLE

It is deliberately independent from fish detection, coastal patrol and aiming
(those belong to P02).  The only inputs are the scrcpy video stream, the
Android touch socket and a few visual signals ported from MaaPetit:

  * idle/active HUD  : cream tool badge (MaaPetit: `Tab` badge)
  * bobber           : round orange float surrounded by water
  * bite             : golden hook icon, multi-scale TM_CCOEFF_NORMED
  * tension          : red-line segment (MaaPetit `detect_red_line`)
  * catch            : idle HUD back + left-side gain toast

Latency handling
----------------
The link is ~207 ms RTT (Tailscale) with 1024x640 @ 12 fps, median frame gap
124 ms.  Decisions are therefore taken only on *new* frame sequences, and all
holds have a hard wall-clock cap (`heartbeat`) so a stale or lost frame can
never keep the reel pressed into the 0.80 s line-snap window.  A red-line
release is 70 ms and a heartbeat release is 80 ms; both are longer than the
45 ms PC value because the touch events are delivered over TCP/ADB with
jitter.  See docs/05-p01-semiautomatico.md for the measurements.

Safety
------
* Every exit path releases the touch (`finally`).
* STOP file / Ctrl-C stops immediately and releases.
* Unknown or blocked states abort instead of tapping blindly.
* Runs are recorded to artifacts/fishing/<timestamp>/ (JSONL + event frames).
"""
from __future__ import annotations

import collections
import re
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Callable

import numpy as np

from .actuator import (ContactState, ExecutionResult, ExecutionStatus,
                       ScrcpyActuator, TouchActuator)
from .android_vision import ACTION_BTN, AndroidFishingVision, BiteHit, TOOL_BTN
from .observable import (ActionDeclaration, ActionGate, ActionKind,
                        AttemptLedger, AttemptOutcome, FrameRef, Observation,
                        ObservableWorld, ResultEvidence, WorldState,
                        classify_result)
from .recovery import (RecoveryConfig, RecoveryOutcome, RecoveryPhase,
                       RecoveryPolicy, RecoveryResult, RecoverySample,
                       run_recovery)
from .recording import (PRIORITY_OPTIONAL, PRIORITY_RED, PRIORITY_TERMINAL,
                        AsyncConsole, RunRecorder)
from .scrcpy import ScrcpyClient
from .state_vision import StateVision
from .video import CaptureUnavailable, FramePacket, PTS_VERIFIED

REPO = Path(__file__).resolve().parents[2]
DEFAULT_STOP = REPO / "artifacts" / "STOP"
DEFAULT_RUNS = REPO / "artifacts" / "fishing"

# --- Provisional compatibility envelope (NOT game rules) ------------------
# These historical values keep the live mechanism inside the same envelope
# while E05/E06 calibrate the real bite/tension windows.  They are read into
# RecoveryConfig as provisional limits; they are not definitive game rules.
INITIAL_LIFT_HOLD_S = 1.10      # provisional hookset envelope, not calibrated
RED_HOLD_S = 0.14               # provisional tension-release envelope
RED_RELEASE_S = 0.070           # provisional safe gap (E04 uses HEARTBEAT_RELEASE_S)
HEARTBEAT_HOLD_S = 0.45         # provisional reel segment, not a rule
HEARTBEAT_RELEASE_S = 0.080
RED_ENTRY_MIN_HOLD_S = 0.08
RED_EVENT_DEBOUNCE_S = 0.35
REEL_TIMEOUT_S = 45.0
BITE_TIMEOUT_S = 30.0
IDLE_CONFIRM_FRAMES = 2
CAST_LANDING_TIMEOUT_S = 8.0
STREAM_LOST_S = 3.0
#: E03 result window: observations after the minigame disappears.  It never
#: creates a catch; it only bounds how long the terminal may wait for evidence.
RESULT_WINDOW_S = 6.0
#: Hard cap on an action declaration.  The reel policy still owns its holds;
#: this is only the authorization window between observation and injection.
ACTION_DEADLINE_S = 0.60


def snapshot_is_opaque(snapshot) -> bool:
    """A snapshot is opaque when no autonomous action may be based on it."""
    return (snapshot is None
            or snapshot.state in (WorldState.UNKNOWN, WorldState.TRANSITION,
                                  WorldState.BLOCKED)
            or not snapshot.actionable)


class Phase(StrEnum):
    PREFLIGHT = "preflight"
    IDLE = "idle"
    CASTING = "casting"          # user is aiming / cast in flight
    WAIT_BITE = "wait_bite"
    REEL = "reel"
    RESULT = "result"
    SAFE = "safe"
    ABORT = "abort"


@dataclass
class ReelResult:
    outcome: str                  # caught | timeout | stopped | stream_lost
    red_events: int = 0
    frames: int = 0
    elapsed_s: float = 0.0
    max_hold_s: float = 0.0
    holds: int = 0
    releases: int = 0
    blind_releases: int = 0
    final_idle: bool = False
    toast_score: float = 0.0
    notes: list[str] = field(default_factory=list)
    recovery: dict | None = None


# --------------------------------------------------------------------------
# Telemetry
# --------------------------------------------------------------------------
class LatencyTracker:
    """Separate receive, decode and consumption statistics.

    E01 removed the old ``arrival - PTS`` offset: it mixed the host wall clock
    with the Android MediaCodec clock and could not prove that a PTS belonged
    to the image being measured.  The new tracker uses only fields from the
    immutable :class:`petit.video.FramePacket`:

    * ``recv_gaps_ms``: complete-packet receipt intervals (monotonic VPS).
    * ``decode_gaps_ms``: intervals between decoder outputs (monotonic VPS).
    * ``consume_gaps_ms``: intervals between consumer reads (monotonic VPS).
    * ``pts_gaps_ms``: original PTS deltas, relative stream arithmetic only.
    * ``recv_to_decode_ms``: decoder queueing delay.
    * ``decode_to_consume_ms``: relative frame age at consumption.

    ``gap_ms_*`` and ``age_above_best_ms_*`` are kept as compatibility aliases
    for the old summary keys; they now mean consume gaps and decode-to-consume
    age respectively.
    """

    def __init__(self, window: int = 180) -> None:
        self.recv_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.decode_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.consume_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.pts_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.recv_to_decode_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.decode_to_consume_ms: collections.deque[float] = collections.deque(maxlen=window)
        self._last_recv: float | None = None
        self._last_decode: float | None = None
        self._last_consume: float | None = None
        self._last_pts: int | None = None
        self.frames = 0
        self.pts_verified = 0
        self.pts_missing = 0
        self.pts_ambiguous = 0
        self.pts_unmapped = 0
        self.stream_gap_count = 0
        self.stream_gap_max_ms = 0.0

    def observe(self, packet: FramePacket) -> None:
        self.frames += 1
        recv = packet.recv_mono
        if recv is not None:
            if self._last_recv is not None:
                gap = max(0.0, recv - self._last_recv) * 1000.0
                self.recv_gaps_ms.append(gap)
                if gap > 500.0:
                    self.stream_gap_count += 1
                    self.stream_gap_max_ms = max(self.stream_gap_max_ms, gap)
            self._last_recv = recv
        if self._last_decode is not None:
            self.decode_gaps_ms.append(
                max(0.0, packet.decode_mono - self._last_decode) * 1000.0)
        self._last_decode = packet.decode_mono
        if packet.consume_mono is not None:
            if self._last_consume is not None:
                self.consume_gaps_ms.append(
                    max(0.0, packet.consume_mono - self._last_consume) * 1000.0)
            self._last_consume = packet.consume_mono
            self.decode_to_consume_ms.append(
                max(0.0, packet.consume_mono - packet.decode_mono) * 1000.0)
        if recv is not None:
            self.recv_to_decode_ms.append(
                max(0.0, packet.decode_mono - recv) * 1000.0)
        if packet.pts_us is not None:
            if self._last_pts is not None and packet.pts_us >= self._last_pts:
                self.pts_gaps_ms.append((packet.pts_us - self._last_pts) / 1000.0)
            self._last_pts = packet.pts_us
        if packet.pts_identity == PTS_VERIFIED:
            self.pts_verified += 1
        elif packet.pts_identity == "ambiguous":
            self.pts_ambiguous += 1
        elif packet.pts_identity == "unmapped":
            self.pts_unmapped += 1
        else:
            self.pts_missing += 1

    @staticmethod
    def _summary(values: collections.deque[float]) -> dict:
        if not values:
            return {"n": 0, "p50": None, "p90": None, "max": None}
        arr = np.asarray(values, dtype=np.float64)
        return {
            "n": int(arr.size),
            "p50": round(float(np.percentile(arr, 50)), 1),
            "p90": round(float(np.percentile(arr, 90)), 1),
            "max": round(float(arr.max()), 1),
        }

    def stats(self) -> dict:
        recv = self._summary(self.recv_gaps_ms)
        decode = self._summary(self.decode_gaps_ms)
        consume = self._summary(self.consume_gaps_ms)
        pts = self._summary(self.pts_gaps_ms)
        r2d = self._summary(self.recv_to_decode_ms)
        d2c = self._summary(self.decode_to_consume_ms)
        total = (self.pts_verified + self.pts_missing
                 + self.pts_ambiguous + self.pts_unmapped)
        return {
            "frames": self.frames,
            # Compatibility keys: old consumers printed these.
            "gap_ms_p50": consume["p50"],
            "gap_ms_p90": consume["p90"],
            "gap_ms_max": consume["max"],
            "age_above_best_ms_p50": d2c["p50"],
            "age_above_best_ms_p90": d2c["p90"],
            # E01 instrumentation.
            "recv_gap_ms": recv,
            "decode_gap_ms": decode,
            "consume_gap_ms": consume,
            "pts_gap_ms": pts,
            "recv_to_decode_ms": r2d,
            "decode_to_consume_ms": d2c,
            "stream_gap_count": self.stream_gap_count,
            "stream_gap_max_ms": round(self.stream_gap_max_ms, 1),
            "pts_identity": {
                "verified": self.pts_verified,
                "missing": self.pts_missing,
                "ambiguous": self.pts_ambiguous,
                "unmapped": self.pts_unmapped,
                "total": total,
                "fraction_verified": (None if not total
                                      else round(self.pts_verified / total, 4)),
            },
            "pts_resolution_us": 1,
            "temporal_uncertainty": (
                "no frames" if not total else
                "PTS identity verified per frame; monotonic VPS intervals; "
                "1 us PTS quantization; absolute device age not measured"
                if self.pts_verified == total else
                "unknown PTS identity present; relative age is unknown"
            ),
            "clock_domain": {
                "intervals": "host CLOCK_MONOTONIC",
                "pts": "Android MediaCodec microseconds (relative per epoch)",
                "absolute_age": "not measured",
            },
        }


# --------------------------------------------------------------------------
# Session
# --------------------------------------------------------------------------
class SemiAutoFisher:
    def __init__(self, client: ScrcpyClient, *,
                 run_dir: Path,
                 mode: str = "manual",
                 stop_file: Path = DEFAULT_STOP,
                 cast_hold_s: float = 0.45,
                 bite_timeout_s: float = BITE_TIMEOUT_S,
                 reel_timeout_s: float = REEL_TIMEOUT_S,
                 idle_threshold: float = 0.20,
                 record_frames: bool = True,
                 log: Callable[[str], None] | None = None,
                 recorder: RunRecorder | None = None,
                 vision: AndroidFishingVision | None = None,
                 actuator: TouchActuator | None = None,
                 recovery_config: RecoveryConfig | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        assert mode in ("manual", "auto")
        self.client = client
        self.mode = mode
        self.stop_file = Path(stop_file)
        self.cast_hold_s = float(cast_hold_s)
        self.bite_timeout_s = float(bite_timeout_s)
        self.reel_timeout_s = float(reel_timeout_s)
        self._clock = clock

        self.vision = (vision if vision is not None
                       else AndroidFishingVision(log=lambda *_a, **_k: None))
        self.idle_threshold = float(idle_threshold)
        # The recorder owns all JSONL/overlay/JPEG/disk work in a writer
        # thread.  ``run_dir`` is ignored when an explicit recorder is passed
        # (used by the offline V02 harness).
        self.rec = (recorder if recorder is not None else RunRecorder(
            run_dir, frames=record_frames,
            clock=clock, perf_clock=time.monotonic))
        self.outdir = Path(run_dir)
        self.lat = LatencyTracker()
        # E03: one observable world, one action gate, one attempt ledger.
        self.world = ObservableWorld()
        self.action_gate = ActionGate(self.world.config)
        self.ledger = AttemptLedger()
        self.state_vision = StateVision()
        self._current_attempt = None
        self._last_world = self.world.snapshot
        self._last_world_state = self._last_world.state
        self._last_signals = None
        self._last_signal_metrics = None
        self._last_action_decision = None
        self._casts = 0
        self._bites = 0
        self._idle_returns = 0
        self._aborts = 0
        self._world_log_mono = 0.0
        self._owns_console = log is None
        self.log = log if log is not None else AsyncConsole()

        self._phase = Phase.PREFLIGHT
        self.actuator = actuator
        self.recovery_config = recovery_config
        self._owns_actuator = False
        self._actuator_open = False
        self._down_action_id: str | None = None
        self._touch_seq = 0
        self._last_sample_seq = -1
        self._policy: RecoveryPolicy | None = None
        self._down = False
        self._down_at = 0.0
        self._down_xy: tuple[float, float] | None = None
        self._last_pkt: FramePacket | None = None
        self._last_seq = -1
        self._touch_events = 0
        self._started_at = time.time()
        self._abort = False

        self.summary: dict = {
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "mode": mode,
            "capture": None,
            "attempts": [],
            "totals": {"attempts": 0, "casts": 0, "bites": 0,
                       "catches": 0, "idle_returns": 0, "aborts": 0,
                       "terminals": 0, "escapes": 0, "line_breaks": 0,
                       "no_bite": 0, "cancelled": 0, "indeterminate": 0,
                       "duplicate_terminals": 0},
            "latency": {},
            "actuator": None,
            "recovery": None,
        }

    def request_stop(self) -> None:
        """Ask the session to stop at the next poll (Ctrl-C safe path)."""
        self._abort = True

    # ------------------------------------------------------------- helpers
    @property
    def phase(self) -> Phase:
        return self._phase

    def _set_phase(self, phase: Phase, *, note: str = "") -> None:
        if phase == self._phase:
            return
        self._phase = phase
        self.log(f"[estado] {phase.value}" + (f" — {note}" if note else ""))
        self.rec.log("phase", state=phase.value, data={"note": note})

    def _stop_requested(self) -> bool:
        return self._abort or self.stop_file.exists()

    # --------------------------------------------------- E03 world/action
    def _observe(self, pkt: FramePacket | None, *, note: str = "",
                 include_bobber: bool | None = None,
                 include_red: bool | None = None):
        """Reduce one frame to the single observable world state."""
        if pkt is None:
            return self.world.snapshot
        if include_bobber is None:
            include_bobber = self._phase not in (Phase.REEL, Phase.RESULT)
        if include_red is None:
            include_red = self._phase == Phase.REEL
        try:
            signals, metrics = self.state_vision.signals(
                pkt.img, include_bobber=include_bobber,
                include_red=include_red)
        except Exception as exc:  # a broken adapter must not grant a state
            self.rec.log("error", data={"error": "state_vision", "detail": str(exc)},
                         seq=getattr(pkt, "seq", None))
            self._last_signals = None
            self._last_signal_metrics = None
            return self.world.mark_unknown("state_vision_error")
        snap = self.world.observe(Observation(
            frame=FrameRef.from_packet(pkt), signals=signals,
            observed_mono=self._clock(),
            stream_state=str(getattr(pkt, "stream_state", "live"))))
        self._last_world = snap
        self._last_signals = signals
        self._last_signal_metrics = metrics
        now = self._clock()
        if (snap.state != self._last_world_state
                or now - self._world_log_mono >= 2.0):
            self._last_world_state = snap.state
            self._world_log_mono = now
            self.rec.log("world_state", state=snap.state.value,
                         data={"world": snap.as_dict(),
                               "signals": signals.as_dict(),
                               "metrics": metrics.as_dict(),
                               "note": note},
                         seq=getattr(pkt, "seq", None))
        return snap

    def _authorize_action(self, action: ActionKind, snapshot, *,
                          expected: WorldState | None,
                          max_duration_s: float,
                          deadline_s: float = ACTION_DEADLINE_S,
                          reason: str = "") -> bool:
        now = self._clock()
        declaration = ActionDeclaration.create(
            action=action, snapshot=snapshot, now=now,
            max_duration_s=max_duration_s, deadline_s=deadline_s,
            expected_state=expected, reason=reason)
        session_id = getattr(self.client, "session_id", None)
        grabber = getattr(self.client, "grabber", None)
        geometry = getattr(grabber, "geometry", None)
        geometry_id = getattr(geometry, "geometry_id", None)
        decision = self.action_gate.evaluate(
            declaration, snapshot, now=now,
            session_id=session_id, geometry_id=geometry_id,
            epoch_id=getattr(snapshot, "epoch_id", None))
        self._last_action_decision = decision
        self.rec.log("action_decision", state=snapshot.state.value,
                     data={"decision": decision.as_dict(),
                           "reason": reason,
                           "session_id": session_id,
                           "geometry_id": geometry_id},
                     seq=snapshot.seq)
        if not decision.allowed:
            self.rec.log("action_denied", state=snapshot.state.value,
                         data={"action": action.value,
                               "status": decision.status.value,
                               "reason": decision.reason,
                               "opaque": snapshot.state.value in (
                                   WorldState.UNKNOWN.value,
                                   WorldState.TRANSITION.value,
                                   WorldState.BLOCKED.value)},
                         seq=snapshot.seq)
            self.log(f"ACCIÓN BLOQUEADA ({action.value}: {decision.reason}).")
        return decision.allowed

    def _sync_totals(self) -> None:
        counts = self.ledger.counts()
        self.summary["totals"].update({
            "attempts": counts["attempts"],
            "casts": self._casts,
            "bites": self._bites,
            "catches": counts["confirmed_catches"],
            "escapes": counts["escapes"],
            "line_breaks": counts["line_breaks"],
            "no_bite": counts["no_bite"],
            "cancelled": counts["cancelled"],
            "indeterminate": counts["indeterminate"],
            "terminals": counts["terminals"],
            "duplicate_terminals": counts["duplicate_terminals"],
            "idle_returns": self._idle_returns,
            "aborts": self._aborts,
            "one_terminal_per_attempt": counts["one_terminal_per_attempt"],
        })

    def _finalize_attempt(self, evidence: ResultEvidence, *, reason: str,
                          cast: bool = False, bite: bool = False,
                          extra: dict | None = None) -> dict | None:
        """Close the current attempt exactly once and derive the counters."""
        attempt = self._current_attempt
        if attempt is None:
            return None
        classification = self.ledger.close_with(attempt, evidence,
                                                now=self._clock())
        self._current_attempt = None
        self._sync_totals()
        record = attempt.as_dict()
        match = re.search(r"(\d+)$", attempt.attempt_id)
        record.update({
            "n": (int(match.group(1)) if match
                  else len(self.summary["attempts"]) + 1),
            "cast": bool(cast),
            "bite": bool(bite),
            "classification": classification.as_dict(),
            "result": classification.outcome.value,
            "evidence": evidence.as_dict(),
            "ended_at": round(time.time(), 3),
            "world": self._last_world.as_dict(),
        })
        if extra:
            record.update(extra)
        self.summary["attempts"].append(record)
        self.rec.log("attempt_terminal", state=classification.outcome.value,
                     data={"attempt_id": attempt.attempt_id,
                           "outcome": classification.outcome.value,
                           "reason": classification.reason,
                           "evidence": evidence.as_dict(),
                           "reason_note": reason,
                           "counts": self.ledger.counts()},
                     seq=self._last_world.seq)
        if classification.outcome == AttemptOutcome.CONFIRMED_CATCH:
            self.log("CAPTURA CONFIRMADA (evidencia positiva acreditada).")
        else:
            self.log(f"Intento cerrado: {classification.outcome.value} "
                     f"({classification.reason}).")
        self.rec.write_summary(self.summary)
        return record

    def _packet(self) -> FramePacket | None:
        # Rich E01 frame: PTS is only present when the decoder proved its
        # identity; geometry/session invalidation is already applied here.
        pkt = self.client.frame_packet()
        if pkt is None:
            return None
        if pkt.seq != self._last_seq:
            self.lat.observe(pkt)
            self._last_seq = pkt.seq
        self._last_pkt = pkt
        return pkt

    def _fresh(self, timeout: float = 0.5) -> FramePacket | None:
        """Wait for a frame with a sequence newer than the last one consumed."""
        deadline = time.monotonic() + max(0.05, timeout)
        last = self._last_seq
        while time.monotonic() < deadline:
            pkt = self._packet()
            if pkt is not None and pkt.seq != last:
                return pkt
            time.sleep(0.008)
        return None

    def _btn_xy(self, frame: np.ndarray | None = None) -> tuple[float, float]:
        if frame is None:
            frame = self._last_pkt.img if self._last_pkt else None
        h, w = (frame.shape[:2] if frame is not None else (640, 1024))
        return ACTION_BTN[0] * w, ACTION_BTN[1] * h

    def _next_action_id(self, kind: str) -> str:
        self._touch_seq += 1
        return f"press-{self._touch_seq:03d}-{kind}"

    def _ensure_actuator(self) -> TouchActuator:
        if self.actuator is None:
            self.actuator = ScrcpyActuator(self.client, max_pulse_ms=1500)
            self._owns_actuator = True
        if not self._actuator_open:
            self.actuator.open()
            self._actuator_open = True
        return self.actuator

    def _press(self, *, reason: str = "hold",
               expected: WorldState | None = None,
               duration_s: float | None = None) -> bool:
        if self._down:
            return True
        snapshot = self._last_world
        if snapshot.frame_id is None or not snapshot.actionable:
            snapshot = self._observe(self._last_pkt, note=f"pre_press:{reason}")
        action = (ActionKind.HOOKSET if reason.startswith("bite_hookset")
                  else ActionKind.HOLD)
        hold_s = float(duration_s if duration_s is not None else
                       (HEARTBEAT_HOLD_S if action == ActionKind.HOLD else 1.2))
        if not self._authorize_action(
                action, snapshot,
                expected=expected or WorldState.REELING,
                max_duration_s=hold_s,
                reason=reason):
            return False
        x, y = self._btn_xy()
        action_id = self._next_action_id("hookset" if action == ActionKind.HOOKSET
                                         else "hold")
        deadline = (None if self._last_action_decision is None else
                    self._last_action_decision.declaration.deadline_mono)
        actuator = self._ensure_actuator()
        result = actuator.begin_hold(
            x, y, duration_ms=max(1, int(round(hold_s * 1000))),
            action_id=action_id,
            deadline_mono=deadline if deadline is not None else self._clock() + 0.6,
            reason=reason)
        if not result.ok:
            self.rec.log("capture_invalid", state=self._phase.value,
                         data={"action": "down", "reason": reason,
                               "error": result.detail,
                               "actuator": result.as_dict()})
            self.log(f"ERROR: no se pudo iniciar el contacto ({result.status.value}: "
                     f"{result.detail}); parando.")
            self._abort = True
            self._aborts += 1
            return False
        self._down = True
        self._down_at = result.finished_mono
        self._down_xy = (x, y)
        self._down_action_id = action_id
        self._touch_events += 1
        if action == ActionKind.HOOKSET:
            self.world.note_hookset()
        self.rec.log("touch", state=self._phase.value,
                     data={"action": "down", "x": round(x, 1), "y": round(y, 1),
                           "reason": reason, "seq": self._last_seq,
                           "down_mono": round(self._down_at, 6),
                           "frame_age_rel_ms": self._age_rel_ms(),
                           "declared_state": snapshot.state.value,
                           "frame_id": snapshot.frame_id,
                           "action_id": action_id,
                           "actuator": result.as_dict(),
                           "action_deadline_mono": deadline})
        return True

    def _release(self, *, reason: str = "release",
                 scheduled_up_mono: float | None = None) -> None:
        """Release the contact through the single actuator owner.

        ``scheduled_up_mono`` is the instant the policy wanted the UP.  The
        recorded ``sent_up_mono`` is sampled after the actuator returned.  For
        backend B the helper also reports its Android uptime DOWN/UP stamps;
        those are explicitly not a receiver confirmation.
        """
        if not self._down:
            return
        scheduled = (self._clock() if scheduled_up_mono is None
                     else float(scheduled_up_mono))
        x, y = self._down_xy or self._btn_xy()
        release_status = "sent"
        release_error = None
        actuator_payload = None
        if self.actuator is not None and self._down_action_id is not None:
            result = self.actuator.end_hold(
                self._down_action_id, reason=reason,
                deadline_mono=self._clock() + 0.9)
            actuator_payload = result.as_dict()
            if result.released:
                if result.delivery == "transport_sent":
                    release_status = "sent"
                elif result.delivery == "helper_accepted":
                    release_status = "helper_accepted"
                else:
                    release_status = result.delivery or "sent"
            else:
                release_status = "failed"
                release_error = result.detail or result.status.value
                self._abort = True
                self._aborts += 1
                self.rec.log("capture_invalid", state=self._phase.value,
                             data={"action": "up", "reason": reason,
                                   "error": release_error, "release": "not_sent",
                                   "actuator": actuator_payload})
                self.log(f"ERROR: no se pudo liberar el contacto "
                         f"({result.status.value}: {result.detail}).")
        else:
            try:
                self.client.hold_end(x, y)
            except CaptureUnavailable as exc:
                release_status = "failed"
                release_error = f"{exc.reason}"
                self.rec.log("capture_invalid", state=self._phase.value,
                             data={"action": "up", "reason": reason,
                                   "error": str(exc), "release": "not_sent"})
                self.log(f"ERROR: no se pudo enviar la liberación ({exc.reason}).")
                self._abort = True
                self._aborts += 1
            except OSError as exc:
                release_status = "failed"
                release_error = f"transport: {exc}"
                self.rec.log("capture_invalid", state=self._phase.value,
                             data={"action": "up", "reason": reason,
                                   "error": release_error, "release": "not_sent"})
                self.log(f"ERROR: transporte de liberación: {exc}.")
                self._abort = True
                self._aborts += 1
        sent = self._clock()
        self._down = False
        self._down_action_id = None
        self._touch_events += 1
        self.rec.log("touch", state=self._phase.value,
                     data={"action": "up", "x": round(x, 1), "y": round(y, 1),
                           "reason": reason,
                           "held_ms": round((sent - self._down_at) * 1000, 1),
                           "scheduled_up_mono": round(scheduled, 6),
                           "sent_up_mono": round(sent, 6),
                           "scheduled_to_sent_ms": round(
                               max(0.0, sent - scheduled) * 1000.0, 3),
                           "seq": self._last_seq,
                           "release_confirmation": release_status,
                           "release_confirmed": False,
                           "release_error": release_error,
                           "actuator": actuator_payload,
                           "frame_age_rel_ms": self._age_rel_ms()})

    def _age_rel_ms(self) -> float | None:
        """Monotonic age of the consumed frame since decode.

        This replaces the old wall-clock/PTS offset.  It is a relative VPS
        queueing age, not an absolute end-to-end latency: E01 does not mix the
        Android and VPS clocks.
        """
        pkt = self._last_pkt
        if pkt is None or pkt.consume_mono is None or not pkt.time_valid:
            return None
        return round((pkt.consume_mono - pkt.decode_mono) * 1000.0, 1)

    def _is_idle(self, frame: np.ndarray) -> bool:
        return self.vision.tool_panel_score(frame) >= self.idle_threshold

    def _save(self, frame: np.ndarray, tag: str, *,
              overlay: dict | None = None,
              priority: int = PRIORITY_OPTIONAL) -> bool:
        """Enqueue a diagnostic frame (overlay + JPEG + disk happen in the
        writer thread).  With ``--no-record`` this is a true no-op: no path,
        no pixel copy, no encoder and no disk write."""
        if not self.rec.frames_enabled:
            return False
        rec = self.rec.log(
            "frame", state=self._phase.value, data={"tag": tag},
            seq=self._last_seq, frame=frame, save=True, tag=tag,
            overlay=overlay, priority=priority)
        return "frame" in rec

    def _sleep_release(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._stop_requested():
                break
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))

    # ------------------------------------------------------------- preflight
    def preflight(self, *, wait_idle_s: float = 25.0) -> bool:
        self._set_phase(Phase.PREFLIGHT)
        pkt = self._fresh(timeout=5.0)
        if pkt is None:
            self.log("ERROR: no llega ningún fotograma de scrcpy.")
            self.rec.log("error", data={"error": "no_first_frame"})
            return False
        self.summary["capture"] = {
            "width": int(pkt.img.shape[1]), "height": int(pkt.img.shape[0]),
            "video": str(self.client.info), "max_fps": self.client.max_fps,
            "bitrate": self.client.bitrate,
            "session_id": pkt.session_id,
            "geometry_id": pkt.geometry_id,
            "pts_identity": pkt.pts_identity,
            "pts_time_base": list(pkt.time_base),
        }
        deadline = time.monotonic() + wait_idle_s
        snap = self._observe(pkt, note="preflight")
        while snap.state not in (WorldState.FREE_CONFIRMED,
                                 WorldState.ROD_EQUIPPED,
                                 WorldState.LINE_CAST, WorldState.BITE,
                                 WorldState.REELING) and time.monotonic() < deadline:
            if self._stop_requested():
                return False
            nxt = self._fresh(timeout=0.5)
            if nxt is not None:
                pkt = nxt
                snap = self._observe(pkt, note="preflight")
        self.rec.log("preflight", state=snap.state.value,
                     data={"tool_panel_score": round(
                               self._last_signals.hud_free or 0.0, 3),
                           "world": snap.as_dict(),
                           "frames": self.lat.frames},
                     frame=pkt.img, save=True, tag="preflight")
        if snap.state in (WorldState.LINE_CAST, WorldState.BITE,
                          WorldState.REELING):
            # The operator may have cast before the program attached.  Adopt
            # the observed state instead of waiting for a transition that
            # already happened.  No action is injected here.
            self.log(f"Estado observado: {snap.state.value}. No toco nada; "
                     f"espero la picada/recobrado.")
            self._set_phase(Phase.WAIT_BITE, note="preflight_adopted")
            return True
        if snap.state in (WorldState.FREE_CONFIRMED, WorldState.ROD_EQUIPPED):
            self.log(f"Mundo confirmado ({snap.state.value}, "
                     f"{(self._last_signals.hud_free if self._last_signals else 0):.2f}). "
                     f"Captura {pkt.img.shape[1]}x{pkt.img.shape[0]}.")
            self._set_phase(Phase.IDLE)
            return True
        self.log("AVISO: el estado del mundo no es accionable. No haré nada.")
        self.rec.log("abort", data={"reason": "preflight_not_actionable",
                                    "world": snap.as_dict()})
        self._set_phase(Phase.ABORT, note="preflight_not_actionable")
        return False

    # ------------------------------------------------------------- cast wait
    def _wait_manual_cast(self) -> FramePacket | None:
        """Block until the observable world shows a cast line or a bite."""
        self.log("LISTO. En la tablet: posiciónate, apunta y lanza la caña.")
        self.log("No toques la pantalla después de soltar.")
        if self._last_world.state in (WorldState.LINE_CAST, WorldState.BITE,
                                      WorldState.REELING):
            self._set_phase(Phase.CASTING, note="adopted_cast")
            self.rec.log("cast_detected", state=Phase.CASTING.value,
                         data={"source": "adopted",
                               "world": self._last_world.as_dict()},
                         seq=self._last_world.seq)
            self.log(f"Línea ya observada ({self._last_world.state.value}).")
            return self._last_pkt
        rod_since: float | None = None
        while not self._stop_requested():
            pkt = self._fresh(timeout=0.5)
            if pkt is None:
                continue
            snap = self._observe(pkt, note="manual_wait")
            self.rec.push_ring(pkt.img, pkt.seq)
            if snap.state in (WorldState.LINE_CAST, WorldState.BITE,
                              WorldState.REELING):
                self._set_phase(Phase.CASTING, note="manual_cast")
                self._save(pkt.img, "cast_manual")
                self.rec.log("cast_detected", state=Phase.CASTING.value,
                             data={"source": "manual",
                                   "world": snap.as_dict()},
                             seq=pkt.seq)
                self.log(f"Lanzamiento observado ({snap.state.value}).")
                return pkt
            # Manual mode: the player may cast before this process attaches,
            # or the small/white float may evade the detector.  A sustained
            # rod-equipped state with the badge hidden is adopted as a
            # *provisional* line, only to start watching for a bite.  It does
            # not authorize cast/retract/recast; the hookset still requires a
            # positive bite signal.
            if snap.state == WorldState.ROD_EQUIPPED:
                if rod_since is None:
                    rod_since = time.monotonic()
                elif time.monotonic() - rod_since >= 2.0:
                    self.world.note_cast_sent()
                    self._set_phase(Phase.CASTING, note="manual_adopt")
                    self.rec.log("cast_detected", state=Phase.CASTING.value,
                                 data={"source": "manual_adopt",
                                       "reason": "sustained_rod_no_free",
                                       "world": snap.as_dict()},
                                 seq=pkt.seq)
                    self.log("Línea adoptada en modo manual (sin señal de "
                             "flotador); vigilo la picadura.")
                    return pkt
            else:
                rod_since = None
        return None

    def _auto_cast(self) -> FramePacket | None:
        pkt = self._fresh(timeout=1.0) or self._last_pkt
        if pkt is None:
            return None
        snap = self._observe(pkt, note="auto_cast_pre")
        if snap.state not in (WorldState.FREE_CONFIRMED, WorldState.ROD_EQUIPPED):
            self.rec.log("abort", data={"reason": "auto_cast_not_ready",
                                        "world": snap.as_dict()})
            self.log(f"No lanzo: estado {snap.state.value} no habilitado.")
            return None
        self._set_phase(Phase.CASTING, note="auto_cast")
        x, y = self._btn_xy(pkt.img)
        self._save(pkt.img, "cast_before")
        self.rec.log("cast_start", state=Phase.CASTING.value,
                     data={"source": "auto", "x": round(x, 1),
                           "y": round(y, 1), "world": snap.as_dict()})
        if not self._press(reason="auto_cast", expected=WorldState.LINE_CAST,
                           duration_s=self.cast_hold_s):
            return None
        self._sleep_release(self.cast_hold_s)
        self._release(reason="auto_cast")
        self.world.note_cast_sent()
        self.log(f"Lanzamiento automático (hold {self.cast_hold_s:.2f}s).")
        return self._fresh(timeout=0.6) or pkt

    def _wait_landing(self, cast_pkt: FramePacket) -> tuple[float, float, float] | None:
        """Wait for the line to settle; the world state decides, not a timer."""
        deadline = time.monotonic() + CAST_LANDING_TIMEOUT_S
        self._set_phase(Phase.CASTING, note="wait_landing")
        idle_streak = 0
        bobber = None
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.4)
            if pkt is None:
                continue
            snap = self._observe(pkt, note="wait_landing")
            if snap.state in (WorldState.BITE, WorldState.REELING):
                self._set_phase(Phase.WAIT_BITE, note="bite_before_landing")
                self.rec.log("bobber", state=Phase.WAIT_BITE.value,
                             data={"found": False, "bite_first": True,
                                   "world": snap.as_dict()}, seq=pkt.seq)
                return bobber
            detected = self.vision.detect_bobber(pkt.img)
            if detected is not None and detected[0] > 0.15 * pkt.img.shape[1]:
                bobber = detected
                self._set_phase(Phase.WAIT_BITE, note="bobber_found")
                self.rec.log("bobber", state=Phase.WAIT_BITE.value,
                             data={"x": round(bobber[0], 1),
                                   "y": round(bobber[1], 1),
                                   "area": round(bobber[2], 1),
                                   "world": snap.as_dict()},
                             seq=pkt.seq)
                self._save(pkt.img, "cast_landed", priority=PRIORITY_OPTIONAL,
                           overlay={"bobber": bobber, "text": "cast landed"})
                self.log(f"Flotador en ({bobber[0]:.0f}, {bobber[1]:.0f}). "
                         f"Esperando picada.")
                return bobber
            if snap.state == WorldState.FREE_CONFIRMED:
                idle_streak += 1
                if idle_streak >= IDLE_CONFIRM_FRAMES:
                    self._idle_returns += 1
                    self._set_phase(Phase.IDLE, note="cast_cancelled")
                    self.rec.log("cast_cancelled", state=Phase.IDLE.value,
                                 data={"reason": "world_free_before_bobber",
                                       "world": snap.as_dict()},
                                 seq=pkt.seq)
                    self.log("El lanzamiento se canceló (mundo libre confirmado).")
                    return None
            else:
                idle_streak = 0
        self._set_phase(Phase.WAIT_BITE, note="bobber_not_found")
        last = self._last_pkt
        if last is not None:
            self._save(last.img, "landing_miss")
        self.rec.log("warn", state=Phase.WAIT_BITE.value,
                     data={"warning": "bobber_not_found"})
        self.log("No vi el flotador; sigo vigilando la picadura por la señal de estado.")
        return None

    # ------------------------------------------------------------- bite wait
    def _wait_bite(self, bobber: tuple[float, float, float] | None) -> BiteHit | None:
        deadline = time.monotonic() + self.bite_timeout_s
        idle_streak = 0
        started = time.monotonic()
        last_log = started
        best_ms = 0.0
        frames = 0
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.4)
            if pkt is None:
                continue
            frames += 1
            self.rec.push_ring(pkt.img, pkt.seq)
            snap = self._observe(pkt, note="wait_bite")
            if snap.state == WorldState.FREE_CONFIRMED:
                idle_streak += 1
                if idle_streak >= IDLE_CONFIRM_FRAMES and time.monotonic() - started >= 1.0:
                    self._idle_returns += 1
                    self.rec.log("cast_cancelled", state=Phase.IDLE.value,
                                 data={"reason": "world_free_while_waiting",
                                       "world": snap.as_dict()},
                                 seq=pkt.seq)
                    self.log("La línea volvió a mundo libre antes de la picadura.")
                    return None
            else:
                idle_streak = 0

            t0 = time.monotonic()
            hit = self.vision.detect_bite(pkt.img)
            detect_end = time.monotonic()
            detect_ms = (detect_end - t0) * 1000.0
            best_ms = max(best_ms, detect_ms)
            source = "bite_icon"
            if hit is None and snap.state in (WorldState.BITE, WorldState.REELING):
                # E03 state cue: the action button turns gold / the reel icon
                # changes.  This is not a new E05 threshold; it only lets the
                # observable state drive the same hookset path when the
                # golden-hook template is unavailable on this device.
                hit = BiteHit(cx=0, cy=0, cc=1.0, sq=1.0, scale=0.0)
                source = ("action_glow" if snap.state == WorldState.BITE
                          else "reel_observed")
                detect_end = time.monotonic()
                detect_ms = 0.0
            if hit is not None:
                # 1. The semantic intent is timestamped and queued *before*
                #    any optional image work.  The writer cannot move this
                #    mark: it is taken at detection end, not at disk time.
                self.rec.log("bite", state=Phase.REEL.value,
                             data={"cc": round(hit.cc, 3), "sq": round(hit.sq, 3),
                                   "scale": hit.scale, "x": hit.cx, "y": hit.cy,
                                   "source": source,
                                   "world": snap.as_dict(),
                                   "frames_waited": frames,
                                   "wait_s": round(time.monotonic() - started, 2),
                                   "detect_ms": round(detect_ms, 3),
                                   "detect_ms_max": round(best_ms, 1)},
                             seq=pkt.seq, detect_end_mono=detect_end)
                # 2. Optional diagnostics: ring copies and the annotated bite
                #    frame are only references in a bounded queue now.
                self.rec.dump_ring("pre_bite")
                self._save(pkt.img, "bite", priority=PRIORITY_TERMINAL,
                           overlay={"bite": hit,
                                    "text": f"BITE cc={hit.cc:.2f}"})
                self.log(f"¡PICADA! cc={hit.cc:.2f} sq={hit.sq:.2f} "
                         f"escala={hit.scale} tras {time.monotonic()-started:.1f}s.")
                return hit
            if time.monotonic() - last_log >= 5.0:
                last_log = time.monotonic()
                self.rec.log("waiting", state=Phase.WAIT_BITE.value,
                             data={"elapsed_s": round(time.monotonic() - started, 1),
                                   "detect_ms_max": round(best_ms, 1),
                                   "bobber": None if bobber is None else
                                   [round(bobber[0]), round(bobber[1])]},
                             frame=pkt.img, save=True, tag="waiting")
                self.log(f"… esperando picada ({time.monotonic()-started:.0f}s)")
        if not self._stop_requested():
            self.rec.log("bite_timeout", state=Phase.IDLE.value,
                         data={"timeout_s": self.bite_timeout_s,
                               "detect_ms_max": round(best_ms, 1)},
                         frame=self._last_pkt.img if self._last_pkt else None,
                         save=True, tag="bite_timeout")
            self.log(f"Sin picada en {self.bite_timeout_s:.0f}s.")
        return None

    # ------------------------------------------------------------- reel loop
    def _recovery_config(self) -> RecoveryConfig:
        if self.recovery_config is not None:
            return self.recovery_config
        # Compatibility profile: the historical numbers are *not* promoted to
        # game rules.  They keep the live mechanism in the same envelope while
        # E05/E06 calibrate the real windows.  The neutral lab profile lives in
        # RecoveryConfig.lab_neutral() and is what V03 uses.
        return RecoveryConfig(
            hookset_s=INITIAL_LIFT_HOLD_S,
            reel_segment_s=HEARTBEAT_HOLD_S,
            tension_hold_s=RED_HOLD_S,
            tension_min_hold_s=RED_ENTRY_MIN_HOLD_S,
            safe_pause_s=HEARTBEAT_RELEASE_S,
            release_ack_s=0.80,
            max_reel_s=self.reel_timeout_s,
            max_hold_s=1.50,
        )

    def _recovery_sample(self) -> RecoverySample | None:
        pkt = self._packet()
        if pkt is None or pkt.seq == self._last_sample_seq:
            return None
        self._last_sample_seq = pkt.seq
        snap = self._observe(pkt, note="reel")
        metrics = self._last_signal_metrics
        tension = bool(metrics is not None and metrics.red_segment is not None)
        free_evidence = any(str(e).startswith("hud_free")
                            for e in snap.evidence)
        stream_state = str(getattr(self.client, "stream_state", "live"))
        stream_ok = (bool(getattr(pkt, "time_valid", True))
                     and bool(getattr(pkt, "geometry_valid", True))
                     and str(getattr(pkt, "stream_state", "live")) in
                     ("live", "starting")
                     and stream_state in ("live", "starting"))
        session_ok = (snap.session_id is None
                      or snap.session_id == getattr(self.client, "session_id",
                                                    snap.session_id))
        grabber = getattr(self.client, "grabber", None)
        geom = getattr(grabber, "geometry", None)
        live_geometry = getattr(geom, "geometry_id", None)
        geometry_ok = (snap.geometry_id is None or live_geometry is None
                       or snap.geometry_id == live_geometry)
        return RecoverySample(
            now=self._clock(), state=snap.state, frame_seq=pkt.seq,
            frame_decode_mono=pkt.decode_mono, observed_mono=self._clock(),
            tension=tension, free_evidence=free_evidence,
            stream_ok=stream_ok, session_ok=session_ok,
            geometry_ok=geometry_ok, opaque_reason=snap.reason,
            duplicate=bool(snap.duplicate))

    def _recovery_touch_log(self, action: str, command, result: ExecutionResult,
                            *, held_ms: float | None = None,
                            release_status: str | None = None) -> None:
        payload = result.as_dict()
        data = {
            "action": action,
            "x": round(command.x, 1),
            "y": round(command.y, 1),
            "reason": command.reason,
            "seq": self._last_seq,
            "action_id": command.action_id,
            "actuator": payload,
            "frame_age_rel_ms": self._age_rel_ms(),
            "declared_state": self._last_world.state.value,
            "frame_id": self._last_world.frame_id,
        }
        if held_ms is not None:
            data["held_ms"] = round(held_ms, 1)
        if action == "up":
            data["release_confirmation"] = release_status or "unknown"
            data["release_confirmed"] = False
        self.rec.log("touch", state=self._phase.value, data=data)

    def _execute_recovery(self, command) -> ExecutionResult:
        actuator = self.actuator
        if actuator is None:
            raise RuntimeError("recovery executed without an actuator")
        if command.kind == "down":
            snapshot = self._last_world
            action = (ActionKind.HOOKSET if command.reason == "hookset"
                      else ActionKind.HOLD)
            if not self._authorize_action(
                    action, snapshot, expected=command.expected_state,
                    max_duration_s=max(0.001, command.duration_ms / 1000.0),
                    deadline_s=max(0.05, command.deadline_mono - self._clock()),
                    reason=command.reason):
                result = ExecutionResult(
                    command.action_id, actuator.backend, "down",
                    ExecutionStatus.REJECTED, self._clock(), self._clock(),
                    reason=command.reason, detail="ActionGate denied",
                    contact_state=ContactState.UP)
                self._recovery_touch_log("down", command, result)
                return result
            declaration = (None if self._last_action_decision is None
                           else self._last_action_decision.declaration)
            deadline = (command.deadline_mono if declaration is None
                        else declaration.deadline_mono)
            result = actuator.begin_hold(
                command.x, command.y, duration_ms=command.duration_ms,
                action_id=command.action_id, deadline_mono=deadline,
                reason=command.reason)
            if result.ok:
                self._down = True
                self._down_at = result.finished_mono
                self._down_xy = (command.x, command.y)
                self._down_action_id = command.action_id
                self._touch_events += 1
                if action == ActionKind.HOOKSET:
                    self.world.note_hookset()
            self._recovery_touch_log("down", command, result)
            return result
        if command.kind in ("up", "force_release"):
            if command.kind == "up":
                # Normal hookset/segment completion waits for the local timer;
                # safety or tension releases cancel immediately.
                cancel = command.reason not in ("hookset_complete",
                                                "segment_complete")
                result = actuator.end_hold(
                    command.action_id, reason=command.reason,
                    deadline_mono=command.deadline_mono, cancel=cancel)
            else:
                result = actuator.force_release(command.reason)
            held = ((self._clock() - self._down_at) * 1000.0
                    if self._down else None)
            if result.released:
                status = ("sent" if result.delivery == "transport_sent"
                          else "helper_accepted" if result.delivery ==
                          "helper_accepted" else result.delivery or "sent")
            else:
                status = "failed"
            self._down = False
            self._down_action_id = None
            self._touch_events += 1
            self._recovery_touch_log("up", command, result, held_ms=held,
                                     release_status=status)
            return result
        raise RuntimeError(f"unknown recovery command {command.kind}")

    def _reel(self) -> ReelResult:
        """Canonical recovery: hookset, reel, tension flush, release, pause."""
        self._set_phase(Phase.REEL)
        t0 = self._clock()
        self.world.set_reel_context(True)
        self._last_sample_seq = -1
        pkt = self._packet() or self._last_pkt
        result: RecoveryResult | None = None
        policy: RecoveryPolicy | None = None
        frames = 0
        try:
            if pkt is None:
                return ReelResult(outcome="stream_lost",
                                  notes=["no_frame_at_reel_start"])
            snap = self._observe(pkt, note="reel_start")
            if snap.state not in (WorldState.BITE, WorldState.REELING):
                self.rec.log("action_denied", state=snap.state.value,
                             data={"action": "hookset",
                                   "reason": "reel_start_not_actionable",
                                   "world": snap.as_dict()})
                return ReelResult(outcome="action_denied",
                                  notes=[f"reel_start:{snap.state.value}"])
            x, y = self._btn_xy(pkt.img)
            actuator = self._ensure_actuator()
            cfg = self._recovery_config()
            # The hold clock starts when the policy is about to request DOWN,
            # not when _reel() began: vision processing precedes this point and
            # must not shorten the hookset deadline.
            policy_start = self._clock()
            policy = RecoveryPolicy(
                cfg, start_mono=policy_start, x=x, y=y,
                actuator_max_ms=int(getattr(actuator, "max_pulse_ms",
                                            cfg.max_hold_s * 1000)),
                clock=self._clock)
            sample = RecoverySample(
                now=policy_start, state=snap.state, frame_seq=pkt.seq,
                frame_decode_mono=pkt.decode_mono, observed_mono=policy_start,
                tension=False,
                free_evidence=any(str(e).startswith("hud_free")
                                  for e in snap.evidence),
                stream_ok=True, session_ok=True, geometry_ok=True,
                opaque_reason=snap.reason, duplicate=False)
            policy.start(policy_start, sample)
            self._policy = policy

            def sample_fn():
                nonlocal frames
                observed = self._recovery_sample()
                if observed is not None:
                    frames += 1
                return observed

            def execute_fn(command):
                return self._execute_recovery(command)

            result = run_recovery(
                policy, clock=self._clock, sample=sample_fn,
                execute=execute_fn, stop_check=self._stop_requested,
                sleep_s=0.004,
                max_wall_s=max(5.0, self.reel_timeout_s + 5.0))
        except Exception as exc:
            self.rec.log("error", state=Phase.REEL.value,
                         data={"error": "recovery_exception",
                               "detail": str(exc)})
            if self.actuator is not None:
                self.actuator.force_release("recovery_exception")
            self._down = False
            return ReelResult(outcome="state_unknown", frames=frames,
                              notes=[f"recovery_exception:{exc}"])
        finally:
            if self.actuator is not None and (self._down or
                                              (policy is not None and
                                               policy.contact)):
                force = self.actuator.force_release("reel_finally")
                self._recovery_touch_log(
                    "up", type("C", (), {"x": 0.0, "y": 0.0,
                                         "reason": "reel_finally",
                                         "action_id": force.action_id})(),
                    force, release_status=("sent" if force.released else "failed"))
                self._down = False
                self._down_action_id = None
            self.world.set_reel_context(False)
            self.world.begin_transition("reel_end")

        assert result is not None
        self.summary["recovery"] = result.as_dict()
        self.rec.log("recovery_result", state=Phase.REEL.value,
                     data=result.as_dict())
        outcome_map = {
            RecoveryOutcome.MINIGAME_ENDED: "minigame_ended",
            RecoveryOutcome.STOPPED: "stopped",
            RecoveryOutcome.STREAM_LOST: "stream_lost",
            RecoveryOutcome.SESSION_INVALID: "state_unknown",
            RecoveryOutcome.ACTION_DENIED: "action_denied",
            RecoveryOutcome.CONTACT_FAULT: "contact_fault",
            RecoveryOutcome.TIMEOUT: "timeout",
            RecoveryOutcome.INCOMPLETE: "timeout",
        }
        outcome = outcome_map.get(result.outcome, "timeout")
        final_idle = False
        toast = 0.0
        if self._last_pkt is not None:
            final_idle = self._is_idle(self._last_pkt.img)
            toast = float(self.vision.score_catch_toast(self._last_pkt.img))
        notes = list(result.notes)
        if result.outcome == RecoveryOutcome.CONTACT_FAULT:
            notes.append("contact_state_unknown")
        return ReelResult(outcome=outcome,
                          red_events=result.tension_releases, frames=frames,
                          elapsed_s=result.elapsed_s,
                          max_hold_s=result.max_hold_ms / 1000.0,
                          holds=result.holds, releases=result.releases,
                          blind_releases=result.stale_rehold_attempts,
                          final_idle=final_idle, toast_score=toast,
                          notes=notes, recovery=result.as_dict())

    # ------------------------------------------------------------- result
    def _result(self, reel: ReelResult) -> tuple[dict, ResultEvidence]:
        """Open the result-observation window and classify conservatively.

        The idle HUD, the disappearance of the minigame and a generic toast are
        **not** capture evidence.  E03 records them as candidates; only E07 can
        accredit the positive.  Therefore every normal return here closes as
        ``indeterminate`` unless a class-specific signal exists.
        """
        self._set_phase(Phase.RESULT, note=reel.outcome)
        deadline = time.monotonic() + RESULT_WINDOW_S
        idle_streak = 0
        unique_frames = 0
        last_seq = -1
        last_pkt = self._last_pkt
        max_toast = 0.0
        window_worlds: list[dict] = []
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.4)
            if pkt is None:
                continue
            if pkt.seq != last_seq:
                last_seq = pkt.seq
                unique_frames += 1
            last_pkt = pkt
            snap = self._observe(pkt, note="result_window")
            if len(window_worlds) < 16:
                window_worlds.append(snap.as_dict())
            score = float(self.vision.score_catch_toast(pkt.img))
            max_toast = max(max_toast, score)
            if snap.state == WorldState.FREE_CONFIRMED:
                idle_streak += 1
                if idle_streak >= IDLE_CONFIRM_FRAMES:
                    break
            else:
                idle_streak = 0

        idle = last_pkt is not None and self._is_idle(last_pkt.img)
        toast = float(self.vision.score_catch_toast(last_pkt.img)) if last_pkt is not None else 0.0
        max_toast = max(max_toast, toast)

        evidence = ResultEvidence(
            positive_catch=False,          # E03 has no accredited positive
            positive_accredited=False,     # E07 owns this switch
            positive_source=None,
            escape_signal=False,
            line_break_signal=False,
            no_bite=False,
            cancelled=False,
            stopped=(reel.outcome == "stopped"),
            error=(reel.outcome in ("action_denied", "state_unknown")),
            disconnected=(reel.outcome == "stream_lost"),
            result_window_open=True,
            result_window_frames=unique_frames,
            toast_candidate=max_toast,
            notes=tuple(reel.notes),
        )
        classification = classify_result(evidence)
        res = {
            "outcome": classification.outcome.value,
            "legacy_outcome": reel.outcome,
            "reason": classification.reason,
            "idle": idle,
            "toast_score": round(toast, 1),
            "toast_candidate": round(max_toast, 1),
            "evidence": ("none" if classification.outcome
                         != AttemptOutcome.CONFIRMED_CATCH else "e07_positive"),
            "red_events": reel.red_events,
            "frames": reel.frames,
            "elapsed_s": round(reel.elapsed_s, 2),
            "max_hold_ms": round(reel.max_hold_s * 1000, 1),
            "holds": reel.holds,
            "releases": reel.releases,
            "blind_releases": reel.blind_releases,
            "result_window_frames": unique_frames,
            "world_window": window_worlds,
            "classification": classification.as_dict(),
        }
        self.rec.log("reel_result", state=Phase.RESULT.value, data=res,
                     seq=self._last_seq)
        if last_pkt is not None:
            self._save(last_pkt.img, f"result_{classification.outcome.value}",
                       priority=PRIORITY_TERMINAL,
                       overlay={"text": f"result {classification.outcome.value}"})
        self.log(f"Resultado: {classification.outcome.value} "
                 f"({classification.reason}; idle={idle}, toast={max_toast:.0f}, "
                 f"rojo={reel.red_events}, {reel.elapsed_s:.1f}s).")
        return res, evidence

    # ------------------------------------------------------------- attempt
    def attempt(self) -> dict:
        """Run one attempt and close it with exactly one terminal result."""
        self._set_phase(Phase.IDLE)
        record = self.ledger.start()
        self._current_attempt = record
        self._sync_totals()
        cast_done = False
        bite_done = False
        try:
            cast_pkt = (self._auto_cast() if self.mode == "auto"
                        else self._wait_manual_cast())
            if cast_pkt is None:
                stopped = self._stop_requested()
                evidence = ResultEvidence(
                    cancelled=not stopped, stopped=stopped,
                    result_window_frames=0,
                    notes=("no_cast",))
                return self._finalize_attempt(
                    evidence, reason="no_cast", cast=False, bite=False) or {}
            cast_done = True
            self._casts += 1
            self._sync_totals()

            bobber = self._wait_landing(cast_pkt)
            if self._stop_requested():
                return self._finalize_attempt(
                    ResultEvidence(stopped=True, result_window_frames=0,
                                   notes=("stop_after_cast",)),
                    reason="stop_after_cast", cast=cast_done) or {}
            if bobber is None and self._phase == Phase.IDLE:
                return self._finalize_attempt(
                    ResultEvidence(cancelled=True, result_window_frames=0,
                                   notes=("cast_cancelled",)),
                    reason="cast_cancelled", cast=cast_done) or {}

            self._set_phase(Phase.WAIT_BITE)
            bite = self._wait_bite(bobber)
            if bite is None:
                if self._stop_requested():
                    return self._finalize_attempt(
                        ResultEvidence(stopped=True, result_window_frames=0,
                                       notes=("stop_waiting_bite",)),
                        reason="stop_waiting_bite", cast=cast_done) or {}
                return self._finalize_attempt(
                    ResultEvidence(no_bite=True, result_window_frames=0,
                                   notes=("bite_timeout",)),
                    reason="bite_timeout", cast=cast_done) or {}
            bite_done = True
            self._bites += 1
            self._sync_totals()

            reel = self._reel()
            reel_info = {
                "outcome": reel.outcome,
                "red_events": reel.red_events,
                "frames": reel.frames,
                "elapsed_s": round(reel.elapsed_s, 2),
                "max_hold_ms": round(reel.max_hold_s * 1000, 1),
                "holds": reel.holds,
                "releases": reel.releases,
                "blind_releases": reel.blind_releases,
                "notes": list(reel.notes),
                "recovery": reel.recovery,
            }
            if reel.outcome in ("stopped", "stream_lost", "action_denied",
                                "state_unknown", "contact_fault"):
                evidence = ResultEvidence(
                    stopped=(reel.outcome == "stopped"),
                    error=(reel.outcome in ("action_denied", "state_unknown",
                                            "contact_fault")),
                    disconnected=(reel.outcome == "stream_lost"),
                    result_window_frames=0,
                    notes=tuple(reel.notes + [f"reel:{reel.outcome}"]))
                return self._finalize_attempt(
                    evidence, reason=f"reel_{reel.outcome}", cast=cast_done,
                    bite=bite_done, extra={"reel": reel_info}) or {}

            result, evidence = self._result(reel)
            return self._finalize_attempt(
                evidence, reason=f"reel_{reel.outcome}", cast=cast_done,
                bite=bite_done,
                extra={"reel": reel_info, "outcome": result}) or {}
        except Exception as exc:  # an exception is still one terminal
            self._aborts += 1
            self.rec.log("error", state=self._phase.value,
                         data={"error": "attempt_exception",
                               "detail": str(exc)})
            attempt = self._finalize_attempt(
                ResultEvidence(error=True, result_window_frames=0,
                               notes=("attempt_exception",)),
                reason="attempt_exception", cast=cast_done, bite=bite_done)
            if attempt is None:
                raise
            return attempt

    # ------------------------------------------------------------- run
    def _wait_idle_state(self, *, timeout_s: float = 120.0) -> bool:
        """Wait until the observable world is free (line retracted)."""
        deadline = time.monotonic() + timeout_s
        streak = 0
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.5)
            if pkt is None:
                continue
            snap = self._observe(pkt, note="wait_free")
            if snap.state == WorldState.FREE_CONFIRMED:
                streak += 1
                if streak >= IDLE_CONFIRM_FRAMES:
                    return True
            else:
                streak = 0
        return False

    def _auto_retract(self) -> bool:
        """Auto mode only: one short press to retract, then verify idle.

        Never presses twice: a second blind press on an already-idle rod would
        start a new cast.  If the first press does not restore the idle HUD the
        session aborts instead of tapping again.
        """
        if self._phase == Phase.IDLE:
            return True
        if self._last_pkt is not None and self._is_idle(self._last_pkt.img):
            return True
        pkt = self._fresh(timeout=0.5) or self._last_pkt
        if pkt is None:
            return False
        snap = self._observe(pkt, note="auto_retract")
        if snapshot_is_opaque(snap):
            self.rec.log("action_denied", state=snap.state.value,
                         data={"action": "retract", "reason": snap.reason})
            self.log("No retraigo sobre un estado opaco.")
            return False
        if not self._authorize_action(
                ActionKind.RETRACT, snap, expected=WorldState.FREE_CONFIRMED,
                max_duration_s=0.08, reason="auto_retract"):
            return False
        x, y = self._btn_xy(pkt.img)
        self.rec.log("retract", state=self._phase.value,
                     data={"x": round(x, 1), "y": round(y, 1),
                           "world": snap.as_dict()})
        if self.actuator is not None:
            result = self.actuator.tap(x, y, hold_ms=80,
                                       action_id=self._next_action_id("retract"))
            if not result.ok:
                self.rec.log("error", state=self._phase.value,
                             data={"error": "retract_actuator",
                                   "detail": result.detail,
                                   "actuator": result.as_dict()})
                return False
        else:
            self.client.tap(x, y, hold_s=0.08)
        self._touch_events += 1
        ok = self._wait_idle_state(timeout_s=4.0)
        self.rec.log("retract_result", data={"idle": ok,
                                             "confirmed_by": "release_sent"})
        return ok

    def run(self, *, max_attempts: int = 1, once: bool = True) -> dict:
        self.rec.log("run_start", data={"mode": self.mode,
                                        "max_attempts": max_attempts,
                                        "once": once})
        try:
            if not self.preflight():
                return self.summary
            n = 0
            while n < max_attempts and not self._stop_requested():
                n += 1
                attempt = self.attempt()
                if self._stop_requested():
                    break
                if once:
                    break
                # Do not accept a new cast until the previous line is really
                # back; otherwise a still-cast line looks like a new cast.
                if self.mode == "manual":
                    if not self._wait_idle_state(timeout_s=180.0):
                        self.rec.log("abort", data={"reason": "no_idle_before_next"})
                        self.log("No vuelve el estado de reposo; me detengo por seguridad.")
                        break
                else:
                    if not self._auto_retract():
                        self.rec.log("abort", data={"reason": "retract_failed"})
                        self.log("No pude retraer la línea; me detengo por seguridad.")
                        break
                self._set_phase(Phase.IDLE)
                self.log(f"Listo para el siguiente lanzamiento "
                         f"({attempt.get('result')}).")
            self._set_phase(Phase.SAFE if not self._stop_requested() else Phase.ABORT,
                            note="run_end")
            return self.summary
        finally:
            # Contract: the contact is released before any diagnostic flush.
            self._release(reason="shutdown")
            if self._current_attempt is not None:
                # STOP / Ctrl-C / an exception must not leave an open attempt.
                self._finalize_attempt(
                    ResultEvidence(stopped=True, result_window_frames=0,
                                   notes=("run_shutdown",)),
                    reason="run_shutdown")
            self.summary["ended_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            self.summary["duration_s"] = round(time.time() - self._started_at, 1)
            self.summary["touch_events"] = self._touch_events
            self.summary["latency"] = self.lat.stats()
            if self.actuator is not None:
                self.summary["actuator"] = self.actuator.health()
                try:
                    self.actuator.close()
                except Exception as exc:
                    self.rec.log("error", data={"error": "actuator_close",
                                                "detail": str(exc)})
            self.rec.log("run_end", data=self.summary["totals"])
            try:
                self.rec.close(final_summary=self.summary)
            finally:
                if self._owns_console:
                    try:
                        self.log.close()  # type: ignore[attr-defined]
                        self.summary["console"] = self.log.stats()  # type: ignore[attr-defined]
                    except Exception:
                        pass


# --------------------------------------------------------------------------
# Offline analysis helper (also usable as a module by the CLI)
# --------------------------------------------------------------------------
def summarize_run(run_dir: Path) -> dict:
    """Offline replay summary for a recorded run (E00).

    The implementation lives in :mod:`petit.offline` so the CLI can analyse a
    run without importing scrcpy/OpenCV.  The returned mapping remains a
    superset of the historical keys (`events`, `phases`, `bites`, `reds`,
    `touches`, `results`, `summary`) and adds the deterministic replay,
    manifest, frame catalogue and result classification.
    """
    from .offline import analyze_run

    report = analyze_run(Path(run_dir))
    report.setdefault("dir", str(Path(run_dir)))
    return report
