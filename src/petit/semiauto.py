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
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Callable

import numpy as np

from .android_vision import ACTION_BTN, AndroidFishingVision, BiteHit, TOOL_BTN
from .recording import (PRIORITY_OPTIONAL, PRIORITY_RED, PRIORITY_TERMINAL,
                        AsyncConsole, RunRecorder)
from .scrcpy import ScrcpyClient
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
                       "catches": 0, "idle_returns": 0, "aborts": 0},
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

    def _press(self, *, reason: str = "hold") -> None:
        if self._down:
            return
        x, y = self._btn_xy()
        try:
            self.client.hold_start(x, y)
        except CaptureUnavailable as exc:
            # E01 safety: never inject a new contact against an expired
            # session or geometry.  Stop this attempt instead of retrying.
            self.rec.log("capture_invalid", state=self._phase.value,
                         data={"action": "down", "reason": reason,
                               "error": str(exc)})
            self.log(f"ERROR: captura no accionable ({exc.reason}); parando.")
            self._abort = True
            return
        self._down = True
        self._down_at = self._clock()
        self._down_xy = (x, y)
        self._touch_events += 1
        self.rec.log("touch", state=self._phase.value,
                     data={"action": "down", "x": round(x, 1), "y": round(y, 1),
                           "reason": reason, "seq": self._last_seq,
                           "down_mono": round(self._down_at, 6),
                           "frame_age_rel_ms": self._age_rel_ms()})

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
        try:
            self.client.hold_end(x, y)
        except CaptureUnavailable as exc:
            self.rec.log("capture_invalid", state=self._phase.value,
                         data={"action": "up", "reason": reason,
                               "error": str(exc), "release": "uncertain"})
            self.log(f"ERROR: no se pudo confirmar la liberación ({exc.reason}).")
            self._abort = True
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
        score = self.vision.tool_panel_score(pkt.img)
        while score < self.idle_threshold and time.monotonic() < deadline:
            if self._stop_requested():
                return False
            pkt = self._fresh(timeout=0.5) or pkt
            score = self.vision.tool_panel_score(pkt.img)
            time.sleep(0.05)
        self.rec.log("preflight", state=self._phase.value,
                     data={"tool_panel_score": round(score, 3),
                           "idle": score >= self.idle_threshold,
                           "frames": self.lat.frames},
                     frame=pkt.img, save=True, tag="preflight")
        if score < self.idle_threshold:
            self.log("AVISO: el HUD no parece estar en reposo. No haré nada hasta que lo esté.")
            self._set_phase(Phase.ABORT, note="hud_not_idle")
            return False
        self.log(f"HUD en reposo (panel herramienta {score:.2f}). "
                 f"Captura {pkt.img.shape[1]}x{pkt.img.shape[0]}.")
        self._set_phase(Phase.IDLE)
        return True

    # ------------------------------------------------------------- cast wait
    def _wait_manual_cast(self) -> FramePacket | None:
        """Block until the player's cast hides the tool badge."""
        self.log("LISTO. En la tablet: posiciónate, apunta y lanza la caña.")
        self.log("No toques la pantalla después de soltar: la picada y el recobrado son automáticos.")
        last_note = time.monotonic()
        idle_streak = 0
        while not self._stop_requested():
            pkt = self._fresh(timeout=0.5)
            if pkt is None:
                continue
            idle = self._is_idle(pkt.img)
            self.rec.push_ring(pkt.img, pkt.seq)
            if idle:
                idle_streak += 1
                continue
            idle_streak = 0
            self._set_phase(Phase.CASTING, note="manual_cast")
            self._save(pkt.img, "cast_manual")
            self.rec.log("cast_detected", state=Phase.CASTING.value,
                         data={"source": "manual", "tool_panel":
                               round(self.vision.tool_panel_score(pkt.img), 3)},
                         seq=pkt.seq)
            self.log("Lanzamiento detectado (el panel de herramienta se ocultó).")
            return pkt
        return None

    def _auto_cast(self) -> FramePacket | None:
        pkt = self._fresh(timeout=1.0) or self._last_pkt
        if pkt is None:
            return None
        self._set_phase(Phase.CASTING, note="auto_cast")
        x, y = self._btn_xy(pkt.img)
        self._save(pkt.img, "cast_before")
        self.rec.log("cast_start", state=Phase.CASTING.value,
                     data={"source": "auto", "x": round(x, 1), "y": round(y, 1)})
        self._press(reason="auto_cast")
        self._sleep_release(self.cast_hold_s)
        self._release(reason="auto_cast")
        self.log(f"Lanzamiento automático (hold {self.cast_hold_s:.2f}s).")
        return self._fresh(timeout=0.6) or pkt

    def _wait_landing(self, cast_pkt: FramePacket) -> tuple[float, float, float] | None:
        """Wait for the float; tolerate a miss but require the line to stay cast."""
        deadline = time.monotonic() + CAST_LANDING_TIMEOUT_S
        self._set_phase(Phase.CASTING, note="wait_landing")
        idle_streak = 0
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.4)
            if pkt is None:
                continue
            bob = self.vision.detect_bobber(pkt.img)
            if bob is not None:
                self._set_phase(Phase.WAIT_BITE, note="bobber_found")
                self.rec.log("bobber", state=Phase.WAIT_BITE.value,
                             data={"x": round(bob[0], 1), "y": round(bob[1], 1),
                                   "area": round(bob[2], 1)},
                             seq=pkt.seq)
                self._save(pkt.img, "cast_landed", priority=PRIORITY_OPTIONAL,
                           overlay={"bobber": bob, "text": "cast landed"})
                self.log(f"Flotador en ({bob[0]:.0f}, {bob[1]:.0f}). Esperando picada.")
                return bob
            if self._is_idle(pkt.img):
                idle_streak += 1
                if idle_streak >= IDLE_CONFIRM_FRAMES:
                    self._set_phase(Phase.IDLE, note="cast_cancelled")
                    self.rec.log("cast_cancelled", state=Phase.IDLE.value,
                                 data={"reason": "idle_returned_before_bobber"},
                                 seq=pkt.seq)
                    self.log("El lanzamiento se canceló (volvió el HUD).")
                    return None
            else:
                idle_streak = 0
        self._set_phase(Phase.WAIT_BITE, note="bobber_not_found")
        last = self._last_pkt
        if last is not None:
            self._save(last.img, "landing_miss")
        self.rec.log("warn", state=Phase.WAIT_BITE.value,
                     data={"warning": "bobber_not_found"})
        self.log("No vi el flotador; sigo vigilando la picadura por si el color falló.")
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
            if self._is_idle(pkt.img):
                idle_streak += 1
                if idle_streak >= IDLE_CONFIRM_FRAMES and time.monotonic() - started >= 1.0:
                    self.rec.log("cast_cancelled", state=Phase.IDLE.value,
                                 data={"reason": "idle_returned_while_waiting"},
                                 seq=pkt.seq)
                    self.log("La línea volvió al estado de reposo antes de la picadura.")
                    return None
            else:
                idle_streak = 0

            t0 = time.monotonic()
            hit = self.vision.detect_bite(pkt.img)
            detect_end = time.monotonic()
            detect_ms = (detect_end - t0) * 1000.0
            best_ms = max(best_ms, detect_ms)
            if hit is not None:
                # 1. The semantic intent is timestamped and queued *before*
                #    any optional image work.  The writer cannot move this
                #    mark: it is taken at detection end, not at disk time.
                self.rec.log("bite", state=Phase.REEL.value,
                             data={"cc": round(hit.cc, 3), "sq": round(hit.sq, 3),
                                   "scale": hit.scale, "x": hit.cx, "y": hit.cy,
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
        self._press(reason="bite_hookset")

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

                    # -- end of reel: idle HUD back (MaaPetit priority 2)
                    if elapsed >= 0.80:
                        if self._is_idle(img):
                            idle_streak += 1
                            if idle_streak >= IDLE_CONFIRM_FRAMES:
                                outcome = "caught"
                                break
                        else:
                            idle_streak = 0

                    # -- hookset protection: ignore early red clutter
                    if elapsed >= INITIAL_LIFT_HOLD_S:
                        t_red0 = time.monotonic()
                        red = self.vision.detect_red_line(img)
                        t_red_end = time.monotonic()
                        red_detect_ms = (t_red_end - t_red0) * 1000.0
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
                    # Never re-press if the last known frame shows idle.
                    probe = self._packet()
                    if probe is not None and self._is_idle(probe.img):
                        outcome = "caught"
                        break
                    if self._stop_requested():
                        outcome = "stopped"
                        break
                    self._press(reason="red_rehold")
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
                        probe = self._packet()
                        if probe is not None and self._is_idle(probe.img):
                            outcome = "caught"
                            break
                        if self._stop_requested():
                            outcome = "stopped"
                            break
                        self._press(reason="heartbeat_rehold")
                        holds += 1
                        continue
                elif not paused_no_frames:
                    # Should only happen transiently; re-arm the hold.
                    self._press(reason="rehold")
                    holds += 1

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

    # ------------------------------------------------------------- result
    def _result(self, reel: ReelResult) -> dict:
        self._set_phase(Phase.RESULT, note=reel.outcome)
        deadline = time.monotonic() + 10.0
        idle_streak = 0
        last_pkt = self._last_pkt
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.5)
            if pkt is None:
                continue
            last_pkt = pkt
            if self._is_idle(pkt.img):
                idle_streak += 1
                if idle_streak >= IDLE_CONFIRM_FRAMES:
                    break
            else:
                idle_streak = 0
        idle = last_pkt is not None and self._is_idle(last_pkt.img)
        toast = float(self.vision.score_catch_toast(last_pkt.img)) if last_pkt is not None else 0.0
        evidence = "none"
        if reel.outcome == "caught" and idle:
            evidence = "idle_hud"
        if toast >= 60.0:
            evidence = "catch_toast" if evidence == "none" else evidence + "+catch_toast"
        res = {
            "outcome": reel.outcome,
            "idle": idle,
            "toast_score": round(toast, 1),
            "evidence": evidence,
            "red_events": reel.red_events,
            "frames": reel.frames,
            "elapsed_s": round(reel.elapsed_s, 2),
            "max_hold_ms": round(reel.max_hold_s * 1000, 1),
            "holds": reel.holds,
            "releases": reel.releases,
            "blind_releases": reel.blind_releases,
        }
        self.rec.log("reel_result", state=Phase.RESULT.value, data=res,
                     seq=self._last_seq)
        if last_pkt is not None:
            self._save(last_pkt.img, f"result_{reel.outcome}",
                       priority=PRIORITY_TERMINAL,
                       overlay={"text": f"result {reel.outcome}"})
        self.log(f"Resultado: {reel.outcome} (idle={idle}, toast={toast:.0f}, "
                 f"rojo={reel.red_events}, {reel.elapsed_s:.1f}s).")
        return res

    # ------------------------------------------------------------- attempt
    def attempt(self) -> dict:
        self.summary["totals"]["attempts"] += 1
        attempt: dict = {"n": self.summary["totals"]["attempts"],
                         "started_at": round(time.time(), 3)}
        self._set_phase(Phase.IDLE)
        cast_pkt = self._auto_cast() if self.mode == "auto" else self._wait_manual_cast()
        if cast_pkt is None:
            attempt.update({"result": "stopped_before_cast"})
            return attempt
        self.summary["totals"]["casts"] += 1

        bobber = self._wait_landing(cast_pkt)
        if self._stop_requested():
            attempt.update({"result": "stopped"})
            return attempt
        if bobber is None and self._phase == Phase.IDLE:
            attempt.update({"result": "cast_cancelled"})
            return attempt

        self._set_phase(Phase.WAIT_BITE)
        bite = self._wait_bite(bobber)
        if bite is None:
            attempt.update({"result": "bite_timeout" if not self._stop_requested() else "stopped",
                            "bobber": None if bobber is None else
                            [round(bobber[0]), round(bobber[1])]})
            return attempt
        self.summary["totals"]["bites"] += 1

        reel = self._reel()
        attempt.update({"result": reel.outcome, "reel": {
            "outcome": reel.outcome, "red_events": reel.red_events,
            "frames": reel.frames, "elapsed_s": round(reel.elapsed_s, 2),
            "max_hold_ms": round(reel.max_hold_s * 1000, 1),
            "holds": reel.holds, "releases": reel.releases,
            "blind_releases": reel.blind_releases}})
        result = self._result(reel)
        attempt["outcome"] = result
        if result["evidence"] in ("idle_hud", "catch_toast", "idle_hud+catch_toast"):
            self.summary["totals"]["catches"] += 1
            self.log("CAPTURA CONFIRMADA (evidencia: HUD/tostada).")
        else:
            self.summary["totals"]["idle_returns"] += 1
        attempt["ended_at"] = round(time.time(), 3)
        self.summary["attempts"].append(attempt)
        self.summary["latency"] = self.lat.stats()
        self.rec.write_summary(self.summary)
        return attempt

    # ------------------------------------------------------------- run
    def _wait_idle_state(self, *, timeout_s: float = 120.0) -> bool:
        """Wait until the tool badge is back (line retracted / catch closed)."""
        deadline = time.monotonic() + timeout_s
        streak = 0
        while time.monotonic() < deadline and not self._stop_requested():
            pkt = self._fresh(timeout=0.5)
            if pkt is None:
                continue
            if self._is_idle(pkt.img):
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
        x, y = self._btn_xy(pkt.img)
        self.rec.log("retract", state=self._phase.value,
                     data={"x": round(x, 1), "y": round(y, 1)})
        self.client.tap(x, y, hold_s=0.08)
        self._touch_events += 1
        ok = self._wait_idle_state(timeout_s=4.0)
        self.rec.log("retract_result", data={"idle": ok})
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
