#!/usr/bin/env python3
"""E04 directed verifier: one recovery policy, finite actuator, V03 evidence.

Offline (no ADB, scrcpy, tablet or network).  It exercises the real
:mod:`petit.recovery` state machine with a deterministic clock, the real
:mod:`petit.actuator` contracts with fake clients, the live integration points in
:mod:`petit.semiauto`, the static removal of the parallel ``ReelController`` and
the original physical A/B evidence under ``artifacts/e04/physical/``.

    PYTHONPATH=src .venv/bin/python scripts/e04_verify.py

Exit code 0 means every directed check passed.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.actuator import (ActuatorError, ContactState, ExecutionResult,  # noqa: E402
                            ExecutionStatus, GeometryRef, ScrcpyActuator)
from petit.observable import WorldState  # noqa: E402
from petit.recovery import (RecoveryConfig, RecoveryOutcome, RecoveryPhase,  # noqa: E402
                            RecoveryPolicy, RecoverySample, run_recovery)

CHECKS: list[dict] = []
T0 = 10_000.0


def check(check_id: str, passed: bool, detail=None) -> None:
    CHECKS.append({"id": check_id, "pass": bool(passed), "detail": detail})


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def result(cmd, *, clock: Clock, status: ExecutionStatus = ExecutionStatus.COMPLETED,
           contact: ContactState = ContactState.UP,
           delivery: str = "transport_sent") -> ExecutionResult:
    return ExecutionResult(cmd.action_id, "fake", cmd.kind, status,
                           clock(), clock(), reason=cmd.reason,
                           delivery=delivery, contact_state=contact,
                           android_down_ms=1, android_up_ms=2)


def sample(clock: Clock, *, seq: int, state: WorldState = WorldState.REELING,
           tension: bool = False, free: bool = False, stream: bool = True,
           session: bool = True, geometry: bool = True,
           duplicate: bool = False) -> RecoverySample:
    return RecoverySample(clock(), state, seq, clock(), clock(),
                          tension=tension, free_evidence=free,
                          stream_ok=stream, session_ok=session,
                          geometry_ok=geometry, duplicate=duplicate)


def resolve_down(clock: Clock, policy: RecoveryPolicy, *,
                 status: ExecutionStatus = ExecutionStatus.ACCEPTED,
                 contact: ContactState = ContactState.DOWN) -> ExecutionResult:
    cmd = policy.pending
    assert cmd is not None and cmd.kind == "down"
    res = result(cmd, clock=clock, status=status, contact=contact,
                 delivery="helper_accepted")
    policy.resolve(cmd, res, now=clock())
    return res


def resolve_up(clock: Clock, policy: RecoveryPolicy, *,
               status: ExecutionStatus = ExecutionStatus.COMPLETED,
               contact: ContactState = ContactState.UP) -> ExecutionResult:
    cmd = policy.pending
    assert cmd is not None and cmd.kind in ("up", "force_release")
    res = result(cmd, clock=clock, status=status, contact=contact,
                 delivery="helper_accepted")
    policy.resolve(cmd, res, now=clock())
    return res


def start_policy(clock: Clock, *, config: RecoveryConfig | None = None,
                 state: WorldState = WorldState.BITE,
                 actuator_max_ms: int = 1500) -> RecoveryPolicy:
    policy = RecoveryPolicy(config or RecoveryConfig(), start_mono=clock(),
                            x=100, y=200, actuator_max_ms=actuator_max_ms,
                            clock=clock)
    policy.start(clock(), sample(clock, seq=1, state=state))
    return policy


# ---------------------------------------------------------------------------
# 1. Policy
# ---------------------------------------------------------------------------
def test_hookset_is_not_interrupted() -> None:
    clock = Clock()
    policy = start_policy(clock)
    check("hookset_starts_with_one_down",
          policy.phase == RecoveryPhase.HOOKSET
          and policy.pending is not None and policy.pending.kind == "down")
    resolve_down(clock, policy)
    check("hookset_contact_owned", policy.contact and policy.pending is None)
    clock.advance(0.20)
    policy.update(clock(), sample(clock, seq=2, tension=True))
    check("hookset_ignores_tension_and_heartbeat",
          policy.phase == RecoveryPhase.HOOKSET and policy.pending is None,
          {"phase": policy.phase.value})
    clock.advance(0.05)
    policy.tick(clock())
    check("hookset_not_released_before_absolute_deadline",
          policy.pending is None)
    clock.advance(0.051)  # 0.301 s > 0.30 s
    policy.tick(clock())
    check("hookset_releases_at_absolute_deadline",
          policy.pending is not None and policy.pending.kind == "up"
          and policy.pending.reason == "hookset_complete")
    resolve_up(clock, policy)
    check("hookset_enters_safe_pause",
          policy.phase == RecoveryPhase.SAFE_PAUSE and not policy.contact)
    result_obj = policy.result()
    check("hookset_planned_ms_not_historical_rule",
          abs(result_obj.hookset_ms - 300.0) < 1.0, result_obj.hookset_ms)


def test_hookset_stop() -> None:
    clock = Clock()
    policy = start_policy(clock)
    resolve_down(clock, policy)
    clock.advance(0.05)
    policy.request_stop(clock(), "stop")
    check("stop_during_hookset_requests_up",
          policy.pending is not None and policy.pending.kind == "up")
    resolve_up(clock, policy)
    check("stop_during_hookset_terminal",
          policy.done and policy.outcome == RecoveryOutcome.STOPPED
          and not policy.contact)


def test_reel_segment_and_pause() -> None:
    clock = Clock()
    policy = start_policy(clock)
    resolve_down(clock, policy)
    clock.advance(0.301)
    policy.tick(clock())
    resolve_up(clock, policy)
    check("hookset_release_enters_pause",
          policy.phase == RecoveryPhase.SAFE_PAUSE)
    clock.advance(0.081)
    policy.update(clock(), sample(clock, seq=2))
    check("safe_pause_reholds_on_fresh_frame",
          policy.pending is not None and policy.pending.kind == "down"
          and policy.pending.reason == "reel")
    resolve_down(clock, policy)
    check("reel_hold_owned", policy.contact and policy.phase == RecoveryPhase.REELING)
    clock.advance(0.251)
    policy.tick(clock())
    check("reel_segment_releases_without_any_frame",
          policy.pending is not None and policy.pending.kind == "up"
          and policy.pending.reason == "segment_complete")
    resolve_up(clock, policy)
    check("reel_release_enters_pause",
          policy.phase == RecoveryPhase.SAFE_PAUSE)


def test_safe_pause_rejects_stale_and_duplicate() -> None:
    clock = Clock()
    policy = start_policy(clock)
    resolve_down(clock, policy)
    clock.advance(0.301)
    policy.tick(clock())
    # The release is stamped against the last observed frame (seq 1).
    resolve_up(clock, policy)
    clock.advance(0.081)
    policy.update(clock(), sample(clock, seq=1))       # same frame: ignored
    check("safe_pause_does_not_rehold_on_duplicate",
          policy.pending is None and policy.phase == RecoveryPhase.SAFE_PAUSE)
    policy.update(clock(), sample(clock, seq=1, duplicate=True))
    check("safe_pause_explicit_duplicate_no_rehold",
          policy.pending is None)
    policy.update(clock(), sample(clock, seq=2))
    check("safe_pause_reholds_only_on_newer_frame",
          policy.pending is not None and policy.pending.kind == "down")


def test_tension_release() -> None:
    clock = Clock()
    policy = start_policy(clock)
    resolve_down(clock, policy)
    clock.advance(0.301)
    policy.tick(clock())
    resolve_up(clock, policy)
    clock.advance(0.081)
    policy.update(clock(), sample(clock, seq=2))
    resolve_down(clock, policy)
    clock.advance(0.06)
    policy.update(clock(), sample(clock, seq=3, tension=True))
    check("tension_requests_release",
          policy.pending is not None and policy.pending.kind == "up"
          and policy.pending.reason == "tension_release")
    resolve_up(clock, policy)
    check("tension_release_counted",
          policy.result().tension_releases == 1)


def test_stop_stream_session_geometry() -> None:
    for reason, kwargs, expected in (
        ("stream", {"stream": False}, RecoveryOutcome.STREAM_LOST),
        ("session", {"session": False}, RecoveryOutcome.SESSION_INVALID),
        ("geometry", {"geometry": False}, RecoveryOutcome.SESSION_INVALID),
    ):
        clock = Clock()
        policy = start_policy(clock)
        resolve_down(clock, policy)
        clock.advance(0.31)
        policy.tick(clock())
        resolve_up(clock, policy)
        clock.advance(0.081)
        policy.update(clock(), sample(clock, seq=2))
        resolve_down(clock, policy)
        clock.advance(0.01)
        policy.update(clock(), sample(clock, seq=3, **kwargs))
        check(f"{reason}_invalidates_contact",
              policy.pending is not None and policy.pending.kind == "up")
        resolve_up(clock, policy)
        check(f"{reason}_terminal_{expected.value}",
              policy.done and policy.outcome == expected,
              policy.outcome.value if policy.outcome else None)
        check(f"{reason}_no_rehold", policy.pending is None)


def test_up_failure_faults() -> None:
    clock = Clock()
    policy = start_policy(clock)
    resolve_down(clock, policy)
    clock.advance(0.31)
    policy.tick(clock())
    resolve_up(clock, policy, status=ExecutionStatus.TRANSPORT_ERROR,
               contact=ContactState.UNKNOWN)
    check("up_transport_failure_is_contact_fault",
          policy.done and policy.outcome == RecoveryOutcome.CONTACT_FAULT
          and policy.contact_unknown)
    check("up_failure_never_reholds",
          policy.pending is None and not policy.contact)


def test_timeout_and_stale_invalidate() -> None:
    clock = Clock()
    policy = start_policy(clock,
                          config=RecoveryConfig(max_reel_s=0.20))
    resolve_down(clock, policy)
    clock.advance(0.25)
    policy.update(clock(), sample(clock, seq=2))
    check("timeout_requests_release",
          policy.pending is not None and policy.pending.kind == "up")
    resolve_up(clock, policy)
    check("timeout_terminal_and_no_rehold",
          policy.done and policy.outcome == RecoveryOutcome.TIMEOUT
          and policy.pending is None)

    clock = Clock()
    policy = start_policy(clock)
    resolve_down(clock, policy)
    clock.advance(0.31)
    policy.tick(clock())
    resolve_up(clock, policy)
    clock.advance(0.081)
    policy.update(clock(), sample(clock, seq=2))
    resolve_down(clock, policy)
    clock.advance(0.01)
    policy.update(clock(), sample(clock, seq=3, state=WorldState.UNKNOWN))
    check("unknown_state_invalidates_contact",
          policy.pending is not None and policy.pending.kind == "up")
    resolve_up(clock, policy)
    check("unknown_state_is_terminal_no_rehold",
          policy.done and policy.pending is None)

def test_runner_stop_check() -> None:
    clock = Clock()

    def execute(cmd):
        if cmd.kind == "down":
            return result(cmd, clock=clock, status=ExecutionStatus.ACCEPTED,
                          contact=ContactState.DOWN)
        return result(cmd, clock=clock)

    policy = start_policy(clock)
    outcome = run_recovery(
        policy, clock=clock,
        sample=lambda: None,
        execute=execute,
        stop_check=lambda: True,
        sleep_s=0.001,
        max_wall_s=2.0)
    check("runner_stop_check_releases_and_stops",
          outcome.outcome == RecoveryOutcome.STOPPED
          and not policy.contact and policy.pending is None,
          outcome.outcome.value)

def test_bounds_and_single_flight() -> None:
    clock = Clock()
    policy = start_policy(clock, config=RecoveryConfig(hookset_s=5.0,
                                                       max_hold_s=1.5),
                          actuator_max_ms=1000)
    cmd = policy.pending
    check("duration_bounded_by_actuator_and_config",
          cmd is not None and cmd.duration_ms == 1000, cmd.duration_ms)
    # No second command can be emitted while the DOWN is in flight.
    policy.tick(clock())
    policy.update(clock(), sample(clock, seq=2))
    check("single_command_in_flight",
          policy.pending is cmd and policy.phase == RecoveryPhase.HOOKSET)
    # STOP while DOWN is in flight must be remembered and issued after DOWN.
    policy.request_stop(clock(), "stop")
    check("stop_while_down_pending_sets_release", policy.pending is cmd)
    resolve_down(clock, policy)
    check("stop_while_down_pending_issues_up",
          policy.pending is not None and policy.pending.kind == "up")
    resolve_up(clock, policy)
    check("stop_while_down_pending_terminal",
          policy.done and policy.outcome == RecoveryOutcome.STOPPED)


# ---------------------------------------------------------------------------
# 2. Actuator A contracts
# ---------------------------------------------------------------------------
class FakeGeometry:
    def __init__(self) -> None:
        self.width = 1024
        self.height = 640
        self.geometry_id = "g1"


class FakeGrabber:
    def __init__(self) -> None:
        self.geometry = FakeGeometry()


class FakeClient:
    def __init__(self) -> None:
        self.session_id = "s1"
        self.grabber = FakeGrabber()
        self.info = type("I", (), {"width": 1024, "height": 640})()
        self.starts = 0
        self.ends = 0
        self.fail_end = False
        self.capture_ready = True
        self.stream_state = "live"

    def hold_start(self, x, y):
        self.starts += 1

    def hold_end(self, x, y):
        self.ends += 1
        if self.fail_end:
            raise OSError("control socket closed")


def test_scrcpy_actuator_contracts() -> None:
    client = FakeClient()
    actuator = ScrcpyActuator(client, max_pulse_ms=500, release_grace_ms=20)
    geom = GeometryRef(1024, 640, "g1", "s1")
    actuator.update_geometry(geom)
    actuator.open()
    first = actuator.begin_hold(100, 100, duration_ms=200, action_id="a1",
                                deadline_mono=time.monotonic() + 1)
    check("a_down_accepted", first.ok and client.starts == 1)
    busy = actuator.begin_hold(100, 100, duration_ms=200, action_id="a2",
                               deadline_mono=time.monotonic() + 1)
    check("a_single_owner_busy", busy.status == ExecutionStatus.BUSY)
    up = actuator.end_hold("a1")
    too_long = actuator.begin_hold(100, 100, duration_ms=900, action_id="a3",
                                   deadline_mono=time.monotonic() + 1)
    check("a_rejects_over_max", too_long.status == ExecutionStatus.REJECTED)
    check("a_up_completed_transport_sent",
          up.released and up.delivery == "transport_sent")
    check("a_does_not_claim_receiver_confirmation",
          up.extra.get("android_confirmed") is None)
    client.fail_end = True
    actuator.begin_hold(100, 100, duration_ms=100, action_id="a4",
                        deadline_mono=time.monotonic() + 1)
    failed = actuator.end_hold("a4")
    check("a_transport_failure_not_released",
          failed.status == ExecutionStatus.TRANSPORT_ERROR
          and failed.contact_state == ContactState.UNKNOWN)
    check("a_capabilities_admit_no_disconnect_release",
          actuator.capabilities["release_on_disconnect"] == "not_guaranteed")
    actuator.close()


def test_scrcpy_watchdog() -> None:
    client = FakeClient()
    actuator = ScrcpyActuator(client, max_pulse_ms=500, release_grace_ms=20)
    actuator.update_geometry(GeometryRef(1024, 640, "g1", "s1"))
    actuator.open()
    actuator.begin_hold(100, 100, duration_ms=30, action_id="wd",
                        deadline_mono=time.monotonic() + 1)
    time.sleep(0.20)
    check("a_watchdog_releases_overdue_contact", client.ends >= 1,
          {"ends": client.ends})
    actuator.close()


# ---------------------------------------------------------------------------
# 3. Static integration contracts
# ---------------------------------------------------------------------------
def test_static() -> None:
    fishing = (ROOT / "src/petit/fishing.py").read_text(encoding="utf-8")
    semiauto = (ROOT / "src/petit/semiauto.py").read_text(encoding="utf-8")
    auto1 = (ROOT / "scripts/auto_fishing.py").read_text(encoding="utf-8")
    auto2 = (ROOT / "scripts/auto_fishing2.py").read_text(encoding="utf-8")
    actuator = (ROOT / "src/petit/actuator.py").read_text(encoding="utf-8")
    check("old_reel_controller_is_not_executable",
          "ParallelRecoveryRemoved" in fishing
          and "run_reel_loop" not in fishing
          and "INITIAL_LIFT_HOLD_S" not in fishing)
    check("old_scripts_do_not_import_reelcontroller",
          "ReelController" not in auto1 and "ReelController" not in auto2)
    check("aiming_scripts_stop_before_recovery",
          "recovery_disabled_e04" in auto1 and "recovery_disabled_e04" in auto2)
    check("canonical_policy_is_wired",
          "RecoveryPolicy" in semiauto and "run_recovery" in semiauto
          and "TouchActuator" in semiauto)
    check("actuator_has_two_backends_and_capabilities",
          "ScrcpyActuator" in actuator and "LocalAndroidActuator" in actuator
          and "release_on_disconnect" in actuator)
    check("e04_docs_present",
          (ROOT / "docs/e04-actuador-recobrado.md").exists()
          and (ROOT / "artifacts/e04/validation_report.md").exists())
    check("e03_contract_still_intact",
          "class ObservableWorld" in
          (ROOT / "src/petit/observable.py").read_text(encoding="utf-8")
          and "class ActionGate" in
          (ROOT / "src/petit/observable.py").read_text(encoding="utf-8")
          and "class AttemptLedger" in
          (ROOT / "src/petit/observable.py").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 4. Original physical evidence
# ---------------------------------------------------------------------------
def _load(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def test_physical_evidence() -> None:
    ab = _load(ROOT / "artifacts/e04/physical/ab_01/ab_report.json")
    if ab is None:
        check("physical_ab_report_present", False, "missing ab_01")
        return
    a = ab["backends"].get("a", {})
    b = ab["backends"].get("b", {})
    check("physical_ab_report_present", True)
    check("physical_ab_has_40_pulses_per_backend",
          a.get("paired_contacts") == 40 and b.get("paired_contacts") == 40,
          {"a": a.get("paired_contacts"), "b": b.get("paired_contacts")})
    b_err = b.get("abs_error_ms", {})
    a_err = a.get("abs_error_ms", {})
    check("b_p95_error_within_2ms",
          b_err.get("p95") is not None and b_err["p95"] <= 2.0, b_err)
    check("b_max_error_within_5ms",
          b_err.get("max") is not None and b_err["max"] <= 5.0, b_err)
    check("a_is_less_precise_than_b",
          a_err.get("p95") is not None and b_err.get("p95") is not None
          and a_err["p95"] > b_err["p95"],
          {"a_p95": a_err.get("p95"), "b_p95": b_err.get("p95")})
    # Backend A's short-pulse floor is visible in the per-duration rows.
    rows = a.get("rows", [])
    short = [r for r in rows if r.get("requested_ms") == 80
             and r.get("android_duration_ms") is not None]
    short_err = [r["android_duration_ms"] - 80 for r in short]
    check("a_short_pulse_overshoot_is_material",
          short_err and min(short_err) > 50.0,
          {"n": len(short_err), "min": min(short_err) if short_err else None})
    check("a_short_pulse_is_not_reported_as_exact",
          a_err.get("max") is not None and a_err["max"] > 50.0)
    check("b_has_no_unreleased_contacts",
          b.get("contacts_without_up") == 0, b.get("contacts_without_up"))
    check("b_helper_to_app_receipt_zero_ms",
          b.get("helper_to_app_down_ms", {}).get("p95") == 0.0,
          b.get("helper_to_app_down_ms"))

    stop = ab.get("stop_scenarios", {})
    check("b_stop_leaves_no_contact",
          stop.get("b_stop", {}).get("contact_left") is False, stop.get("b_stop"))
    check("b_eof_leaves_no_contact",
          stop.get("b_eof", {}).get("contact_left") is False, stop.get("b_eof"))
    check("a_stop_leaves_no_contact_in_this_scenario",
          stop.get("a_stop", {}).get("contact_left") is False,
          stop.get("a_stop"))

    loss = _load(ROOT / "artifacts/e04/physical/transport_loss_a/ab_report.json")
    if loss is None:
        check("a_transport_loss_report_present", False)
    else:
        payload = loss.get("transport_loss_a", {})
        check("a_transport_loss_report_present", True)
        check("a_transport_loss_leaves_contact",
              payload.get("contact_left_after_wait") is True, payload)
        check("a_transport_loss_blocks_fresh_injection",
              payload.get("probe_after_loss") == "rejected", payload)
        check("a_transport_loss_requires_external_recovery",
              payload.get("probe_after_recovery") == "accepted", payload)

    load = _load(ROOT / "artifacts/e04/physical/ab_load_01/ab_report.json")
    if load is None:
        check("diagnostic_load_report_present", False)
    else:
        la = load["backends"].get("a", {})
        lb = load["backends"].get("b", {})
        check("diagnostic_load_report_present", True)
        check("b_timing_unaffected_by_diagnostic_flood",
              lb.get("abs_error_ms", {}).get("p95") is not None
              and lb["abs_error_ms"]["p95"] <= 2.0,
              lb.get("abs_error_ms"))
        check("a_timing_worse_than_b_under_flood",
              la.get("abs_error_ms", {}).get("p95") is not None
              and lb.get("abs_error_ms", {}).get("p95") is not None
              and la["abs_error_ms"]["p95"] > lb["abs_error_ms"]["p95"] * 5,
              {"a": la.get("abs_error_ms"), "b": lb.get("abs_error_ms")})

    policy = _load(ROOT / "artifacts/e04/physical/policy_01/policy_report.json")
    if policy is None:
        check("physical_policy_trace_present", False, "missing policy_01")
    else:
        check("physical_policy_trace_present", True)
        check("physical_hookset_not_cut_by_heartbeat",
              policy.get("hookset_pulse_ms") is not None
              and 1050 <= policy["hookset_pulse_ms"] <= 1160,
              policy.get("hookset_pulse_ms"))
        later = policy.get("later_pulses_ms") or []
        check("physical_reel_segment_near_450ms",
              bool(later) and 400 <= later[0] <= 520
              and all(100 <= d <= 520 for d in later), later)
        check("physical_policy_no_contacts_left",
              policy.get("contacts_left") == 0, policy.get("contacts_left"))
        check("physical_policy_terminal_minigame_ended",
              (policy.get("policy") or {}).get("outcome") == "minigame_ended",
              (policy.get("policy") or {}).get("outcome"))

    raw = ROOT / "artifacts/e04/physical/ab_01/android_events_b.jsonl"
    if raw.exists():
        events = [json.loads(line) for line in raw.read_text().splitlines()
                  if line.strip()]
        downs = [e for e in events if e.get("event") == "down"]
        ups = [e for e in events if e.get("event") == "up"]
        check("physical_b_raw_android_events_present",
              len(downs) == 40 and len(ups) == 40,
              {"down": len(downs), "up": len(ups)})
        check("physical_b_timestamps_are_android_event_time",
              all("event_time_ms" in e and e["event_time_ms"] > 0 for e in downs))
        check("physical_b_all_contacts_closed",
              all(any(u.get("seq") == d.get("seq") for u in ups) for d in downs))
    else:
        check("physical_b_raw_android_events_present", False)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    test_hookset_is_not_interrupted()
    test_hookset_stop()
    test_reel_segment_and_pause()
    test_safe_pause_rejects_stale_and_duplicate()
    test_tension_release()
    test_stop_stream_session_geometry()
    test_up_failure_faults()
    test_timeout_and_stale_invalidate()
    test_runner_stop_check()
    test_bounds_and_single_flight()
    test_scrcpy_actuator_contracts()
    test_scrcpy_watchdog()
    test_static()
    test_physical_evidence()

    passed = sum(1 for c in CHECKS if c["pass"])
    report = {
        "schema": "petit.e04.verify.v1",
        "summary": {"checks": len(CHECKS), "passed": passed,
                    "failed": len(CHECKS) - passed,
                    "ok": passed == len(CHECKS)},
        "checks": CHECKS,
    }
    out = ROOT / "artifacts/e04/e04_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    failures = [c for c in CHECKS if not c["pass"]]
    for failure in failures:
        print(f"FAIL {failure['id']}: {failure['detail']}")
    print(f"report: {out}")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())