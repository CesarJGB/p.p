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

from .android_vision import ACTION_BTN, AndroidFishingVision, BiteHit, TOOL_BTN
from .observable import (ActionDeclaration, ActionGate, ActionKind,
                        AttemptLedger, AttemptOutcome, FrameRef, Observation,
                        ObservableWorld, ResultEvidence, WorldState,
                        classify_result)
from .recording import (PRIORITY_OPTIONAL, PRIORITY_RED, PRIORITY_TERMINAL,
                        AsyncConsole, RunRecorder)
from .scrcpy import ScrcpyClient
from .state_vision import StateVision
from .video import CaptureUnavailable, FramePacket, PTS_VERIFIED

REPO = Path(__file__).resolve().parents[2]
DEFAULT_STOP = REPO / "artifacts" / "STOP"
DEFAULT_RUNS = REPO / "artifacts" / "fishing"

# --- Android reel timings (see module docstring) --------------------------
INITIAL_LIFT_HOLD_S = 1.10      # MaaPetit: unconditional hookset hold
RED_HOLD_S = 0.14               # MaaPetit PC: 0.16
RED_RELEASE_S = 0.070           # MaaPetit PC: 0.045 (longer over Tailscale)
HEARTBEAT_HOLD_S = 0.45         # continuous-hold cap without red (Android)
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

    def _press(self, *, reason: str = "hold",
               expected: WorldState | None = None) -> bool:
        if self._down:
            return True
        snapshot = self._last_world
        if snapshot.frame_id is None or not snapshot.actionable:
            snapshot = self._observe(self._last_pkt, note=f"pre_press:{reason}")
        action = (ActionKind.HOOKSET if reason.startswith("bite_hookset")
                  else ActionKind.HOLD)
        if not self._authorize_action(
                action, snapshot,
                expected=expected or WorldState.REELING,
                max_duration_s=HEARTBEAT_HOLD_S if action == ActionKind.HOLD else 1.2,
                reason=reason):
            return False
        x, y = self._btn_xy()
        try:
            self.client.hold_start(x, y)
        except CaptureUnavailable as exc:
            # E01 safety: never inject a new contact against an expired
            # session or geometry.  Stop this attempt instead of retrying.
            self.rec.log("capture_invalid", state=self._phase.value,
                         data={"action": "down", "reason": reason,
                               "error": str(exc),
                               "declaration": (None if self._last_action_decision
                                               is None else
                                               self._last_action_decision.as_dict())})
            self.log(f"ERROR: captura no accionable ({exc.reason}); parando.")
            self._abort = True
            self._aborts += 1
            return False
        except OSError as exc:
            self.rec.log("capture_invalid", state=self._phase.value,
                         data={"action": "down", "reason": reason,
                               "error": f"transport: {exc}"})
            self.log(f"ERROR: transporte táctil: {exc}.")
            self._abort = True
            self._aborts += 1
            return False
        self._down = True
        self._down_at = self._clock()
        self._down_xy = (x, y)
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
                           "action_deadline_mono": (
                               None if self._last_action_decision is None else
                               self._last_action_decision.declaration.deadline_mono)})
        return True

    def _release(self, *, reason: str = "release",
                 scheduled_up_mono: float | None = None) -> None:
        """Release the contact and stamp the UP scheduling contract.

        ``scheduled_up_mono`` is the instant the policy *wanted* the UP (for
        example ``red_release_due``).  ``sent_up_mono`` is sampled right after
        the transport call returns.  Both are recorded so V02 can prove that a
        slow diagnostics writer cannot move the scheduled UP.
        """
        if not self._down:
            return
        scheduled = (self._clock() if scheduled_up_mono is None
                     else float(scheduled_up_mono))
        x, y = self._down_xy or self._btn_xy()
        release_status = "sent"
        release_error = None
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
            # A broken control socket is not a confirmed release either.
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
        if not self._press(reason="auto_cast", expected=WorldState.LINE_CAST):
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
    def _reel(self) -> ReelResult:
        self._set_phase(Phase.REEL)
        t0 = time.monotonic()
        deadline = t0 + self.reel_timeout_s
        self.world.set_reel_context(True)
        if not self._press(reason="bite_hookset", expected=WorldState.REELING):
            self.world.set_reel_context(False)
            return ReelResult(outcome="action_denied", notes=["hookset_denied"])

        last_seq = -1
        last_rx = t0
        idle_streak = 0
        frames = 0
        red_active = False
        red_events = 0
        last_red_event = -1e9
        red_release_due: float | None = None
        red_clear = 0
        holds = 1
        releases = 0
        blind_releases = 0
        max_hold = 0.0
        outcome = "timeout"
        notes: list[str] = []
        red_saved = 0
        paused_no_frames = False

        try:
            while time.monotonic() < deadline:
                if self._stop_requested():
                    outcome = "stopped"
                    break
                pkt = self._packet()
                now = time.monotonic()
                fresh = pkt is not None and pkt.seq != last_seq
                if fresh:
                    gap_s = now - last_rx
                    last_seq = pkt.seq
                    last_rx = now
                    frames += 1
                    img = pkt.img
                    elapsed = now - t0
                    if paused_no_frames:
                        paused_no_frames = False
                        self.rec.log("stream_resumed", state=Phase.REEL.value,
                                     data={"gap_s": round(gap_s, 2)},
                                     seq=pkt.seq)

                    # -- end of minigame: the observable world returns to
                    #    free.  This is NOT a catch: the result window and
                    #    E07 evidence decide the terminal.
                    snap = self._observe(pkt, note="reel")
                    free_evidence = any(
                        str(e).startswith("hud_free") for e in snap.evidence)
                    if elapsed >= 0.80:
                        if snap.state == WorldState.FREE_CONFIRMED:
                            idle_streak += 1
                            if idle_streak >= IDLE_CONFIRM_FRAMES:
                                self._idle_returns += 1
                                outcome = "minigame_ended"
                                break
                        elif (snap.state == WorldState.TRANSITION
                              and free_evidence):
                            # The minigame disappeared and the free HUD is
                            # already visible; the second unique frame only
                            # confirms it.  Release now: this is a transition,
                            # never a catch.
                            self._idle_returns += 1
                            outcome = "minigame_ended"
                            break
                        else:
                            idle_streak = 0
                    if snap.state in (WorldState.UNKNOWN, WorldState.BLOCKED):
                        # Unknown/blocked: never rehold or retract blind.
                        notes.append(f"world_opaque:{snap.reason}")
                        outcome = "state_unknown"
                        break

                    # -- hookset protection: ignore early red clutter
                    if elapsed >= INITIAL_LIFT_HOLD_S:
                        # The red segment was already computed by _observe for
                        # this frame; do not run the same detector twice.
                        metrics = self._last_signal_metrics
                        red = (None if metrics is None
                               else metrics.red_segment)
                        t_red_end = time.monotonic()
                        red_detect_ms = 0.0
                        if red is not None:
                            red_clear = 0
                            if not red_active:
                                red_active = True
                                if now - last_red_event >= RED_EVENT_DEBOUNCE_S:
                                    red_events += 1
                                    last_red_event = now
                                held_s = (now - self._down_at) if self._down else 0.0
                                if held_s >= RED_ENTRY_MIN_HOLD_S:
                                    red_release_due = now      # crisp flush now
                                else:
                                    red_release_due = now + RED_HOLD_S
                                self.rec.log("red", state=Phase.REEL.value,
                                             data={"event": red_events,
                                                   "held_ms": round(held_s * 1000, 1),
                                                   "detect_ms": round(red_detect_ms, 3),
                                                   "segment": [int(v) for v in red]},
                                             seq=pkt.seq, detect_end_mono=t_red_end)
                                if red_saved < 3:
                                    red_saved += 1
                                    self._save(img, f"red_{red_events}",
                                               priority=PRIORITY_RED,
                                               overlay={"red": red,
                                                        "text": "RED tension"})
                            else:
                                if red_release_due is None:
                                    red_release_due = now + RED_HOLD_S
                        else:
                            if red_active:
                                red_clear += 1
                                if red_clear >= 1:
                                    red_active = False
                                    red_release_due = None

                held = (now - self._down_at) if self._down else 0.0
                max_hold = max(max_hold, held)

                # -- scheduled red flush (time driven, not frame driven)
                if self._down and red_release_due is not None and now >= red_release_due:
                    # The due time comes from the policy, not from the writer.
                    self._release(reason="red_flush",
                                  scheduled_up_mono=red_release_due)
                    releases += 1
                    self._sleep_release(RED_RELEASE_S)
                    # Never re-press based on the frame that triggered the
                    # release: require a newer frame and a free world.
                    probe = self._fresh(timeout=0.15)
                    if probe is not None:
                        psnap = self._observe(probe, note="red_release_probe")
                        if psnap.state == WorldState.FREE_CONFIRMED or any(
                                str(e).startswith("hud_free")
                                for e in psnap.evidence):
                            self._idle_returns += 1
                            outcome = "minigame_ended"
                            break
                        if psnap.state in (WorldState.UNKNOWN,
                                           WorldState.BLOCKED):
                            notes.append(f"world_opaque_after_red:{psnap.reason}")
                            outcome = "state_unknown"
                            break
                    if self._stop_requested():
                        outcome = "stopped"
                        break
                    if not self._press(reason="red_rehold", expected=WorldState.REELING):
                        outcome = "action_denied"
                        notes.append("red_rehold_denied")
                        break
                    holds += 1
                    red_release_due = None
                    continue

                # -- stale-frame guard / heartbeat
                stale = now - last_rx
                if stale > STREAM_LOST_S:
                    outcome = "stream_lost"
                    notes.append(f"no frame for {stale:.1f}s")
                    break
                if stale > 0.60:
                    # Do not press blind: hold is released and re-pressing waits
                    # for a frame newer than the release decision.
                    if self._down:
                        self._release(reason="stale_probe", scheduled_up_mono=now)
                        releases += 1
                        blind_releases += 1
                    paused_no_frames = True
                    time.sleep(0.02)
                    continue
                if self._down:
                    if held >= HEARTBEAT_HOLD_S:
                        self._release(reason="heartbeat",
                                      scheduled_up_mono=self._down_at + HEARTBEAT_HOLD_S)
                        releases += 1
                        self._sleep_release(HEARTBEAT_RELEASE_S)
                        probe = self._fresh(timeout=0.15)
                        if probe is not None:
                            psnap = self._observe(probe, note="heartbeat_probe")
                            if psnap.state == WorldState.FREE_CONFIRMED or any(
                                    str(e).startswith("hud_free")
                                    for e in psnap.evidence):
                                self._idle_returns += 1
                                outcome = "minigame_ended"
                                break
                            if psnap.state in (WorldState.UNKNOWN,
                                               WorldState.BLOCKED):
                                notes.append(f"world_opaque_after_hold:{psnap.reason}")
                                outcome = "state_unknown"
                                break
                        if self._stop_requested():
                            outcome = "stopped"
                            break
                        if not self._press(reason="heartbeat_rehold",
                                           expected=WorldState.REELING):
                            outcome = "action_denied"
                            notes.append("heartbeat_rehold_denied")
                            break
                        holds += 1
                        continue
                elif not paused_no_frames:
                    # Should only happen transiently; re-arm the hold.
                    if self._press(reason="rehold", expected=WorldState.REELING):
                        holds += 1
                    else:
                        outcome = "action_denied"
                        notes.append("rehold_denied")
                        break

                time.sleep(0.008)

            elapsed = time.monotonic() - t0
            final_idle = False
            toast = 0.0
            if self._last_pkt is not None:
                final_idle = self._is_idle(self._last_pkt.img)
                toast = float(self.vision.score_catch_toast(self._last_pkt.img))
            return ReelResult(outcome=outcome, red_events=red_events, frames=frames,
                              elapsed_s=elapsed, max_hold_s=max_hold, holds=holds,
                              releases=releases, blind_releases=blind_releases,
                              final_idle=final_idle, toast_score=toast, notes=notes)
        finally:
            self._release(reason="reel_end")
            self.world.set_reel_context(False)
            self.world.begin_transition("reel_end")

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
            }
            if reel.outcome in ("stopped", "stream_lost", "action_denied",
                                "state_unknown"):
                evidence = ResultEvidence(
                    stopped=(reel.outcome == "stopped"),
                    error=(reel.outcome in ("action_denied", "state_unknown")),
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
