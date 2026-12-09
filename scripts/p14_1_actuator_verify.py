#!/usr/bin/env python3
"""P14.1 offline verification of the Android trajectory actuator extension.

No tablet, ADB, scrcpy, game or real touch is used.

1. Device-side Java helper compiled against the existing Android stubs and
   executed on a plain JVM.  Verifies v2 PULSE compatibility, v3 TRAJECTORY
   DOWN/MOVE/UP, local timing, expiry-before-DOWN, CANCEL/STOP/EOF release,
   MOVE/UP failure reporting and geometry/point-count bounds.
2. Host-side ``LocalAndroidTrajectoryActuator`` pointed at the same JVM helper
   through the existing ``spawn`` seam.  Verifies owner lock, deadline,
   cancellation, BUSY, geometry rejection, UP-failure contact-unknown and PULSE.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.actuator import (ContactState, ExecutionStatus,  # noqa: E402
                            LocalAndroidTrajectoryActuator)
from petit.trajectory import TouchOwner, TouchPhase, TouchPoint, TouchTrajectory  # noqa: E402

JAVA_HOME = Path(os.environ.get("JAVA_HOME",
                                str(Path.home() / "tools/e04-sdk/jdk")))
JAVAC = JAVA_HOME / "bin" / "javac"
JAVA = JAVA_HOME / "bin" / "java"
OUT = ROOT / "artifacts" / "p14-1" / "actuator"
REPORT = OUT / "p14_1_actuator_report.json"
CLASSES = OUT / "classes"
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None) -> bool:
    RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if detail is None else f"  {detail}"))
    return bool(ok)


def compile_helper() -> None:
    CLASSES.mkdir(parents=True, exist_ok=True)
    sources = list((ROOT / "tests/e04_stub/java").rglob("*.java"))
    sources += list((ROOT / "android/e04_touch/java").rglob("*.java"))
    subprocess.run([str(JAVAC), "-source", "8", "-target", "8",
                    "-d", str(CLASSES), *map(str, sources)],
                   check=True, capture_output=True, text=True)


class JavaHelper:
    def __init__(self, *, fail_move=False, fail_up=False,
                 fail_down=False, max_trajectory_ms=2000,
                 max_points=16) -> None:
        self.token = "p14-token"
        self.lines: list[str] = []
        args = [str(JAVA)]
        if fail_move:
            args.append("-De04.stub.failMove=true")
        if fail_up:
            args.append("-De04.stub.failUp=true")
        if fail_down:
            args.append("-De04.stub.failDown=true")
        args += ["-cp", str(CLASSES), "petit.e04.E04Touch",
                 self.token, "1024", "640", "1500", "300", "5000",
                 str(max_trajectory_ms), str(max_points)]
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1)
        self._queue: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._queue.put(line.rstrip("\r\n"))
        self._queue.put(None)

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

    def drain(self, timeout: float = 0.3) -> list[str]:
        got: list[str] = []
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            line = self.read_line(max(0.01, end - time.monotonic()))
            if line is not None:
                got.append(line)
        return got

    def send(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def ping_now(self) -> int:
        self.send(f"PING {self.token} boot")
        lines = self.read_until(lambda s: s.startswith("E04 PONG"))
        for line in lines:
            if line.startswith("E04 PONG"):
                return int(line.split()[2])
        raise AssertionError(f"no PONG: {lines}")

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.send(f"STOP {self.token}")
            except (BrokenPipeError, OSError, ValueError):
                pass
            try:
                self.proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _injects(helper: JavaHelper, kind: str) -> list[str]:
    return [line for line in helper.lines
            if line.startswith(f"STUB_INJECT {kind}")]


def _trajectory_line(helper: JavaHelper, ident: int, points, duration_ms: int,
                     *, expiry: int | None = None,
                     uncertainty: int = 40) -> str:
    now = helper.ping_now()
    exp = now + 2000 if expiry is None else expiry
    coords = " ".join(f"{x} {y}" for x, y in points)
    return (f"TRAJECTORY {helper.token} {ident} {duration_ms} {exp} "
            f"{uncertainty} {len(points)} {coords}")


# ---------------------------------------------------------------------------
# Device-side helper
# ---------------------------------------------------------------------------
def test_helper_v3_and_pulse() -> None:
    helper = JavaHelper()
    try:
        ready = helper.read_line(2.0) or ""
        parts = ready.split()
        check("p141_actuator_helper_ready_v3",
              ready.startswith("E04 READY") and len(parts) >= 13
              and parts[8] == "3" and parts[11] == "2000"
              and parts[12] == "16", ready)
        now = helper.ping_now()
        helper.send(f"PULSE {helper.token} 1 100 100 80 {now + 800} 40")
        lines = helper.read_until(lambda s: s.startswith("E04 UP 1 "), 2.0)
        joined = "\n".join(lines)
        check("p141_actuator_pulse_v2_still_works",
              "E04 ACCEPTED 1" in joined and "E04 DOWN 1" in joined
              and "E04 UP 1" in joined and "completed" in joined,
              joined)
    finally:
        helper.close()


def test_helper_trajectory_down_move_up() -> None:
    helper = JavaHelper()
    try:
        helper.read_line(2.0)
        line = _trajectory_line(helper, 10,
                                [(100, 100), (160, 140), (220, 180)],
                                300)
        helper.send(line)
        lines = helper.read_until(lambda s: s.startswith("E04 UP 10 "), 3.0)
        joined = "\n".join(lines)
        moves = [s for s in helper.lines if s.startswith("E04 MOVE 10 ")]
        down = [s for s in helper.lines if s.startswith("STUB_INJECT DOWN")]
        up = [s for s in helper.lines if s.startswith("STUB_INJECT UP")]
        times = []
        for move in moves:
            parts = move.split()
            times.append(int(parts[3]))
        check("p141_actuator_trajectory_down_move_up",
              "E04 ACCEPTED 10" in joined and "E04 DOWN 10" in joined
              and len(moves) >= 3 and len(down) == 1 and len(up) == 1
              and "completed true" in joined
              and times == sorted(times)
              and all(100 <= int(m.split()[4]) <= 220 for m in moves)
              and all(100 <= int(m.split()[5]) <= 180 for m in moves),
              {"moves": len(moves), "down": len(down), "up": len(up),
               "sample": moves[:3]})
    finally:
        helper.close()


def test_helper_expired_never_down() -> None:
    helper = JavaHelper()
    try:
        now = helper.ping_now()
        helper.send(_trajectory_line(helper, 11,
                                     [(100, 100), (180, 160)], 300,
                                     expiry=now - 1))
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 11 "), 1.5)
        check("p141_actuator_expired_never_down",
              any("expired" in s for s in lines)
              and not _injects(helper, "DOWN"), "\n".join(lines))
    finally:
        helper.close()


def test_helper_cancel_stop_eof_release() -> None:
    # CANCEL during a long trajectory.
    helper = JavaHelper()
    try:
        helper.read_line(2.0)
        helper.send(_trajectory_line(helper, 12,
                                     [(100, 100), (500, 400)], 1200))
        helper.read_until(lambda s: s.startswith("E04 DOWN 12 "), 1.5)
        time.sleep(0.12)
        helper.send(f"CANCEL {helper.token} 12")
        lines = helper.read_until(lambda s: s.startswith("E04 UP 12 "), 2.0)
        joined = "\n".join(lines)
        after_up = [s for s in helper.lines
                    if "E04 MOVE 12" in s and "UP 12" in joined]
        check("p141_actuator_cancel_releases_contact",
              "cancelled true" in joined
              and any(s.startswith("STUB_INJECT UP") for s in helper.lines)
              and not any("E04 MOVE 12" in s for s in helper.lines[
                  helper.lines.index(lines[-1]) + 1:]),
              joined)
    finally:
        helper.close()

    # STOP during a trajectory.
    helper = JavaHelper()
    try:
        helper.read_line(2.0)
        helper.send(_trajectory_line(helper, 13,
                                     [(100, 100), (400, 300)], 1200))
        helper.read_until(lambda s: s.startswith("E04 DOWN 13 "), 1.5)
        time.sleep(0.10)
        helper.send(f"STOP {helper.token}")
        lines = helper.read_until(lambda s: s.startswith("E04 UP 13 "), 2.0)
        check("p141_actuator_stop_releases_contact",
              any("stop true" in s for s in lines),
              "\n".join(lines))
    finally:
        helper.close()

    # EOF during a trajectory: stdin closes, helper must release.
    helper = JavaHelper()
    try:
        helper.read_line(2.0)
        helper.send(_trajectory_line(helper, 14,
                                     [(100, 100), (400, 300)], 1200))
        helper.read_until(lambda s: s.startswith("E04 DOWN 14 "), 1.5)
        helper.proc.stdin.close()
        lines = helper.read_until(lambda s: s.startswith("E04 UP 14 "), 2.5)
        check("p141_actuator_eof_releases_contact",
              any("true" in s for s in lines), "\n".join(lines))
    finally:
        helper.close()


def test_helper_failures_and_bounds() -> None:
    helper = JavaHelper(fail_move=True)
    try:
        helper.read_line(2.0)
        helper.send(_trajectory_line(helper, 15,
                                     [(100, 100), (500, 400)], 500))
        lines = helper.read_until(lambda s: s.startswith("E04 UP 15 "), 2.0)
        check("p141_actuator_move_failure_aborts_with_up",
              any("move_failed true" in s for s in lines),
              "\n".join(lines))
    finally:
        helper.close()

    helper = JavaHelper(fail_up=True)
    try:
        helper.read_line(2.0)
        helper.send(_trajectory_line(helper, 16,
                                     [(100, 100), (160, 140)], 150))
        lines = helper.read_until(lambda s: s.startswith("E04 UP 16 "), 2.0)
        check("p141_actuator_up_failure_is_reported",
              any("false" in s for s in lines),
              "\n".join(lines))
    finally:
        helper.close()

    helper = JavaHelper()
    try:
        helper.read_line(2.0)
        helper.send(_trajectory_line(helper, 17,
                                     [(100, 100), (1024, 200)], 200))
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 17 "), 1.5)
        check("p141_actuator_outside_geometry_rejected",
              any("point_outside_geometry" in s for s in lines)
              and not _injects(helper, "DOWN"), "\n".join(lines))
        points = [(100 + i, 100 + i) for i in range(20)]
        helper.send(_trajectory_line(helper, 18, points, 300))
        lines = helper.read_until(lambda s: s.startswith("E04 REJECT 18 "), 1.5)
        check("p141_actuator_too_many_points_rejected",
              any("invalid_point_count" in s for s in lines),
              "\n".join(lines))
        # BUSY while one trajectory owns the contact.
        helper.send(_trajectory_line(helper, 19,
                                     [(100, 100), (500, 400)], 1200))
        helper.read_until(lambda s: s.startswith("E04 DOWN 19 "), 1.5)
        helper.send(_trajectory_line(helper, 20,
                                     [(200, 200), (300, 300)], 200))
        lines = helper.read_until(lambda s: s.startswith("E04 BUSY 20"), 1.5)
        check("p141_actuator_exclusive_contact",
              any(s.startswith("E04 BUSY 20") for s in lines),
              "\n".join(lines))
        helper.send(f"CANCEL {helper.token} 19")
        helper.read_until(lambda s: s.startswith("E04 UP 19 "), 2.0)
    finally:
        helper.close()


# ---------------------------------------------------------------------------
# Host-side backend B extension
# ---------------------------------------------------------------------------
def _host(spawn_fail_up=False):
    actuator = None

    def spawn(geom):
        args = [str(JAVA)]
        if spawn_fail_up:
            args.append("-De04.stub.failUp=true")
        args += ["-cp", str(CLASSES), "petit.e04.E04Touch",
                 actuator.token, str(geom.width), str(geom.height),
                 "1500", "300", "5000", "2000", "16"]
        return subprocess.Popen(args, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                bufsize=1)

    actuator = LocalAndroidTrajectoryActuator(
        None, jar=OUT / "unused.jar", spawn=spawn,
        max_trajectory_ms=2000, max_trajectory_points=16,
        clock_sync_samples=3)
    actuator.open()
    return actuator


def _touch(actuator, action_id="t1", *, duration=300,
           delta_points=None, session="offline", max_duration=2000):
    now = actuator._clock()
    points = delta_points or [(0.874, 0.766), (0.72, 0.72), (0.65, 0.70)]
    return TouchTrajectory(
        action_id=action_id, phase=TouchPhase.AIM_INDICATOR_DRAG,
        points=tuple(TouchPoint(*p) for p in points),
        duration_ms=duration, created_mono=now,
        valid_until_mono=now + 0.60, session_id=session,
        geometry_id="offline:1024x640", epoch_id="",
        owner=TouchOwner.AIM, max_duration_ms=max_duration)


def test_host_valid_and_pulse() -> None:
    actuator = _host()
    try:
        trajectory = _touch(actuator, "host-1")
        result = actuator.execute_trajectory(trajectory,
                                             deadline_mono=actuator._clock() + 0.5)
        check("p141_host_valid_trajectory_completed",
              result.status is ExecutionStatus.COMPLETED
              and result.contact_state is ContactState.UP
              and result.extra.get("move_acks", 0) > 0
              and result.delivery == "helper_accepted",
              {"status": result.status.value,
               "contact": result.contact_state.value,
               "move_acks": result.extra.get("move_acks")})
        # PULSE v2 remains available through the same helper.
        now = actuator._clock()
        down = actuator.begin_hold(100, 100, duration_ms=80,
                                   action_id="pulse-1",
                                   deadline_mono=now + 0.5)
        up = actuator.end_hold("pulse-1")
        check("p141_host_pulse_compatible",
              down.status is ExecutionStatus.ACCEPTED
              and up.status is ExecutionStatus.COMPLETED,
              {"down": down.status.value, "up": up.status.value})
    finally:
        actuator.close()


def test_host_expired_busy_cancel_geometry() -> None:
    actuator = _host()
    try:
        trajectory = _touch(actuator, "host-expired")
        trajectory = replace(trajectory,
                             valid_until_mono=actuator._clock() - 0.1)
        expired = actuator.execute_trajectory(
            trajectory, deadline_mono=actuator._clock() - 0.1)
        check("p141_host_expired_rejected",
              expired.status is ExecutionStatus.EXPIRED,
              {"status": expired.status.value, "detail": expired.detail})

        long = _touch(actuator, "host-long", duration=900,
                      delta_points=[(0.874, 0.766), (0.60, 0.65)])
        down = actuator.execute_trajectory(long, wait=False)
        busy = actuator.execute_trajectory(_touch(actuator, "host-busy"),
                                           wait=False)
        cancelled = actuator.cancel_trajectory("host-long")
        check("p141_host_busy_single_owner_and_cancel",
              down.status is ExecutionStatus.ACCEPTED
              and busy.status is ExecutionStatus.BUSY
              and cancelled.status is ExecutionStatus.COMPLETED
              and cancelled.contact_state is ContactState.UP,
              {"down": down.status.value, "busy": busy.status.value,
               "cancel": cancelled.status.value,
               "reason": cancelled.extra.get("helper_reason")})

        wrong_identity = _touch(actuator, "host-wrong", session="other")
        result = actuator.execute_trajectory(
            wrong_identity, deadline_mono=actuator._clock() + 0.5)
        check("p141_host_geometry_identity_rejected",
              result.status is ExecutionStatus.REJECTED
              and "identity_mismatch" in result.detail,
              {"status": result.status.value, "detail": result.detail})

        short_cap = _touch(actuator, "host-cap", duration=500)
        actuator.max_trajectory_ms = 200
        result = actuator.execute_trajectory(
            short_cap, deadline_mono=actuator._clock() + 0.5)
        check("p141_host_duration_cap_rejected",
              result.status is ExecutionStatus.REJECTED
              and "duration_exceeds" in result.detail,
              {"status": result.status.value, "detail": result.detail})
    finally:
        actuator.close()


def test_host_up_failure_unknown_contact() -> None:
    actuator = _host(spawn_fail_up=True)
    try:
        result = actuator.execute_trajectory(
            _touch(actuator, "host-upfail"),
            deadline_mono=actuator._clock() + 0.5)
        blocked = actuator.execute_trajectory(
            _touch(actuator, "host-after-upfail"),
            deadline_mono=actuator._clock() + 0.5)
        check("p141_host_up_failure_not_declared_released",
              result.status is ExecutionStatus.TRANSPORT_ERROR
              and result.contact_state is ContactState.UNKNOWN
              and blocked.status is ExecutionStatus.REJECTED
              and "contact_state_unknown" in blocked.detail,
              {"up": result.status.value,
               "contact": result.contact_state.value,
               "next": blocked.detail})
    finally:
        actuator.close()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    compile_helper()
    for fn in (
        test_helper_v3_and_pulse,
        test_helper_trajectory_down_move_up,
        test_helper_expired_never_down,
        test_helper_cancel_stop_eof_release,
        test_helper_failures_and_bounds,
        test_host_valid_and_pulse,
        test_host_expired_busy_cancel_geometry,
        test_host_up_failure_unknown_contact,
    ):
        fn()
    failed = [r for r in RESULTS if not r["ok"]]
    report = {
        "schema": "petit.p14_1.actuator_verify.v1",
        "offline_only": True,
        "tablet_used": False,
        "adb_used": False,
        "scrcpy_used": False,
        "real_touch_injected": False,
        "physical_execution_enabled": False,
        "java_classes": str(CLASSES.relative_to(ROOT)),
        "checks": RESULTS,
        "passed": len(RESULTS) - len(failed),
        "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "elapsed_s": round(time.perf_counter() - started, 3),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nP14.1 actuator: {report['passed']}/{len(RESULTS)} checks, "
          f"verdict {report['verdict']} -> {REPORT.relative_to(ROOT)}")
    return 0 if not failed else 1


from dataclasses import replace  # noqa: E402  (used above in tests)

if __name__ == "__main__":
    raise SystemExit(main())
