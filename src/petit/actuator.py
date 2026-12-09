"""E04 — common touch actuator with two measurable backends.

The recovery policy must not call ``scrcpy`` or ``adb`` directly.  It asks an
actuator for a *finite* hold with an absolute deadline and receives an explicit
execution result.  Two implementations are provided so V03 can compare them:

Backend A — :class:`ScrcpyActuator`
    Keeps the existing scrcpy control socket.  DOWN and UP travel over
    Tailscale.  The actuator adds a host-side watchdog, a single-contact lock,
    expiry checks, priority release and a best-effort UP on transport failure.
    It **cannot** guarantee a release after the VPS loses the link: when the
    control socket is gone there is no path to the device.  V03 measures that
    limitation instead of hiding it.

Backend B — :class:`LocalAndroidActuator`
    Runs ``petit.e04.E04Touch`` under ``app_process`` on the tablet.  A single
    command asks the helper for one finite pulse; the helper injects DOWN,
    waits with ``SystemClock.uptimeMillis`` and injects UP locally.  It
    acknowledges DOWN/UP, rejects a second in-flight pulse, enforces a hard
    maximum, releases on CANCEL/STOP/stdin EOF and reports its own Android
    uptime stamps.  It does **not** claim that the foreground app received or
    reacted to the event; V03 measures that in the neutral receiver.

Neither backend's transport return is treated as receiver confirmation.
``ExecutionResult.delivery`` makes the distinction explicit:

* ``transport_sent``   — the VPS wrote/sent the scrcpy control message.
* ``helper_accepted``  — the Android helper's InputManager call returned true.
* ``android_observed`` — only the neutral V03 app can report this, and it is
  attached by the measurement harness, never invented by the actuator.
"""
from __future__ import annotations

import math
import os
import queue
import secrets
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable

from .clock_sync import (ClockSample, ClockSync, ClockSyncError,
                         estimate_clock_sync)


class BackendId(StrEnum):
    SCRCPY_REMOTE = "a_scrcpy_remote"
    ANDROID_LOCAL = "b_android_local"


class ExecutionStatus(StrEnum):
    ACCEPTED = "accepted"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ALREADY_COMPLETED = "already_completed"
    REJECTED = "rejected"
    BUSY = "busy"
    EXPIRED = "expired"
    TRANSPORT_ERROR = "transport_error"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class ContactState(StrEnum):
    UP = "up"
    DOWN = "down"
    UNKNOWN = "unknown"


class ActuatorError(RuntimeError):
    def __init__(self, reason: str, *, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class GeometryRef:
    width: int
    height: int
    geometry_id: str
    session_id: str
    epoch_id: str = ""

    def as_dict(self) -> dict:
        return {"width": self.width, "height": self.height,
                "geometry_id": self.geometry_id,
                "session_id": self.session_id, "epoch_id": self.epoch_id}


@dataclass
class ExecutionResult:
    action_id: str
    backend: str
    kind: str                     # down | up | force_release | tap
    status: ExecutionStatus
    submitted_mono: float
    finished_mono: float
    reason: str = ""
    detail: str = ""
    delivery: str = "not_delivered"
    contact_state: ContactState = ContactState.UNKNOWN
    android_down_ms: int | None = None
    android_up_ms: int | None = None
    requested_ms: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in (ExecutionStatus.ACCEPTED,
                               ExecutionStatus.COMPLETED,
                               ExecutionStatus.CANCELLED,
                               ExecutionStatus.ALREADY_COMPLETED)

    @property
    def released(self) -> bool:
        return (self.kind in ("up", "force_release", "tap")
                and self.status in (ExecutionStatus.COMPLETED,
                                    ExecutionStatus.CANCELLED,
                                    ExecutionStatus.ALREADY_COMPLETED)
                and self.contact_state == ContactState.UP)

    def as_dict(self) -> dict:
        return {
            "action_id": self.action_id,
            "backend": self.backend,
            "kind": self.kind,
            "status": self.status.value,
            "reason": self.reason,
            "detail": self.detail,
            "delivery": self.delivery,
            "contact_state": self.contact_state.value,
            "submitted_mono": round(self.submitted_mono, 6),
            "finished_mono": round(self.finished_mono, 6),
            "host_elapsed_ms": round(
                max(0.0, self.finished_mono - self.submitted_mono) * 1000.0, 3),
            "android_down_ms": self.android_down_ms,
            "android_up_ms": self.android_up_ms,
            "android_duration_ms": (
                None if self.android_down_ms is None or self.android_up_ms is None
                else self.android_up_ms - self.android_down_ms),
            "requested_ms": self.requested_ms,
            "extra": self.extra,
        }


def _geometry_from_client(client: Any) -> GeometryRef:
    grabber = getattr(client, "grabber", None)
    geom = getattr(grabber, "geometry", None) if grabber is not None else None
    info = getattr(client, "info", None)
    width = int(getattr(geom, "width", 0) or getattr(info, "width", 0) or 0)
    height = int(getattr(geom, "height", 0) or getattr(info, "height", 0) or 0)
    geometry_id = str(getattr(geom, "geometry_id", "") or
                      f"{width}x{height}")
    session_id = str(getattr(client, "session_id", "") or "unknown-session")
    epoch_id = str(getattr(geom, "epoch_id", "") or "")
    return GeometryRef(width or 1024, height or 640, geometry_id,
                       session_id, epoch_id)


class TouchActuator:
    """Interface consumed by the recovery policy and the live session."""

    backend = "abstract"
    capabilities: dict = {}

    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def begin_hold(self, x: float, y: float, *, duration_ms: int,
                   action_id: str, deadline_mono: float,
                   reason: str = "hold") -> ExecutionResult:
        raise NotImplementedError

    def end_hold(self, action_id: str, *, reason: str = "release",
                 deadline_mono: float | None = None,
                 cancel: bool = True) -> ExecutionResult:
        raise NotImplementedError

    def force_release(self, reason: str = "force_release") -> ExecutionResult:
        raise NotImplementedError

    def tap(self, x: float, y: float, *, hold_ms: int = 60,
            action_id: str | None = None) -> ExecutionResult:
        raise NotImplementedError

    def update_geometry(self, geometry: GeometryRef) -> None:
        raise NotImplementedError

    def health(self) -> dict:
        return {"backend": self.backend, "ok": True}


# ---------------------------------------------------------------------------
# Backend A — scrcpy remote, sanitised
# ---------------------------------------------------------------------------
class ScrcpyActuator(TouchActuator):
    backend = BackendId.SCRCPY_REMOTE.value
    capabilities = {
        "finite_deadline": True,
        "owner_lock": True,
        "cancel": "host_up",
        "release_on_disconnect": "not_guaranteed",
        "delivery": "transport_sent",
        "android_timing": False,
    }

    def __init__(self, client: Any, *, max_pulse_ms: int = 1500,
                 release_grace_ms: int = 120,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.client = client
        self.max_pulse_ms = int(max_pulse_ms)
        self.release_grace_ms = int(release_grace_ms)
        self._clock = clock
        self._lock = threading.RLock()
        self._geometry = _geometry_from_client(client)
        self._down = False
        self._down_at = 0.0
        self._x = 0.0
        self._y = 0.0
        self._action_id: str | None = None
        self._requested_ms = 0
        self._watchdog: threading.Thread | None = None
        self._watchdog_stop = threading.Event()
        self._watchdog_fired = False
        self._last_result: ExecutionResult | None = None
        self._fault = ""

    def open(self) -> None:
        self.update_geometry(_geometry_from_client(self.client))

    def close(self) -> None:
        self.force_release("actuator_close")
        self._watchdog_stop.set()
        watchdog = self._watchdog
        if watchdog is not None and watchdog.is_alive():
            watchdog.join(timeout=1.0)

    def update_geometry(self, geometry: GeometryRef) -> None:
        with self._lock:
            self._geometry = geometry

    def _validate(self, deadline_mono: float | None = None) -> None:
        if deadline_mono is not None and self._clock() > deadline_mono:
            raise ActuatorError("expired", detail="action deadline passed before DOWN")
        if not getattr(self.client, "capture_ready", True):
            raise ActuatorError("capture_not_ready")
        state = getattr(self.client, "stream_state", "live")
        if state not in ("live", "starting"):
            raise ActuatorError("stream_invalid", detail=str(state))
        live = _geometry_from_client(self.client)
        if (self._geometry.geometry_id
                and live.geometry_id != self._geometry.geometry_id):
            raise ActuatorError("geometry_changed",
                                detail=f"{self._geometry.geometry_id} -> "
                                       f"{live.geometry_id}")
        if (self._geometry.session_id
                and live.session_id != self._geometry.session_id):
            raise ActuatorError("session_changed")

    def begin_hold(self, x: float, y: float, *, duration_ms: int,
                   action_id: str, deadline_mono: float,
                   reason: str = "hold") -> ExecutionResult:
        now = self._clock()
        with self._lock:
            if self._down:
                return ExecutionResult(action_id, self.backend, "down",
                                       ExecutionStatus.BUSY, now, now,
                                       reason=reason,
                                       detail="contact already owned",
                                       contact_state=ContactState.DOWN)
            if duration_ms < 1 or duration_ms > self.max_pulse_ms:
                return ExecutionResult(action_id, self.backend, "down",
                                       ExecutionStatus.REJECTED, now, now,
                                       reason=reason,
                                       detail=f"duration {duration_ms}ms outside "
                                              f"1..{self.max_pulse_ms}ms",
                                       contact_state=ContactState.UP)
            try:
                self._validate(deadline_mono)
            except ActuatorError as exc:
                return ExecutionResult(action_id, self.backend, "down",
                                       ExecutionStatus.EXPIRED
                                       if exc.reason == "expired"
                                       else ExecutionStatus.REJECTED,
                                       now, self._clock(), reason=reason,
                                       detail=exc.reason,
                                       contact_state=ContactState.UP)
            try:
                self.client.hold_start(x, y)
            except Exception as exc:  # transport failure: never claim DOWN
                self._fault = f"down:{exc}"
                return ExecutionResult(action_id, self.backend, "down",
                                       ExecutionStatus.TRANSPORT_ERROR,
                                       now, self._clock(), reason=reason,
                                       detail=str(exc),
                                       contact_state=ContactState.UNKNOWN)
            self._down = True
            self._down_at = now
            self._x, self._y = float(x), float(y)
            self._action_id = action_id
            self._requested_ms = int(duration_ms)
            self._watchdog_fired = False
            self._start_watchdog(duration_ms)
            return ExecutionResult(action_id, self.backend, "down",
                                   ExecutionStatus.ACCEPTED, now, now,
                                   reason=reason, delivery="transport_sent",
                                   contact_state=ContactState.DOWN,
                                   android_down_ms=None,
                                   requested_ms=duration_ms,
                                   extra={"watchdog_ms": duration_ms +
                                          self.release_grace_ms})

    def _start_watchdog(self, duration_ms: int) -> None:
        self._watchdog_stop = threading.Event()
        stop = self._watchdog_stop

        def _watch() -> None:
            delay = max(0.0, duration_ms / 1000.0 + self.release_grace_ms / 1000.0)
            if stop.wait(delay):
                return
            with self._lock:
                if not self._down:
                    return
                self._watchdog_fired = True
            # Mark the policy deadline first; release outside the lock.
            self.force_release("watchdog")

        self._watchdog = threading.Thread(target=_watch, name="e04-scrcpy-watchdog",
                                          daemon=True)
        self._watchdog.start()

    def end_hold(self, action_id: str, *, reason: str = "release",
                 deadline_mono: float | None = None,
                 cancel: bool = True) -> ExecutionResult:
        # ``cancel`` is meaningful for the local backend: a normal segment
        # completion must wait for the helper's own UP rather than racing it
        # with a CANCEL.  scrcpy has no local timer, so its UP is always sent.
        now = self._clock()
        with self._lock:
            if not self._down or self._action_id != action_id:
                previous = self._last_result
                if previous is not None and previous.action_id == action_id:
                    return previous
                return ExecutionResult(action_id, self.backend, "up",
                                       ExecutionStatus.ALREADY_COMPLETED,
                                       now, now, reason=reason,
                                       detail="no active contact for action",
                                       contact_state=ContactState.UP)
            x, y = self._x, self._y
            self._watchdog_stop.set()
            try:
                self.client.hold_end(x, y)
                status = ExecutionStatus.COMPLETED
                detail = "UP sent over the scrcpy control socket"
                contact = ContactState.UP
                delivery = "transport_sent"
            except Exception as exc:
                status = ExecutionStatus.TRANSPORT_ERROR
                detail = str(exc)
                contact = ContactState.UNKNOWN
                delivery = "not_delivered"
                self._fault = f"up:{exc}"
            result = ExecutionResult(action_id, self.backend, "up", status,
                                     now, self._clock(), reason=reason,
                                     detail=detail, delivery=delivery,
                                     contact_state=contact,
                                     requested_ms=self._requested_ms,
                                     extra={"watchdog_fired": self._watchdog_fired})
            self._down = False
            self._action_id = None
            self._last_result = result
            return result

    def force_release(self, reason: str = "force_release") -> ExecutionResult:
        with self._lock:
            action_id = self._action_id or "force"
            if not self._down:
                now = self._clock()
                return ExecutionResult(action_id, self.backend,
                                       "force_release",
                                       ExecutionStatus.ALREADY_COMPLETED,
                                       now, now, reason=reason,
                                       contact_state=ContactState.UP)
            x, y = self._x, self._y
            self._watchdog_stop.set()
            try:
                self.client.hold_end(x, y)
                status = ExecutionStatus.COMPLETED
                detail = "UP sent on force release"
                contact = ContactState.UP
                delivery = "transport_sent"
            except Exception as exc:
                status = ExecutionStatus.TRANSPORT_ERROR
                detail = str(exc)
                contact = ContactState.UNKNOWN
                delivery = "not_delivered"
                self._fault = f"force:{exc}"
            result = ExecutionResult(action_id, self.backend, "force_release",
                                     status, self._clock(), self._clock(),
                                     reason=reason, detail=detail,
                                     delivery=delivery, contact_state=contact,
                                     requested_ms=self._requested_ms,
                                     extra={"watchdog_fired": self._watchdog_fired})
            self._down = False
            self._action_id = None
            self._last_result = result
            return result

    def tap(self, x: float, y: float, *, hold_ms: int = 60,
            action_id: str | None = None) -> ExecutionResult:
        aid = action_id or f"tap-{secrets.token_hex(4)}"
        down = self.begin_hold(x, y, duration_ms=max(1, hold_ms),
                               action_id=aid, deadline_mono=self._clock() + 0.6,
                               reason="tap")
        if not down.ok:
            return down
        time.sleep(max(0.0, hold_ms / 1000.0))
        return self.end_hold(aid, reason="tap")

    def health(self) -> dict:
        with self._lock:
            return {"backend": self.backend, "ok": not self._fault,
                    "fault": self._fault, "down": self._down,
                    "geometry": self._geometry.as_dict(),
                    "capacity": self.capabilities}


# ---------------------------------------------------------------------------
# Backend B — local Android finite pulse helper
# ---------------------------------------------------------------------------
class LocalAndroidActuator(TouchActuator):
    backend = BackendId.ANDROID_LOCAL.value
    capabilities = {
        "finite_deadline": True,
        "owner_lock": True,
        "cancel": "cancel_ack",
        "release_on_disconnect": "helper_eof_and_local_deadline",
        "delivery": "helper_accepted",
        "android_timing": True,
        "max_in_flight": 1,
        "clock_sync": "bounded_ping_pong_interval",
        "expiry_authority": "android_uptime",
        "expiry_checked_before_down": True,
        "pending_cancel": True,
    }

    def __init__(self, serial: str | None, *, jar: Path | str,
                 remote_jar: str = "/data/local/tmp/e04touch.jar",
                 max_pulse_ms: int = 1500,
                 startup_timeout_s: float = 10.0,
                 ack_timeout_s: float = 2.0,
                 clock: Callable[[], float] = time.monotonic,
                 adb: str = "adb",
                 clock_max_uncertainty_ms: float = 300.0,
                 clock_drift_ppm: float = 500.0,
                 clock_sync_samples: int = 3,
                 clock_sync_timeout_s: float = 2.0,
                 clock_sync_max_age_s: float = 30.0,
                 max_validity_lead_ms: int = 5000,
                 spawn: Callable[[GeometryRef], subprocess.Popen] | None = None,
                 ) -> None:
        self.serial = serial
        self.jar = Path(jar)
        self.remote_jar = remote_jar
        self.max_pulse_ms = int(max_pulse_ms)
        self.startup_timeout_s = float(startup_timeout_s)
        self.ack_timeout_s = float(ack_timeout_s)
        self._clock = clock
        self._adb = adb
        self.clock_max_uncertainty_ms = float(clock_max_uncertainty_ms)
        self.clock_drift_ppm = float(clock_drift_ppm)
        self.clock_sync_samples = max(1, int(clock_sync_samples))
        self.clock_sync_timeout_s = float(clock_sync_timeout_s)
        self.clock_sync_max_age_s = float(clock_sync_max_age_s)
        self.max_validity_lead_ms = int(max_validity_lead_ms)
        self._spawn = spawn
        self.token = secrets.token_hex(8)
        self._geometry: GeometryRef | None = None
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._cond = threading.Condition()
        self._active_id: str | None = None
        self._active_requested_ms = 0
        self._active_expiry_ms: int | None = None
        self._active_uncertainty_ms: int | None = None
        self._active_clock: dict[str, Any] = {}
        self._down_result: ExecutionResult | None = None
        self._up_results: dict[str, ExecutionResult] = {}
        self._rejects: dict[str, str] = {}
        self._eof = False
        self._fault = ""
        self._ready = False
        self._pid: int | None = None
        self._sdk: int | None = None
        self._android_down_ms: int | None = None
        self._wire_next = 1
        self._wire_to_action: dict[str, str] = {}
        self._action_to_wire: dict[str, str] = {}
        # Clock relation, bound to this helper process/token.  It is never
        # reused after a restart or across a different token.
        self._clock_sync: ClockSync | None = None
        self._clock_sync_at: float | None = None
        self._ping_next = 1
        self._ping_t0: dict[str, float] = {}
        self._pong_samples: list[ClockSample] = []
        self._protocol: str | None = None
        self._helper_max_uncertainty_ms: int | None = None
        self._helper_max_validity_lead_ms: int | None = None

    # -- lifecycle --------------------------------------------------------
    def _cmd(self, *args: str) -> list[str]:
        cmd = [self._adb]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += list(args)
        return cmd

    def open(self) -> None:
        if self._spawn is not None:
            # Offline/test seam: no adb and no device.  The caller supplies
            # geometry; the helper contract is otherwise identical.
            geom = self._geometry or GeometryRef(
                1024, 640, "offline:1024x640", "offline")
        else:
            if not self.jar.exists():
                raise ActuatorError("missing_helper_jar", detail=str(self.jar))
            if shutil.which(self._adb) is None:
                raise ActuatorError("adb_not_found", detail=self._adb)
            subprocess.run(self._cmd("push", str(self.jar), self.remote_jar),
                           check=True, capture_output=True, timeout=30)
            geom = self._geometry if self._geometry is not None else self._device_geometry()
        if self._spawn is not None:
            proc = self._spawn(geom)
        else:
            cmd = self._cmd("shell", f"CLASSPATH={self.remote_jar}",
                            "app_process", "/", "petit.e04.E04Touch",
                            self.token, str(geom.width), str(geom.height),
                            str(self.max_pulse_ms),
                            str(int(self.clock_max_uncertainty_ms)),
                            str(int(self.max_validity_lead_ms)))
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1)
        self._proc = proc
        self._reader = threading.Thread(target=self._read_loop,
                                        name="e04-local-reader", daemon=True)
        self._reader.start()
        line = self._next_line(self.startup_timeout_s)
        if line is None:
            self._kill()
            raise ActuatorError("helper_start_timeout",
                                detail="no READY from E04Touch")
        parts = line.split()
        if len(parts) < 11 or parts[1] != "READY":
            self._kill()
            raise ActuatorError(
                "helper_protocol_mismatch",
                detail="E04.1 requires protocol v2 READY: " + line[:200])
        if parts[2] != self.token:
            self._kill()
            raise ActuatorError("helper_token_mismatch")
        if parts[8] != "2":
            self._kill()
            raise ActuatorError("helper_protocol_mismatch",
                                detail=f"helper protocol {parts[8]!r}, need v2")
        self._protocol = parts[8]
        self._pid = int(parts[6]) if parts[6].isdigit() else None
        self._sdk = int(parts[7]) if parts[7].isdigit() else None
        self._helper_max_uncertainty_ms = (
            int(parts[9]) if parts[9].isdigit() else None)
        self._helper_max_validity_lead_ms = (
            int(parts[10]) if parts[10].isdigit() else None)
        self._geometry = GeometryRef(int(parts[3]), int(parts[4]),
                                     geom.geometry_id, geom.session_id,
                                     geom.epoch_id)
        # Protocol lines are queued; drain the READY-only stream.
        self._reader_thread_dispatch()
        self._ready = True
        try:
            self._sync_clock()
        except ClockSyncError as exc:
            self._ready = False
            self._kill()
            raise ActuatorError("clock_sync_failed", detail=str(exc)) from exc
        if self._clock_sync is None:
            self._ready = False
            self._kill()
            raise ActuatorError("clock_sync_failed",
                                detail="no bounded clock relation")

    def _device_geometry(self) -> GeometryRef:
        out = subprocess.run(self._cmd("shell", "wm", "size"),
                             check=True, capture_output=True, text=True,
                             timeout=10).stdout
        width, height = 1024, 640
        for line in out.splitlines():
            if ":" in line and "x" in line.split(":")[-1]:
                try:
                    w, h = line.split(":")[-1].strip().split("x")
                    width, height = int(w), int(h)
                except ValueError:
                    pass
        return GeometryRef(width, height, f"wm:{width}x{height}", "local")

    def _next_line(self, timeout: float) -> str | None:
        try:
            return self._lines.get(timeout=max(0.01, timeout))
        except queue.Empty:
            return None

    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._lines.put(None)
            return
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if line:
                # The queue is only used to wait for READY during open().
                # Once the helper is ready, dispatch directly so a long
                # session cannot accumulate every ACK in an unused queue.
                if not self._ready:
                    self._lines.put(line)
                self._dispatch(line)
        with self._cond:
            self._eof = True
            self._cond.notify_all()
        self._lines.put(None)

    def _reader_thread_dispatch(self) -> None:
        """Consume any non-protocol startup noise without blocking."""
        while True:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                return
            if line is None:
                continue
            self._dispatch(line)

    def _sync_clock(self) -> ClockSync:
        """Estimate a bounded host->Android offset with PING/PONG.

        Three exchanges are written back-to-back.  The intersection of their
        individual bounds is conservative even when the path is asymmetric.
        No touch command is sent by this method.
        """
        pings: list[str] = []
        with self._cond:
            self._pong_samples = []
            self._ping_t0.clear()
        for _ in range(self.clock_sync_samples):
            with self._cond:
                ping_id = str(self._ping_next)
                self._ping_next += 1
                t0 = self._clock()
                self._ping_t0[ping_id] = t0
            if not self._send(f"PING {self.token} {ping_id}"):
                raise ClockSyncError("clock_ping_send_failed")
            pings.append(ping_id)
        deadline = self._clock() + self.clock_sync_timeout_s
        with self._cond:
            while len(self._pong_samples) < len(pings):
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._cond.wait(min(0.05, remaining))
            samples = list(self._pong_samples)
        if len(samples) < len(pings):
            raise ClockSyncError(
                "clock_pong_timeout",
                detail=f"{len(samples)}/{len(pings)} PONG received")
        sync = estimate_clock_sync(
            samples, drift_ppm=self.clock_drift_ppm,
            max_uncertainty_ms=self.clock_max_uncertainty_ms)
        helper_limit = self._helper_max_uncertainty_ms
        if helper_limit is not None and sync.uncertainty_ms > helper_limit:
            raise ClockSyncError(
                "clock_helper_limit_exceeded",
                detail=f"{sync.uncertainty_ms}ms > helper {helper_limit}ms")
        with self._cond:
            self._clock_sync = sync
            self._clock_sync_at = self._clock()
        return sync

    def _ensure_clock_sync(self, now: float) -> ClockSync:
        with self._cond:
            sync = self._clock_sync
            synced_at = self._clock_sync_at
        if (sync is not None and synced_at is not None
                and now - synced_at <= self.clock_sync_max_age_s):
            return sync
        if not self._ready:
            raise ClockSyncError("clock_helper_not_ready")
        return self._sync_clock()

    def clock_status(self) -> dict:
        with self._cond:
            sync = self._clock_sync
            at = self._clock_sync_at
        if sync is None:
            return {"valid": False, "reason": "not_synchronised"}
        now = self._clock()
        return {
            "valid": (at is not None
                      and now - at <= self.clock_sync_max_age_s),
            "age_s": None if at is None else round(now - at, 6),
            "max_age_s": self.clock_sync_max_age_s,
            "uncertainty_ms": sync.uncertainty_ms,
            "rtt_min_ms": round(sync.rtt_min_s * 1000.0, 3),
            "drift_ppm": sync.drift_ppm,
            "samples": len(sync.samples),
            "theta_lower_s": round(sync.theta_lower_s, 9),
            "theta_upper_s": round(sync.theta_upper_s, 9),
        }

    def _expiry_for_deadline(self, now: float, deadline_mono: float
                             ) -> tuple[int, int, ClockSync, int]:
        """Return (android_expiry_ms, uncertainty_ms, sync, now_hi_ms).

        Raises ``ClockSyncError`` when the relation cannot accredit the
        command.  The returned expiry is conservative: if Android has not
        passed it, the host deadline has not passed either.
        """
        sync = self._ensure_clock_sync(now)
        now_lo_ms, now_hi_ms = sync.android_now_bounds_ms(now)
        expiry = sync.android_deadline_ms(deadline_mono)
        uncertainty = sync.uncertainty_ms_at(now)
        if uncertainty > int(self.clock_max_uncertainty_ms):
            raise ClockSyncError(
                "clock_uncertainty_too_large",
                detail=f"{uncertainty}ms > {int(self.clock_max_uncertainty_ms)}ms")
        # Even the latest plausible Android "now" must still be strictly
        # before the conservative deadline.  Otherwise the command may
        # already be expired before it is even written.
        if expiry <= now_hi_ms + 1:
            raise ClockSyncError(
                "deadline_within_clock_uncertainty",
                detail=f"expiry={expiry}ms now_hi={now_hi_ms}ms")
        # The helper rejects deadlines beyond its bounded lead.  Check with
        # the *earliest* plausible Android now so the host never sends a
        # command the device would have to refuse.
        if expiry - now_lo_ms > self.max_validity_lead_ms:
            raise ClockSyncError(
                "validity_lead_too_long",
                detail=f"lead={expiry - now_lo_ms}ms > "
                       f"{self.max_validity_lead_ms}ms")
        return expiry, uncertainty, sync, now_hi_ms

    def _dispatch(self, line: str) -> None:
        if not line.startswith("E04 "):
            return
        parts = line.split()
        kind = parts[1] if len(parts) > 1 else ""
        if kind == "PONG":
            # E04 PONG <android_uptime_ms> <active> <ping_id>
            if len(parts) < 5:
                return
            try:
                android_ms = int(parts[2])
                ping_id = parts[4]
            except (IndexError, ValueError):
                return
            with self._cond:
                t0 = self._ping_t0.pop(ping_id, None)
                if t0 is not None:
                    try:
                        sample = ClockSample(
                            ping_id=ping_id, host_sent_mono=t0,
                            host_recv_mono=self._clock(),
                            android_uptime_ms=android_ms)
                    except ClockSyncError as exc:
                        # A malformed PONG must not kill the reader thread.
                        self._fault = f"clock_sample:{exc}"
                    else:
                        self._pong_samples.append(sample)
                    self._cond.notify_all()
        elif kind == "CANCELLED":
            # A pending pulse was removed before it could create contact.
            # The host must not wait for an UP in that case.
            try:
                aid = self._action_from_id(parts[2])
            except (IndexError, ValueError):
                return
            detail = parts[3] if len(parts) > 3 else "pending"
            with self._cond:
                self._up_results[aid] = ExecutionResult(
                    aid, self.backend, "up", ExecutionStatus.CANCELLED,
                    self._clock(), self._clock(), reason="cancelled_pending",
                    detail=f"helper cancelled pending pulse ({detail})",
                    delivery="helper_accepted",
                    contact_state=ContactState.UP,
                    requested_ms=self._active_requested_ms,
                    extra={"helper_reason": detail, "contact_created": False})
                if self._down_result is None:
                    # A begin_hold() caller must stop waiting: no contact was
                    # created, so no DOWN ack will ever arrive.
                    self._down_result = ExecutionResult(
                        aid, self.backend, "down", ExecutionStatus.CANCELLED,
                        self._clock(), self._clock(),
                        reason="cancelled_pending",
                        detail="cancelled before DOWN",
                        contact_state=ContactState.UP,
                        extra={"helper_reason": detail,
                               "contact_created": False})
                if self._active_id == aid:
                    self._active_id = None
                self._cond.notify_all()
        elif kind == "DOWN":
            try:
                aid = self._action_from_id(parts[2])
                down_ms = int(parts[3])
                ok = parts[4] == "true"
                req = int(parts[5])
            except (IndexError, ValueError):
                return
            with self._cond:
                self._android_down_ms = down_ms
                if ok:
                    self._down_result = ExecutionResult(
                        aid, self.backend, "down", ExecutionStatus.ACCEPTED,
                        self._clock(), self._clock(), delivery="helper_accepted",
                        contact_state=ContactState.DOWN,
                        android_down_ms=down_ms, requested_ms=req,
                        extra=dict(self._active_clock))
                else:
                    self._down_result = ExecutionResult(
                        aid, self.backend, "down", ExecutionStatus.REJECTED,
                        self._clock(), self._clock(),
                        detail="InputManager refused DOWN",
                        contact_state=ContactState.UP, android_down_ms=down_ms,
                        requested_ms=req, extra=dict(self._active_clock))
                self._cond.notify_all()
        elif kind == "UP":
            try:
                aid = self._action_from_id(parts[2])
                down_ms = int(parts[3])
                up_ms = int(parts[4])
                reason = parts[5]
                ok = parts[6] == "true"
            except (IndexError, ValueError):
                return
            status = (ExecutionStatus.COMPLETED if ok
                      else ExecutionStatus.TRANSPORT_ERROR)
            with self._cond:
                self._up_results[aid] = ExecutionResult(
                    aid, self.backend, "up", status, self._clock(), self._clock(),
                    reason=reason,
                    detail="helper injected UP" if ok else "InputManager refused UP",
                    delivery="helper_accepted" if ok else "not_delivered",
                    contact_state=ContactState.UP if ok else ContactState.UNKNOWN,
                    android_down_ms=down_ms, android_up_ms=up_ms,
                    requested_ms=self._active_requested_ms,
                    extra={"helper_reason": reason})
                self._active_id = None
                self._cond.notify_all()
        elif kind in ("REJECT", "BUSY"):
            try:
                aid = self._action_from_id(parts[2])
            except (IndexError, ValueError):
                aid = "unknown"
            with self._cond:
                self._rejects[aid] = kind + (":" + parts[3] if len(parts) > 3 else "")
                self._cond.notify_all()
        elif kind == "FATAL":
            self._fault = line
            with self._cond:
                self._cond.notify_all()
        elif kind == "BYE":
            self._eof = True
            with self._cond:
                self._cond.notify_all()

    def _new_wire_id(self, action_id: str) -> str:
        with self._cond:
            wire = str(self._wire_next)
            self._wire_next += 1
            self._wire_to_action[wire] = action_id
            self._action_to_wire[action_id] = wire
            return wire

    def _action_from_id(self, raw: str) -> str:
        # The helper protocol uses numeric ids; the actuator keeps the E03
        # action identity in its own map so logs remain readable.
        with self._cond:
            return self._wire_to_action.get(raw, raw)

    def _send(self, line: str) -> bool:
        proc = self._proc
        if proc is None or proc.stdin is None or self._eof:
            return False
        try:
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
            return True
        except (BrokenPipeError, OSError) as exc:
            self._fault = f"send:{exc}"
            self._eof = True
            return False

    def update_geometry(self, geometry: GeometryRef) -> None:
        with self._cond:
            self._geometry = geometry

    def begin_hold(self, x: float, y: float, *, duration_ms: int,
                   action_id: str, deadline_mono: float,
                   reason: str = "hold") -> ExecutionResult:
        now = self._clock()
        if not self._ready or self._eof:
            return ExecutionResult(action_id, self.backend, "down",
                                   ExecutionStatus.TRANSPORT_ERROR, now, now,
                                   reason=reason, detail="helper not running",
                                   contact_state=ContactState.UNKNOWN)
        if duration_ms < 1 or duration_ms > self.max_pulse_ms:
            return ExecutionResult(action_id, self.backend, "down",
                                   ExecutionStatus.REJECTED, now, now,
                                   reason=reason, detail="duration out of bounds",
                                   contact_state=ContactState.UP)
        if now > deadline_mono:
            return ExecutionResult(action_id, self.backend, "down",
                                   ExecutionStatus.EXPIRED, now, now,
                                   reason=reason, detail="deadline passed",
                                   contact_state=ContactState.UP)
        try:
            expiry_ms, uncertainty_ms, sync, now_hi_ms = (
                self._expiry_for_deadline(now, deadline_mono))
        except ClockSyncError as exc:
            return ExecutionResult(
                action_id, self.backend, "down", ExecutionStatus.EXPIRED,
                now, self._clock(), reason=reason,
                detail=f"clock cannot accredit pulse: {exc}",
                contact_state=ContactState.UP,
                extra={"clock": exc.reason, "clock_detail": exc.detail,
                       "clock_status": self.clock_status()})
        clock_extra = {
            "clock_expiry_android_ms": expiry_ms,
            "clock_uncertainty_ms": uncertainty_ms,
            "clock_now_hi_ms": now_hi_ms,
            "clock_sync": sync.as_dict(),
        }
        with self._cond:
            if self._active_id is not None:
                return ExecutionResult(action_id, self.backend, "down",
                                       ExecutionStatus.BUSY, now, now,
                                       reason=reason, detail="pulse in flight",
                                       contact_state=ContactState.DOWN)
            if self._geometry is not None:
                if not (0 <= x < self._geometry.width
                        and 0 <= y < self._geometry.height):
                    return ExecutionResult(action_id, self.backend, "down",
                                           ExecutionStatus.REJECTED, now, now,
                                           reason=reason, detail="coordinates "
                                           "outside geometry",
                                           contact_state=ContactState.UP)
            self._active_id = action_id
            self._active_requested_ms = int(duration_ms)
            self._active_expiry_ms = expiry_ms
            self._active_uncertainty_ms = uncertainty_ms
            self._active_clock = clock_extra
            self._down_result = None
            self._android_down_ms = None
        wire_id = self._new_wire_id(action_id)
        if not self._send(f"PULSE {self.token} {wire_id} {int(round(x))} "
                          f"{int(round(y))} {int(duration_ms)} {expiry_ms} "
                          f"{uncertainty_ms}"):
            with self._cond:
                self._active_id = None
            return ExecutionResult(action_id, self.backend, "down",
                                   ExecutionStatus.TRANSPORT_ERROR, now,
                                   self._clock(), reason=reason,
                                   detail="cannot write helper stdin",
                                   contact_state=ContactState.UNKNOWN,
                                   extra=clock_extra)
        deadline = self._clock() + self.ack_timeout_s
        with self._cond:
            while self._down_result is None and action_id not in self._rejects:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._cond.wait(min(0.05, remaining))
            result = self._down_result
            reject = self._rejects.pop(action_id, None)
        if result is not None:
            return result
        with self._cond:
            self._active_id = None
        if reject:
            if reject.startswith("BUSY"):
                status = ExecutionStatus.BUSY
            elif ("expired" in reject or "clock_unverified" in reject
                  or "clock_uncertain" in reject):
                # The helper refused to touch the screen because it could not
                # accredit the command's validity.  No contact was created.
                status = ExecutionStatus.EXPIRED
            else:
                status = ExecutionStatus.REJECTED
            return ExecutionResult(action_id, self.backend, "down",
                                   status, now, self._clock(),
                                   reason=reason, detail=reject,
                                   contact_state=ContactState.UP,
                                   extra=dict(clock_extra))
        return ExecutionResult(action_id, self.backend, "down",
                               ExecutionStatus.TIMEOUT, now, self._clock(),
                               reason=reason, detail="no DOWN ack",
                               contact_state=ContactState.UNKNOWN)

    def end_hold(self, action_id: str, *, reason: str = "release",
                 deadline_mono: float | None = None,
                 cancel: bool = True) -> ExecutionResult:
        now = self._clock()
        with self._cond:
            existing = self._up_results.pop(action_id, None)
            if existing is not None:
                return existing
            if self._active_id != action_id:
                return ExecutionResult(action_id, self.backend, "up",
                                       ExecutionStatus.ALREADY_COMPLETED,
                                       now, now, reason=reason,
                                       contact_state=ContactState.UP)
        with self._cond:
            wire_id = self._action_to_wire.get(action_id, action_id)
        if not self._send(f"CANCEL {self.token} {wire_id}"):
            return ExecutionResult(action_id, self.backend, "up",
                                   ExecutionStatus.TRANSPORT_ERROR, now,
                                   self._clock(), reason=reason,
                                   detail="cannot write CANCEL",
                                   contact_state=ContactState.UNKNOWN)
        wait_s = self.ack_timeout_s
        if deadline_mono is not None:
            wait_s = min(wait_s, max(0.05, deadline_mono - self._clock() + 0.2))
        result = self._wait_up(action_id, wait_s)
        if result is not None:
            return result
        # A timed-out cancel is not a confirmed release.
        self._fault = "cancel_timeout"
        self.force_release("cancel_timeout")
        return ExecutionResult(action_id, self.backend, "up",
                               ExecutionStatus.TIMEOUT, now, self._clock(),
                               reason=reason, detail="no UP ack after CANCEL",
                               contact_state=ContactState.UNKNOWN)

    def _wait_up(self, action_id: str, timeout: float) -> ExecutionResult | None:
        deadline = self._clock() + timeout
        with self._cond:
            while action_id not in self._up_results:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return None
                if self._eof:
                    break
                self._cond.wait(min(0.02, remaining))
            return self._up_results.pop(action_id, None)

    def force_release(self, reason: str = "force_release") -> ExecutionResult:
        now = self._clock()
        with self._cond:
            aid = self._active_id
        if aid is None:
            return ExecutionResult(aid or "force", self.backend,
                                   "force_release",
                                   ExecutionStatus.ALREADY_COMPLETED,
                                   now, now, reason=reason,
                                   contact_state=ContactState.UP)
        if self._send(f"STOP {self.token}"):
            result = self._wait_up(aid, 0.8)
            if result is not None:
                result.kind = "force_release"
                result.reason = reason
                return result
        self._kill()
        return ExecutionResult(aid, self.backend, "force_release",
                               ExecutionStatus.UNKNOWN, now, self._clock(),
                               reason=reason,
                               detail="helper killed without UP ack",
                               contact_state=ContactState.UNKNOWN)

    def tap(self, x: float, y: float, *, hold_ms: int = 60,
            action_id: str | None = None) -> ExecutionResult:
        aid = action_id or f"tap-{secrets.token_hex(4)}"
        down = self.begin_hold(x, y, duration_ms=max(1, hold_ms),
                               action_id=aid,
                               deadline_mono=self._clock() + 0.6,
                               reason="tap")
        if not down.ok:
            return down
        return self.end_hold(aid, reason="tap")

    def _kill(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass

    def close(self) -> None:
        self.force_release("actuator_close")
        if self._proc is not None:
            self._send(f"STOP {self.token}")
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
            except OSError:
                pass
            try:
                self._proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._kill()

    def health(self) -> dict:
        with self._cond:
            return {"backend": self.backend, "ok": not self._fault and not self._eof,
                    "fault": self._fault, "eof": self._eof,
                    "ready": self._ready, "pid": self._pid, "sdk": self._sdk,
                    "active": self._active_id,
                    "protocol": self._protocol,
                    "clock": self.clock_status(),
                    "geometry": None if self._geometry is None else self._geometry.as_dict(),
                    "capacity": dict(self.capabilities)}


def build_actuator(kind: str | BackendId, *, client: Any = None,
                   serial: str | None = None, jar: Path | str | None = None,
                   max_pulse_ms: int = 1500) -> TouchActuator:
    """Build one backend.  No silent fallback between A and B."""
    backend = BackendId(kind) if not isinstance(kind, BackendId) else kind
    if backend == BackendId.SCRCPY_REMOTE:
        if client is None:
            raise ActuatorError("scrcpy_client_required")
        return ScrcpyActuator(client, max_pulse_ms=max_pulse_ms)
    if backend == BackendId.ANDROID_LOCAL:
        if jar is None:
            jar = Path("artifacts/e04/build/e04touch.jar")
        return LocalAndroidActuator(serial, jar=jar,
                                    max_pulse_ms=max_pulse_ms)
    raise ActuatorError("unknown_backend", detail=str(kind))