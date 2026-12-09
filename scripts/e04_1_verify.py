#!/usr/bin/env python3
"""E04.1 offline verification — expired pulses, bounded clocks, cancellation.

The verifier does not use ADB, scrcpy or a tablet.  It has two independent
parts:

1. **Device-side gate.**  The real ``E04Touch``/``PulseValidity`` Java sources
   are compiled against small Android stubs and executed on a plain JVM.  The
   scenarios send the v2 protocol over stdin and assert that expired or
   unverified pulses never reach the stub InputManager, that a pulse which
   expires while queued is rejected, and that CANCEL/STOP remove a pending
   pulse before it can create contact.

2. **Host-side clock relation.**  ``LocalAndroidActuator`` is pointed at a
   Python helper with a deliberately different clock origin, configurable
   PONG delay and configurable PULSE execution delay (through the test-only
   ``spawn`` seam).  This exercises the bounded PING/PONG estimate, refusal of
   deadlines swallowed by uncertainty, stale-offset resynchronisation, and
   cancellation before DOWN.

Run:
    PYTHONPATH=src python3 scripts/e04_1_verify.py

Only the focused checks affected by E04.1 are run; the E01–E04 verifiers remain
the regression gate for the rest of the system.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.actuator import (ActuatorError, ClockSyncError, ExecutionStatus,
                            GeometryRef, LocalAndroidActuator)
from petit.clock_sync import ClockSample, estimate_clock_sync

JAVA_HOME = Path(os.environ.get("JAVA_HOME", str(Path.home() / "tools/e04-sdk/jdk")))
JAVAC = JAVA_HOME / "bin" / "javac"
JAVA = JAVA_HOME / "bin" / "java"
OUT = ROOT / "artifacts" / "e04"
REPORT = OUT / "e04_1_report.json"

_RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    _RESULTS.append({"check": name, "ok": bool(ok),
                     "detail": detail if detail is not None else None})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


# ---------------------------------------------------------------------------
# Device-side Java harness
# ---------------------------------------------------------------------------
class JavaHelper:
    def __init__(self, *, max_pulse_ms: int = 1500,
                 max_uncertainty_ms: int = 300,
                 max_lead_ms: int = 5000,
                 clock_offset_ms: int = 0) -> None:
        self.token = "test-token"
        self.lines: list[str] = []
        cmd = [str(JAVA), f"-De04.stub.clockOffsetMs={clock_offset_ms}",
               "-cp", self._classes(), "petit.e04.E04Touch",
               self.token, "1024", "640", str(max_pulse_ms),
               str(max_uncertainty_ms), str(max_lead_ms)]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1)
        self._queue: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._queue.put(line.rstrip("\r\n"))
        self._queue.put(None)

    @staticmethod
    def _classes() -> str:
        out = OUT / "e04_1_classes"
        # Always recompile: a cached class from a previous protocol version
        # would make this regression test lie.
        if out.exists():
            import shutil
            shutil.rmtree(out)
        out.mkdir(parents=True, exist_ok=True)
        sources = list((ROOT / "tests/e04_stub/java").rglob("*.java"))
        sources += list((ROOT / "android/e04_touch/java").rglob("*.java"))
        subprocess.run([str(JAVAC), "-d", str(out), *map(str, sources)],
                       check=True, capture_output=True, text=True)
        return str(out)

    def read_line(self, timeout: float = 1.0) -> str | None:
        try:
            line = self._queue.get(timeout=max(0.001, timeout))
        except queue.Empty:
            return None
        if not line:
            return None
        self.lines.append(line)
        return line

    def read_until(self, predicate, timeout: float = 2.0) -> list[str]:
        got: list[str] = []
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            line = self.read_line(max(0.01, end - time.monotonic()))
            if line is None:
                continue
            got.append(line)
            if predicate(line):
                return got
        return got

    def send(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def ping_now(self) -> int:
        self.send(f"PING {self.token} boot")
        lines = self.read_until(lambda s: s.startswith("E04 PONG"))
        for line in lines:
            parts = line.split()
            if len(parts) >= 5 and line.startswith("E04 PONG"):
                return int(parts[2])
        raise AssertionError(f"no PONG: {lines}")

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.send(f"STOP {self.token}")
            except (BrokenPipeError, OSError):
                pass
            try:
                self.proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _inject_lines(helper: JavaHelper, x: int) -> list[str]:
    return [line for line in helper.lines
            if line.startswith("STUB_INJECT DOWN") and f"x={x}.0" in line]


def test_java_gate() -> None:
    pulse_check = subprocess.run(
        [str(JAVA), "-cp", JavaHelper._classes(), "petit.e04.PulseValidityCheck"],
        capture_output=True, text=True, timeout=20)
    check("e04_1_java_validity_boundaries",
          pulse_check.returncode == 0 and "10/10 PASS" in pulse_check.stdout,
          pulse_check.stdout.strip() or pulse_check.stderr.strip())

    helper = JavaHelper()
    try:
        ready = helper.read_line(2.0) or ""
        parts = ready.split()
        check("e04_1_helper_ready_compatible",
              ready.startswith("E04 READY") and len(parts) >= 11
              and parts[8] in ("2", "3"), ready)
        now = helper.ping_now()

        # Fresh pulse: reaches DOWN and completes locally.
        helper.send(f"PULSE {helper.token} 1 101 101 60 {now + 600} 40")
        lines = helper.read_until(lambda s: s.startswith("E04 UP 1 "), 2.0)
        joined = "\n".join(lines)
        check("e04_1_fresh_pulse_executes",
              "E04 ACCEPTED 1" in joined and "E04 DOWN 1" in joined
              and "E04 UP 1" in joined and "completed" in joined, joined)
        check("e04_1_fresh_pulse_injects_down_and_up",
              len(_inject_lines(helper, 101)) == 1
              and any("STUB_INJECT UP" in s for s in helper.lines), joined)

        # Already expired at receipt: no touch.
        now = helper.ping_now()
        helper.send(f"PULSE {helper.token} 2 202 202 60 {now - 1} 40")
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 2 "), 1.5)
        check("e04_1_expired_at_receipt_rejected",
              any("expired" in s for s in lines)
              and not _inject_lines(helper, 202), "\n".join(lines))

        # Cancel a pending pulse before it starts: no touch.
        now = helper.ping_now()
        helper.send(f"PULSE {helper.token} 5 505 305 250 {now + 1200} 40")
        helper.read_until(lambda s: s.startswith("E04 DOWN 5 "), 1.5)
        helper.send(f"PULSE {helper.token} 6 606 306 60 {now + 1200} 40")
        helper.send(f"CANCEL {helper.token} 6")
        lines = helper.read_until(lambda s: s.startswith("E04 CANCELLED 6 "), 1.5)
        check("e04_1_pending_cancel_prevents_down",
              any("pending" in s for s in lines)
              and not _inject_lines(helper, 606), "\n".join(lines))
        # Let the first pulse finish before starting the next scenario.
        helper.read_until(lambda s: s.startswith("E04 UP 5 "), 2.0)

        # Unaccredited clock: no touch.
        now = helper.ping_now()
        helper.send(f"PULSE {helper.token} 7 707 307 60 {now + 600} 999")
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 7 "), 1.5)
        check("e04_1_unverified_clock_rejected",
              any("clock_unverified" in s for s in lines)
              and not _inject_lines(helper, 707), "\n".join(lines))

        # Far-future validity beyond the bounded envelope: no touch.
        now = helper.ping_now()
        helper.send(f"PULSE {helper.token} 8 808 308 60 {now + 6000} 40")
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 8 "), 1.5)
        check("e04_1_far_validity_rejected",
              any("validity_too_far" in s for s in lines)
              and not _inject_lines(helper, 808), "\n".join(lines))

        # A CANCEL with no pending/active command leaves a tombstone: if the
        # control loop was just about to start that id, it must not inject.
        now = helper.ping_now()
        helper.send(f"CANCEL {helper.token} 77")
        helper.read_until(lambda s: s.startswith("E04 CANCELLED 77 "), 1.5)
        helper.send(f"PULSE {helper.token} 77 177 177 60 {now + 600} 40")
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 77 "), 1.5)
        check("e04_1_cancel_tombstone_blocks_concurrent_start",
              any("cancelled" in s for s in lines)
              and not _inject_lines(helper, 177), "\n".join(lines))

        # v1 PULSE has no validity fields: must never touch.
        helper.send(f"PULSE {helper.token} 9 909 309 60")
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT -1 "), 1.5)
        check("e04_1_v1_pulse_without_validity_rejected",
              any("missing_validity" in s for s in lines)
              and not _inject_lines(helper, 909), "\n".join(lines))

        # STOP releases an active contact locally.
        now = helper.ping_now()
        helper.send(f"PULSE {helper.token} 10 111 111 1000 {now + 1500} 40")
        helper.read_until(lambda s: s.startswith("E04 DOWN 10 "), 1.5)
        helper.send(f"STOP {helper.token}")
        lines = helper.read_until(lambda s: s.startswith("E04 BYE"), 2.0)
        # Drain the (already ordered) UP if the reader happened to observe
        # BYE in the same wake-up.
        for _ in range(5):
            if any(s.startswith("E04 UP 10 ") for s in helper.lines):
                break
            line = helper.read_line(0.05)
            if line:
                lines.append(line)
        check("e04_1_stop_releases_active_contact",
              any(s.startswith("E04 UP 10 ") and "stop" in s for s in helper.lines)
              and any(s.startswith("E04 BYE") for s in lines),
              "\n".join(lines))
    finally:
        helper.close()


# ---------------------------------------------------------------------------
# Host-side bounded clock / cancellation harness
# ---------------------------------------------------------------------------
@dataclass
class FakeTrace:
    path: str
    lines: list[str] = field(default_factory=list)

    def read(self) -> list[str]:
        try:
            self.lines = Path(self.path).read_text(encoding="utf-8").splitlines()
        except OSError:
            self.lines = []
        return self.lines


def _fake_helper(argv: list[str]) -> int:
    token = argv[0]
    offset_ms = int(argv[1])
    pong_delay = float(argv[2])
    pulse_delay = float(argv[3])
    expire_mode = bool(int(argv[4]))
    max_pulse = int(argv[5])
    max_unc = int(argv[6])
    max_lead = int(argv[7])
    trace_path = argv[8]
    t0 = time.monotonic()
    lock = threading.Lock()
    state = {"active": None, "pending": None, "cancel": False,
             "stop": False, "seq": 0}
    trace = open(trace_path, "a", encoding="utf-8", buffering=1)

    def android_ms() -> int:
        return int((time.monotonic() - t0) * 1000.0 + offset_ms)

    def emit(line: str) -> None:
        with lock:
            print(line, flush=True)
            trace.write("OUT " + line + "\n")

    def reject(pid: str, reason: str) -> None:
        emit(f"E04 REJECT {pid} {reason}")

    def finish(pid: str, reason: str, down_ms: int, duration: int) -> None:
        up = android_ms()
        with lock:
            state["active"] = None
            state["cancel"] = False
        emit(f"E04 UP {pid} {down_ms} {up} {reason} true")

    def execute(pid: str, x: int, y: int, duration: int, expiry: int,
                uncertainty: int) -> None:
        time.sleep(pulse_delay)
        with lock:
            if state["pending"] != pid:
                return
            state["pending"] = None
            now = android_ms()
            reason = None
            if expire_mode:
                reason = "expired"
            elif uncertainty < 0 or uncertainty > max_unc:
                reason = "clock_unverified"
            elif expiry <= 0:
                reason = "bad_validity"
            elif now >= expiry:
                reason = "expired"
            elif expiry - now > max_lead:
                reason = "validity_too_far"
            if reason is None:
                state["active"] = pid
                state["cancel"] = False
                down = android_ms()
        if reason is not None:
            reject(pid, reason)
            return
        emit(f"E04 ACCEPTED {pid} {down} {duration} {expiry}")
        emit(f"E04 DOWN {pid} {down} true {duration}")
        end = time.monotonic() + duration / 1000.0
        while time.monotonic() < end:
            with lock:
                if state["cancel"] or state["stop"]:
                    break
            time.sleep(0.002)
        with lock:
            reason = ("stop" if state["stop"]
                      else "cancelled" if state["cancel"] else "completed")
        finish(pid, reason, down, duration)

    def handle(line: str) -> None:
        trace.write("IN " + line + "\n")
        fields = line.split()
        if len(fields) < 2 or fields[1] != token:
            return
        cmd = fields[0].upper()
        if cmd == "PING":
            ping_id = fields[2] if len(fields) > 2 else "-1"
            time.sleep(pong_delay)
            with lock:
                active = state["active"] is not None
            emit(f"E04 PONG {android_ms()} {str(active).lower()} {ping_id}")
        elif cmd == "PULSE":
            if len(fields) < 8:
                reject("-1", "missing_validity")
                return
            pid, x, y, duration, expiry, uncertainty = (
                fields[2], int(fields[3]), int(fields[4]), int(fields[5]),
                int(fields[6]), int(fields[7]))
            if int(duration) < 1 or int(duration) > max_pulse:
                reject(pid, "bounds_or_duration")
                return
            now = android_ms()
            if uncertainty < 0 or uncertainty > max_unc:
                reject(pid, "clock_unverified")
                return
            if now >= expiry:
                reject(pid, "expired")
                return
            if expiry - now > max_lead:
                reject(pid, "validity_too_far")
                return
            with lock:
                if state["pending"] is not None:
                    emit(f"E04 BUSY {pid}")
                    return
                state["pending"] = pid
            threading.Thread(target=execute, args=(
                pid, x, y, duration, expiry, uncertainty), daemon=True).start()
        elif cmd == "CANCEL":
            pid = fields[2] if len(fields) > 2 else "-1"
            with lock:
                if state["pending"] is not None and (
                        pid == "-1" or state["pending"] == pid):
                    cancelled = state["pending"]
                    state["pending"] = None
                else:
                    cancelled = None
                if state["active"] is not None and (
                        pid == "-1" or state["active"] == pid):
                    state["cancel"] = True
            if cancelled is not None:
                emit(f"E04 CANCELLED {cancelled} pending")
            elif state["active"] is None:
                emit(f"E04 CANCELLED {pid} none")
        elif cmd == "STOP":
            with lock:
                state["stop"] = True
                if state["pending"] is not None:
                    cancelled = state["pending"]
                    state["pending"] = None
                else:
                    cancelled = None
                state["cancel"] = True
            if cancelled is not None:
                emit(f"E04 CANCELLED {cancelled} pending_stop")
            if state["active"] is None:
                emit("E04 BYE stop")

    print(f"E04 READY {token} 1024 640 {max_pulse} 4242 36 2 "
          f"{max_unc} {max_lead}", flush=True)
    for line in sys.stdin:
        line = line.strip()
        if line:
            handle(line)
        if state["stop"] and state["active"] is None:
            break
    return 0


class HostHarness:
    def __init__(self, *, offset_ms: int = 3_600_000,
                 pong_delay: float = 0.01, pulse_delay: float = 0.02,
                 expire_mode: bool = False,
                 clock_sync_max_age_s: float = 30.0,
                 clock_max_uncertainty_ms: float = 300.0) -> None:
        fd, self.trace_path = tempfile.mkstemp(prefix="e04_1_", suffix=".log")
        os.close(fd)
        self.trace = FakeTrace(self.trace_path)
        self.actuator: LocalAndroidActuator | None = None
        self.offset_ms = offset_ms
        self.pong_delay = pong_delay
        self.pulse_delay = pulse_delay
        self.expire_mode = expire_mode
        self.clock_sync_max_age_s = clock_sync_max_age_s
        self.clock_max_uncertainty_ms = clock_max_uncertainty_ms

    def start(self) -> LocalAndroidActuator:
        holder: dict[str, LocalAndroidActuator] = {}

        def spawn(geom: GeometryRef) -> subprocess.Popen:
            act = holder["a"]
            cmd = [sys.executable, str(Path(__file__).resolve()),
                   "--fake-helper", act.token, str(self.offset_ms),
                   str(self.pong_delay), str(self.pulse_delay),
                   "1" if self.expire_mode else "0",
                   str(act.max_pulse_ms),
                   str(int(act.clock_max_uncertainty_ms)),
                   str(act.max_validity_lead_ms), self.trace_path]
            return subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1)

        act = LocalAndroidActuator(
            None, jar=Path(__file__), spawn=spawn,
            clock_max_uncertainty_ms=self.clock_max_uncertainty_ms,
            clock_sync_max_age_s=self.clock_sync_max_age_s,
            clock_sync_timeout_s=3.0, ack_timeout_s=3.0)
        holder["a"] = act
        act.update_geometry(GeometryRef(1024, 640, "g1", "s1"))
        act.open()
        self.actuator = act
        return act

    def close(self) -> None:
        if self.actuator is not None:
            self.actuator.close()
        try:
            os.unlink(self.trace_path)
        except OSError:
            pass


def test_host_clock() -> None:
    h = HostHarness(offset_ms=3_600_000, pong_delay=0.01, pulse_delay=0.02)
    try:
        act = h.start()
        status = act.clock_status()
        check("e04_1_host_clock_bounded",
              status["valid"] and status["uncertainty_ms"] <= 300, status)
        deadline = time.monotonic() + 0.60
        down = act.begin_hold(120, 130, duration_ms=80, action_id="host-1",
                              deadline_mono=deadline, reason="offline")
        check("e04_1_host_accepts_current_pulse",
              down.ok and down.status == ExecutionStatus.ACCEPTED, down.as_dict())
        expiry = down.extra.get("clock_expiry_android_ms")
        width = int(down.extra.get("clock_uncertainty_ms") or 0)
        clock = down.extra.get("clock_sync") or {}
        theta_lo = float(clock.get("theta_lower_s", 0.0))
        validated = float(clock.get("validated_mono", deadline))
        expected = int((deadline + theta_lo
                        - abs(deadline - validated) * 500e-6) * 1000.0)
        check("e04_1_host_expiry_is_conservative_android_deadline",
              isinstance(expiry, int) and abs(expiry - expected) <= 2,
              {"expiry": expiry, "expected": expected, "width_ms": width})
        up = act.end_hold("host-1", reason="offline")
        check("e04_1_host_up_is_acknowledged",
              up.released and up.contact_state.value == "up", up.as_dict())
        trace = h.trace.read()
        check("e04_1_host_sent_v2_pulse",
              any("IN PULSE" in s and s.count(" ") >= 8 for s in trace),
              [s for s in trace if "IN PULSE" in s][:2])
    finally:
        h.close()

    # A deadline swallowed by the clock uncertainty must abstain.
    h = HostHarness(offset_ms=2_000_000, pong_delay=0.01, pulse_delay=0.02)
    try:
        act = h.start()
        result = act.begin_hold(
            140, 150, duration_ms=80, action_id="host-short",
            deadline_mono=time.monotonic() + 0.005, reason="offline")
        trace = h.trace.read()
        check("e04_1_host_abstains_when_deadline_within_uncertainty",
              result.status == ExecutionStatus.EXPIRED
              and "deadline_within_clock_uncertainty" in result.detail
              and not any("IN PULSE" in s for s in trace), result.as_dict())
    finally:
        h.close()

    # A wide PONG delay makes the relation unusable: open must fail closed.
    h = HostHarness(offset_ms=0, pong_delay=0.40, pulse_delay=0.02)
    try:
        failed = False
        detail = ""
        try:
            h.start()
        except ActuatorError as exc:
            failed = True
            detail = str(exc)
        check("e04_1_host_refuses_unbounded_clock",
              failed and "clock_sync_failed" in detail, detail)
    finally:
        h.close()

    # A stale relation is refreshed before a new command.
    h = HostHarness(offset_ms=123_456, pong_delay=0.01, pulse_delay=0.02,
                    clock_sync_max_age_s=0.10)
    try:
        act = h.start()
        time.sleep(0.15)
        down = act.begin_hold(160, 170, duration_ms=60, action_id="host-resync",
                              deadline_mono=time.monotonic() + 0.60,
                              reason="offline")
        trace = h.trace.read()
        check("e04_1_host_resynchronises_stale_relation",
              down.ok and sum("IN PING" in s for s in trace) >= 6,
              {"status": down.status.value,
               "pings": sum("IN PING" in s for s in trace)})
        act.end_hold("host-resync")
    finally:
        h.close()

    # CANCEL while the helper still has the pulse pending: no DOWN.
    h = HostHarness(offset_ms=999_999, pong_delay=0.01, pulse_delay=0.50)
    try:
        act = h.start()
        box: dict[str, object] = {}

        def begin() -> None:
            box["down"] = act.begin_hold(
                180, 190, duration_ms=80, action_id="host-pending",
                deadline_mono=time.monotonic() + 1.5, reason="offline")

        thread = threading.Thread(target=begin, daemon=True)
        thread.start()
        time.sleep(0.08)
        up = act.end_hold("host-pending", reason="offline")
        thread.join(timeout=3.0)
        trace = h.trace.read()
        down = box.get("down")
        check("e04_1_host_cancels_pending_without_contact",
              up.status == ExecutionStatus.CANCELLED
              and getattr(down, "status", None) == ExecutionStatus.CANCELLED
              and not any("E04 DOWN host-pending" in s for s in trace)
              and not any("IN PULSE" in s and " 180 " in s
                          and "OUT E04 DOWN" in s for s in trace),
              {"up": up.status.value,
               "begin": getattr(getattr(down, "status", None), "value", None),
               "trace": [s for s in trace if "host-pending" in s][:4]})
    finally:
        h.close()

    # Helper-side expiry is surfaced as EXPIRED, never as accepted contact.
    h = HostHarness(offset_ms=0, pong_delay=0.01, pulse_delay=0.02,
                    expire_mode=True)
    try:
        act = h.start()
        result = act.begin_hold(
            200, 210, duration_ms=80, action_id="host-expired",
            deadline_mono=time.monotonic() + 0.60, reason="offline")
        check("e04_1_host_maps_helper_expiry_to_expired",
              result.status == ExecutionStatus.EXPIRED
              and result.contact_state.value == "up", result.as_dict())
    finally:
        h.close()


# ---------------------------------------------------------------------------
# Pure estimator checks (no helper needed)
# ---------------------------------------------------------------------------
def test_estimator() -> None:
    samples = [
        ClockSample("1", 100.000, 100.020, 5_000_010),
        ClockSample("2", 100.100, 100.118, 5_000_108),
        ClockSample("3", 100.200, 100.222, 5_000_212),
    ]
    sync = estimate_clock_sync(samples, max_uncertainty_ms=300)
    lo, hi = sync.bounds_at(101.0)
    check("e04_1_estimator_intersects_bounds",
          sync.uncertainty_ms <= 30 and lo <= 4900.0 <= hi,
          sync.as_dict())
    try:
        estimate_clock_sync(
            [ClockSample("x", 10.0, 10.4, 20_000)],
            max_uncertainty_ms=300)
        failed = False
    except ClockSyncError:
        failed = True
    check("e04_1_estimator_rejects_wide_interval", failed)
    # A deadline in the future must widen the lower bound by drift only.
    deadline = 130.0
    expiry = sync.android_deadline_ms(deadline)
    expected = int((deadline + sync.theta_lower_s
                    - abs(deadline - sync.validated_mono) * 500e-6) * 1000)
    check("e04_1_estimator_deadline_uses_lower_bound",
          abs(expiry - expected) <= 1, {"expiry": expiry, "expected": expected})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake-helper", nargs=9, default=None,
                    help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.fake_helper:
        return _fake_helper(args.fake_helper)

    if not JAVAC.exists() or not JAVA.exists():
        print(f"JDK not found under {JAVA_HOME}; set JAVA_HOME", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    test_estimator()
    test_java_gate()
    test_host_clock()
    failed = [r for r in _RESULTS if not r["ok"]]
    report = {
        "schema": "petit.e04_1.report.v1",
        "phase": "E04.1",
        "offline_only": True,
        "tablet_used": False,
        "checks": _RESULTS,
        "passed": len(_RESULTS) - len(failed),
        "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "java_home": str(JAVA_HOME),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nE04.1 offline: {report['passed']}/{len(_RESULTS)} checks, "
          f"verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())