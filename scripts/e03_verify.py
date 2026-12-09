#!/usr/bin/env python3
"""E03 / V02-V04 directed verification: observable state and conservative close.

The verifier is offline: it never opens ADB, scrcpy, the network or the game.
It exercises the real contract (:mod:`petit.observable`), the real visual
adapter over the physical frames captured on the tablet, the real replay of
``live_auto_03`` and the real ``SemiAutoFisher`` release path.

    PYTHONPATH=src .venv/bin/python scripts/e03_verify.py

Exit code 0 means every directed check passed.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from petit.e03_replay import replay_run, render_text, write_replay  # noqa: E402
from petit.observable import (E07_POSITIVE_ACCREDITED, ActionDeclaration,  # noqa: E402
                              ActionGate, ActionKind, ActionStatus,
                              AttemptLedger, AttemptOutcome, FrameRef,
                              Observation, ObservableWorld, ResultEvidence,
                              VisualSignals, WorldConfig, WorldSnapshot,
                              WorldState, classify_result)
from petit.recording import RunRecorder  # noqa: E402
from petit.semiauto import SemiAutoFisher, snapshot_is_opaque  # noqa: E402
from petit.video import FramePacket, PTS_VERIFIED  # noqa: E402
from petit.state_vision import StateVision  # noqa: E402

INITIAL_SHA = "f26ea480305f45e566251536bee36ce2a190269b"
BRANCH = "e03/estados-observables"
T0 = 1_000.0

CHECKS: list[dict] = []


def check(check_id: str, passed: bool, detail=None) -> None:
    CHECKS.append({"id": check_id, "pass": bool(passed), "detail": detail})


# ---------------------------------------------------------------------------
# Small builders
# ---------------------------------------------------------------------------
def frame(seq: int, *, decode: float = T0, session: str = "s1",
          geometry: str = "g1", epoch: str = "e1", time_valid: bool = True,
          geometry_valid: bool = True, stream: str = "live") -> FrameRef:
    return FrameRef(frame_id=f"{geometry}:{seq}", seq=seq, session_id=session,
                    geometry_id=geometry, epoch_id=epoch,
                    decode_mono=decode, time_valid=time_valid,
                    geometry_valid=geometry_valid, stream_state=stream)


def obs(seq: int, signals: VisualSignals, *, at: float = T0, **kwargs
        ) -> Observation:
    return Observation(frame=frame(seq, decode=T0, **kwargs), signals=signals,
                       observed_mono=at, stream_state=kwargs.get("stream", "live"))


def fresh_world(confirm: int = 1) -> ObservableWorld:
    return ObservableWorld(WorldConfig(confirm_frames=confirm))


def make_frame(h: int = 64, w: int = 96, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (h, w, 3), dtype=np.uint8)


# ---------------------------------------------------------------------------
# 1. State reduction and persistence
# ---------------------------------------------------------------------------
def test_persistence_and_duplicates() -> None:
    w = fresh_world(confirm=2)
    s1 = w.observe(obs(1, VisualSignals(hud_free=0.46)))
    check("free_needs_confirmation", s1.state == WorldState.TRANSITION
          and not s1.actionable and s1.confirmed_frames == 1)

    dup = w.observe(obs(1, VisualSignals(hud_free=0.46)))
    check("duplicate_does_not_advance_streak",
          dup.duplicate and dup.confirmed_frames == 1
          and not dup.actionable and dup.state == WorldState.TRANSITION)

    s2 = w.observe(obs(2, VisualSignals(hud_free=0.46)))
    check("free_confirms_on_unique_frames",
          s2.state == WorldState.FREE_CONFIRMED and s2.actionable
          and s2.confirmed_frames == 2)

    # A duplicate frame cannot complete a *new* transition either.
    a = w.observe(obs(3, VisualSignals(hud_free=0.0, line_cast=True)))
    b = w.observe(obs(3, VisualSignals(hud_free=0.0, line_cast=True)))
    c = w.observe(obs(4, VisualSignals(hud_free=0.0, line_cast=True)))
    check("duplicate_cannot_enable_transition",
          a.state == WorldState.TRANSITION and b.duplicate
          and b.state == WorldState.TRANSITION
          and c.state == WorldState.LINE_CAST and c.actionable)

    # The same sequence in the action gate: a duplicated snapshot is denied.
    gate = ActionGate(w.config)
    decl = ActionDeclaration.create(action=ActionKind.HOLD, snapshot=c,
                                    now=T0, max_duration_s=0.45,
                                    deadline_s=0.6)
    denied = gate.evaluate(decl, c, now=T0, duplicate=True)
    check("duplicate_frame_action_denied",
          denied.status == ActionStatus.DENIED_DUPLICATE_FRAME
          and not denied.allowed)


def test_hud_priority_and_conflicts() -> None:
    w = fresh_world(1)
    line = w.observe(obs(1, VisualSignals(hud_free=0.46, line_cast=True)))
    check("hud_false_free_with_line_not_free",
          line.state == WorldState.LINE_CAST
          and "hud_free_vs_line_cast" in line.conflicts
          and line.state != WorldState.FREE_CONFIRMED)

    w = fresh_world(1)
    reel = w.observe(obs(1, VisualSignals(hud_free=0.46, reel_button=True)))
    check("reel_dominates_generic_hud",
          reel.state == WorldState.REELING and reel.actionable
          and "hud_free_vs_reel" in reel.conflicts)

    w = fresh_world(1)
    bite = w.observe(obs(1, VisualSignals(hud_free=0.46, bite=True,
                                          bite_glow=0.3)))
    check("hud_false_free_with_bite_not_free",
          bite.state == WorldState.BITE
          and "hud_free_vs_bite" in bite.conflicts)

    w = fresh_world(1)
    blocked = w.observe(obs(1, VisualSignals(hud_free=0.46,
                                             blocking_overlay=True)))
    check("overlay_blocks", blocked.state == WorldState.BLOCKED
          and not blocked.actionable)

    w = fresh_world(1)
    weak = w.observe(obs(1, VisualSignals(reel_line=True)))
    check("weak_reel_signal_is_unknown", weak.state == WorldState.UNKNOWN
          and not weak.actionable)

    w = fresh_world(1)
    none = w.observe(obs(1, VisualSignals()))
    check("no_signal_is_unknown", none.state == WorldState.UNKNOWN
          and not none.actionable)


def test_stale_and_stream_loss() -> None:
    w = fresh_world(1)
    stale = w.observe(obs(1, VisualSignals(hud_free=0.46), at=T0 + 2.5))
    check("stale_frame_invalidates", stale.state == WorldState.UNKNOWN
          and "stale_frame" in stale.reason and not stale.actionable)

    w = fresh_world(1)
    lost = w.observe(obs(1, VisualSignals(hud_free=0.46), stream="lost"))
    check("stream_loss_invalidates", lost.state == WorldState.UNKNOWN
          and not lost.actionable and "stream_invalid" in lost.reason)

    w = fresh_world(1)
    bad_time = w.observe(obs(1, VisualSignals(hud_free=0.46),
                             time_valid=False))
    check("unverified_time_invalidates", bad_time.state == WorldState.UNKNOWN
          and not bad_time.actionable)

    w = fresh_world(1)
    bad_geom = w.observe(obs(1, VisualSignals(hud_free=0.46),
                             geometry_valid=False))
    check("expired_geometry_invalidates",
          bad_geom.state == WorldState.UNKNOWN and not bad_geom.actionable)


# ---------------------------------------------------------------------------
# 2. Action authorization
# ---------------------------------------------------------------------------
def test_action_authorization() -> None:
    w = fresh_world(1)
    snap = w.observe(obs(10, VisualSignals(hud_free=0.46)))
    gate = ActionGate(w.config)
    decl = ActionDeclaration.create(action=ActionKind.HOLD, snapshot=snap,
                                    now=T0, max_duration_s=0.45,
                                    deadline_s=0.6)
    check("action_declaration_complete",
          all(key in decl.as_dict() for key in (
              "action", "previous_state", "expected_state", "frame_id", "seq",
              "session_id", "geometry_id", "epoch_id", "deadline_mono",
              "max_duration_s")))

    allowed = gate.evaluate(decl, snap, now=T0, session_id="s1",
                            geometry_id="g1", epoch_id="e1")
    check("action_allowed_when_everything_matches", allowed.allowed)

    expired = gate.evaluate(decl, snap, now=T0 + 0.7, session_id="s1",
                            geometry_id="g1", epoch_id="e1")
    check("expired_action_denied",
          expired.status == ActionStatus.DENIED_EXPIRED and not expired.allowed)

    wrong_session = gate.evaluate(decl, snap, now=T0, session_id="s2",
                                  geometry_id="g1", epoch_id="e1")
    check("session_change_denied",
          wrong_session.status == ActionStatus.DENIED_SESSION)

    wrong_geom = gate.evaluate(decl, snap, now=T0, session_id="s1",
                               geometry_id="g2", epoch_id="e1")
    check("geometry_change_denied",
          wrong_geom.status == ActionStatus.DENIED_GEOMETRY)

    wrong_epoch = gate.evaluate(decl, snap, now=T0, session_id="s1",
                                geometry_id="g1", epoch_id="e2")
    check("epoch_change_denied",
          wrong_epoch.status == ActionStatus.DENIED_EPOCH)

    stale_decl = ActionDeclaration.create(action=ActionKind.HOLD, snapshot=snap,
                                          now=T0, max_duration_s=0.45,
                                          deadline_s=0.6)
    other = w.observe(obs(11, VisualSignals(hud_free=0.46)))
    stale = gate.evaluate(stale_decl, other, now=T0, session_id="s1",
                          geometry_id="g1", epoch_id="e1")
    check("old_frame_cannot_authorize_new_action",
          stale.status == ActionStatus.DENIED_STALE_FRAME)

    # Opaque states never authorize an autonomous action, but safety actions
    # (release / stop) always pass.
    for state_name in ("unknown", "transition", "blocked"):
        opaque = snap
        w2 = fresh_world(1)
        if state_name == "unknown":
            opaque = w2.observe(obs(20, VisualSignals()))
        elif state_name == "transition":
            w2 = ObservableWorld(WorldConfig(confirm_frames=2))
            opaque = w2.observe(obs(20, VisualSignals(hud_free=0.46)))
        else:
            opaque = w2.observe(obs(20, VisualSignals(blocking_overlay=True)))
        for kind in (ActionKind.HOLD, ActionKind.RETRACT, ActionKind.RECAST):
            d = ActionDeclaration.create(action=kind, snapshot=opaque, now=T0,
                                         max_duration_s=0.5, deadline_s=1.0)
            decision = gate.evaluate(d, opaque, now=T0)
            check(f"opaque_{state_name}_{kind.value}_denied",
                  not decision.allowed
                  and decision.status in (ActionStatus.DENIED_OPAQUE,
                                          ActionStatus.DENIED_TRANSITION,
                                          ActionStatus.DENIED_STATE))
        release = ActionDeclaration.create(action=ActionKind.RELEASE,
                                           snapshot=opaque, now=T0,
                                           max_duration_s=0.1, deadline_s=0.1)
        stop = ActionDeclaration.create(action=ActionKind.STOP, snapshot=opaque,
                                        now=T0, max_duration_s=0.1,
                                        deadline_s=0.1)
        check(f"opaque_{state_name}_release_allowed",
              gate.evaluate(release, opaque, now=T0).allowed)
        check(f"opaque_{state_name}_stop_allowed",
              gate.evaluate(stop, opaque, now=T0).allowed)

    rel = ActionDeclaration.create(action=ActionKind.RELEASE, snapshot=snap,
                                   now=T0, max_duration_s=0.1, deadline_s=0.1)
    decision = gate.evaluate(rel, snap, now=T0, session_id="s1",
                             geometry_id="g1", epoch_id="e1")
    check("release_is_sent_not_confirmed",
          decision.allowed and decision.release_confirmation == "sent"
          and decision.release_confirmation != "confirmed")


# ---------------------------------------------------------------------------
# 3. Result classification and attempt ledger
# ---------------------------------------------------------------------------
def test_classification_and_ledger() -> None:
    cases = [
        ("escape", ResultEvidence(escape_signal=True), AttemptOutcome.ESCAPED),
        ("line_break", ResultEvidence(line_break_signal=True),
         AttemptOutcome.LINE_BROKE),
        ("no_bite", ResultEvidence(no_bite=True), AttemptOutcome.NO_BITE),
        ("cancelled", ResultEvidence(cancelled=True), AttemptOutcome.CANCELLED),
        ("stopped", ResultEvidence(stopped=True), AttemptOutcome.INDETERMINATE),
        ("error", ResultEvidence(error=True), AttemptOutcome.INDETERMINATE),
        ("disconnected", ResultEvidence(disconnected=True),
         AttemptOutcome.INDETERMINATE),
        ("no_evidence", ResultEvidence(), AttemptOutcome.INDETERMINATE),
        ("toast_only", ResultEvidence(toast_candidate=90.0,
                                      result_window_frames=3),
         AttemptOutcome.INDETERMINATE),
        ("ambiguous_strong", ResultEvidence(escape_signal=True,
                                            line_break_signal=True),
         AttemptOutcome.INDETERMINATE),
    ]
    for name, evidence, expected in cases:
        got = classify_result(evidence)
        check(f"classify_{name}", got.outcome == expected,
              got.outcome.value)

    positive = ResultEvidence(positive_catch=True, positive_accredited=True,
                              positive_source="manual", result_window_frames=2)
    got = classify_result(positive)
    check("positive_not_accredited_in_e03",
          got.outcome == AttemptOutcome.INDETERMINATE
          and "positive_not_accredited" in got.reason)
    check("e07_switch_is_off", E07_POSITIVE_ACCREDITED is False)

    ledger = AttemptLedger()
    a1 = ledger.start(attempt_id="a1")
    first = ledger.finish(a1, outcome=AttemptOutcome.INDETERMINATE,
                          reason="test")
    second = ledger.finish(a1, outcome=AttemptOutcome.NO_BITE, reason="dup")
    counts = ledger.counts()
    check("single_terminal_per_attempt", first and not second
          and counts["terminals"] == 1 and a1.ignored_terminals == 1
          and counts["one_terminal_per_attempt"])
    check("duplicate_terminal_counted",
          counts["duplicate_terminals"] == 1 and ledger.duplicate_terminals == 1)

    a2 = ledger.start(attempt_id="a2")
    ledger.finish(a2, outcome=AttemptOutcome.LINE_BROKE)
    a3 = ledger.start(attempt_id="a3")
    ledger.finish(a3, outcome=AttemptOutcome.CONFIRMED_CATCH)
    c = ledger.counts()
    check("counters_derive_from_terminals",
          c["attempts"] == 3 and c["terminals"] == 3
          and c["confirmed_catches"] == 1 and c["line_breaks"] == 1
          and c["indeterminate"] == 1)

    open_ledger = AttemptLedger()
    open_ledger.start(attempt_id="open")
    check("open_attempt_detected",
          len(open_ledger.open_attempts()) == 1
          and not open_ledger.counts()["one_terminal_per_attempt"])


# ---------------------------------------------------------------------------
# 4. Real frames from the tablet
# ---------------------------------------------------------------------------
FRAMES = ROOT / "artifacts/e03/physical/transitions_01/frames"


def test_real_frame_signals() -> dict:
    report: dict = {}
    if not FRAMES.is_dir():
        check("physical_frames_present", False, str(FRAMES))
        return report
    sv = StateVision()
    specs = [
        ("001_free_idle.png", WorldState.FREE_CONFIRMED, False),
        ("002_rod_equipped.png", WorldState.ROD_EQUIPPED, False),
        ("003_aim.png", WorldState.ROD_EQUIPPED, False),
        ("004_line_cast.png", WorldState.LINE_CAST, True),
        ("005_bite_gold.png", WorldState.BITE, False),
        ("006_tension_icon.png", WorldState.BITE, False),
        ("007_reeling_red.png", WorldState.REELING, False),
        ("008_result_free.png", WorldState.FREE_CONFIRMED, False),
    ]
    for idx, (name, expected, cast) in enumerate(specs):
        path = FRAMES / name
        frame_img = cv2.imread(str(path))
        if frame_img is None:
            check(f"physical_{name}_readable", False)
            continue
        signals, metrics = sv.signals(frame_img)
        w = fresh_world(1)
        if cast:
            w.note_cast_sent()
        snap = w.observe(Observation(
            frame=FrameRef(name, idx, "physical", "physical", "physical", T0),
            signals=signals, observed_mono=T0))
        ok = snap.state == expected
        check(f"physical_{name}_state", ok,
              {"expected": expected.value, "got": snap.state.value,
               "evidence": list(snap.evidence),
               "metrics": metrics.as_dict()})
        report[name] = {"expected": expected.value, "got": snap.state.value,
                        "actionable": snap.actionable,
                        "signals": signals.as_dict(),
                        "metrics": metrics.as_dict()}

    # Tension icon must be distinguished from the idle action icon.
    check("physical_tension_icon_differs",
          report.get("006_tension_icon.png", {}).get("signals", {})
          .get("action_similarity", 1.0) < 0.80)
    check("physical_bite_glow",
          (report.get("005_bite_gold.png", {}).get("signals", {})
           .get("bite_glow") or 0.0) >= 0.12)
    return report


# ---------------------------------------------------------------------------
# 5. Live release path: STOP with an active contact
# ---------------------------------------------------------------------------
class SpyClient:
    info = "spy"
    max_fps = 12
    bitrate = 900_000

    def __init__(self) -> None:
        self.hold_starts = 0
        self.hold_ends = 0
        self.session_id = "spy-session"

    def hold_start(self, x, y):
        self.hold_starts += 1

    def hold_end(self, x, y):
        self.hold_ends += 1

    def frame_packet(self):
        return None

    def tap(self, x, y, hold_s=0.06):
        self.hold_starts += 1
        self.hold_ends += 1


class DummyVision:
    def tool_panel_score(self, frame):
        return 0.46

    def detect_bite(self, frame):
        return None

    def detect_bobber(self, frame):
        return None

    def detect_red_line(self, frame):
        return None

    def score_catch_toast(self, frame):
        return 0.0


def test_stop_release(tmp: Path) -> None:
    rec = RunRecorder(tmp / "stop", frames=False)
    client = SpyClient()
    fisher = SemiAutoFisher(client, run_dir=tmp / "stop", recorder=rec,
                            vision=DummyVision(), log=lambda _m: None)
    fisher._down = True
    fisher._down_at = time.monotonic() - 0.4
    fisher._down_xy = (10.0, 20.0)
    fisher._release(reason="stop")
    check("stop_releases_active_contact", client.hold_ends == 1)
    fisher._current_attempt = fisher.ledger.start(attempt_id="stop1")
    fisher._finalize_attempt(ResultEvidence(stopped=True),
                             reason="run_shutdown")
    stats = rec.close(final_summary={"attempts": []}, timeout_s=5.0)
    events = [json.loads(line) for line in
              (tmp / "stop" / "events.jsonl").read_text().splitlines()
              if line.strip()]
    up = [e for e in events if e.get("event") == "touch"
          and (e.get("data") or {}).get("action") == "up"]
    check("stop_release_marks_sent_not_confirmed",
          bool(up) and up[0]["data"].get("release_confirmation") == "sent"
          and up[0]["data"].get("release_confirmed") is False)
    check("stop_attempt_has_one_terminal",
          fisher.ledger.counts()["terminals"] == 1
          and fisher.ledger.counts()["open"] == 0)

    # A failed transport must not be reported as a sent release.
    class FailClient(SpyClient):
        def hold_end(self, x, y):
            raise OSError("control socket closed")

    rec2 = RunRecorder(tmp / "release_fail", frames=False)
    fail = SemiAutoFisher(FailClient(), run_dir=tmp / "release_fail",
                          recorder=rec2, vision=DummyVision(),
                          log=lambda _m: None)
    fail._down = True
    fail._down_at = time.monotonic() - 0.3
    fail._down_xy = (5.0, 6.0)
    fail._release(reason="stop")
    rec2.close(final_summary={"attempts": []}, timeout_s=5.0)
    fail_events = [json.loads(line) for line in
                   (tmp / "release_fail" / "events.jsonl").read_text().splitlines()
                   if line.strip()]
    fail_up = [e for e in fail_events if e.get("event") == "touch"
               and (e.get("data") or {}).get("action") == "up"]
    check("release_transport_failure_not_sent",
          bool(fail_up)
          and fail_up[0]["data"].get("release_confirmation") == "failed"
          and fail_up[0]["data"].get("release_confirmed") is False)


# ---------------------------------------------------------------------------
# 5b. Real _reel control flow: minigame end -> release -> transition
# ---------------------------------------------------------------------------
class ReelClient(SpyClient):
    max_fps = 12
    bitrate = 900_000

    def __init__(self) -> None:
        super().__init__()
        self.session_id = "s1"
        self.seq = 0
        self.grabber = type("G", (), {"geometry": type("Gm", (), {
            "geometry_id": "g1"})()})()

    def frame_packet(self):
        self.seq += 1
        now = time.monotonic()
        return FramePacket(
            img=make_frame(64, 96, seed=self.seq), seq=self.seq,
            pts_us=self.seq * 1000, recv_mono=now, decode_mono=now,
            publish_mono=now, consume_mono=now, width=96, height=64,
            session_id="s1", geometry_id="g1", geometry_generation=1,
            epoch_id="e1", session_epoch=1, packet_seq=self.seq,
            decode_index=self.seq, pts_identity=PTS_VERIFIED,
            time_valid=True, actionable=True)


def test_reel_transition(tmp: Path) -> None:
    import petit.semiauto as semiauto_mod

    rec = RunRecorder(tmp / "reel", frames=False)
    client = ReelClient()
    fisher = SemiAutoFisher(client, run_dir=tmp / "reel", recorder=rec,
                            vision=DummyVision(), log=lambda _m: None)
    fisher.reel_timeout_s = 8.0
    base = WorldSnapshot(
        state=WorldState.BITE, actionable=True, reason="confirmed",
        evidence=("bite_glow",), frame_id="g1:1", seq=1, session_id="s1",
        geometry_id="g1", epoch_id="e1", confirmed_frames=1, age_s=0.02)
    fisher._last_world = base
    calls = {"n": 0}

    def fake_observe(pkt, **_kwargs):
        calls["n"] += 1
        frame_id = getattr(pkt, "frame_id", f"g1:{getattr(pkt, 'seq', 0)}")
        if calls["n"] >= 120:
            return WorldSnapshot(
                state=WorldState.TRANSITION, actionable=False,
                reason="pending_confirmation",
                evidence=("hud_free:0.45",), frame_id=frame_id,
                seq=pkt.seq, session_id="s1", geometry_id="g1",
                epoch_id="e1", confirmed_frames=1, age_s=0.0)
        return WorldSnapshot(
            state=WorldState.REELING, actionable=True, reason="confirmed",
            evidence=("reel_button",), frame_id=frame_id, seq=pkt.seq,
            session_id="s1", geometry_id="g1", epoch_id="e1",
            confirmed_frames=1, age_s=0.0)

    fisher._observe = fake_observe
    old_heartbeat = semiauto_mod.HEARTBEAT_HOLD_S
    semiauto_mod.HEARTBEAT_HOLD_S = 10.0
    try:
        result = fisher._reel()
    finally:
        semiauto_mod.HEARTBEAT_HOLD_S = old_heartbeat
        rec.close(final_summary={"attempts": []}, timeout_s=5.0)
    events = [json.loads(line) for line in
              (tmp / "reel" / "events.jsonl").read_text().splitlines()
              if line.strip()]
    ups = [e for e in events if e.get("event") == "touch"
           and (e.get("data") or {}).get("action") == "up"]
    check("reel_minigame_end_releases_and_transitions",
          result.outcome == "minigame_ended"
          and client.hold_ends >= 1
          and fisher.world.snapshot.state == WorldState.TRANSITION,
          {"outcome": result.outcome, "hold_ends": client.hold_ends,
           "world": fisher.world.snapshot.state.value})
    check("reel_end_up_is_sent",
          bool(ups)
          and ups[-1]["data"].get("release_confirmation") == "sent")


# ---------------------------------------------------------------------------
# 6. Static contracts in the live code
# ---------------------------------------------------------------------------
def test_static_contracts() -> None:
    src = (ROOT / "src/petit/semiauto.py").read_text(encoding="utf-8")
    check("no_catch_from_idle_hud",
          'outcome = "caught"' not in src
          and 'totals"]["catches"] += 1' not in src)
    check("minigame_end_uses_transition",
          "minigame_ended" in src and "begin_transition" in src)
    release_idx = src.index('self._release(reason="shutdown")')
    finalize_idx = src.index("_finalize_attempt(", release_idx)
    close_idx = src.index("self.rec.close(final_summary=self.summary)")
    check("release_before_recorder_close",
          release_idx < finalize_idx < close_idx)
    check("unknown_states_block_live_actions",
          "snapshot_is_opaque" in src and "action_denied" in src)
    check("result_uses_shared_classifier",
          "classify_result(evidence)" in src)


# ---------------------------------------------------------------------------
# 7. Replay: live_auto_03 and synthetic terminal classes
# ---------------------------------------------------------------------------
def _write_run(root: Path, name: str, events: list[tuple]) -> Path:
    run = root / name
    run.mkdir(parents=True, exist_ok=True)
    lines = []
    mono = 10_000.0
    for index, item in enumerate(events):
        event, data, state, seq = (list(item) + [None, None, None])[:4]
        rec = {"t": 1_700_000_000.0 + index * 0.1,
               "mono": mono + index * 0.1,
               "event": event, "state": state, "data": data or {}}
        if seq is not None:
            rec["seq"] = seq
        lines.append(json.dumps(rec))
    (run / "events.jsonl").write_text("\n".join(lines) + "\n",
                                      encoding="utf-8")
    return run


def test_replays(tmp: Path) -> dict:
    live = replay_run(ROOT / "artifacts/fishing/live_auto_03")
    report = live["report"]
    check("live_auto_03_passed", report["passed"], report["checks"])
    check("live_auto_03_single_terminal",
          report["counts"]["terminals"] == 1
          and report["counts"]["one_terminal_per_attempt"])
    check("live_auto_03_indeterminate",
          report["terminal"]["outcome"] == "indeterminate")
    check("live_auto_03_zero_confirmed",
          report["counts"]["confirmed_catches"] == 0)
    check("live_auto_03_legacy_label_preserved",
          report["historical_label"] == "caught"
          and report["historical_label_preserved"])
    check("live_auto_03_no_recast_retract_on_opaque",
          report["duplicates"]["opaque_autonomous_actions"] == 0)
    check("live_auto_03_duplicate_reholds_flagged",
          report["duplicates"]["duplicate_frame_actions"] > 0,
          report["duplicates"]["duplicate_frame_actions"])

    specs = [
        ("no_bite", [
            ("run_start", {"mode": "manual"}, None, None),
            ("cast_start", {"source": "auto"}, "casting", 5),
            ("bobber", {"x": 400, "y": 300}, "wait_bite", 6),
            ("bite_timeout", {"timeout_s": 30}, "idle", 7),
            ("run_end", {"attempts": 1}, None, None),
        ], AttemptOutcome.NO_BITE.value),
        ("cancelled", [
            ("run_start", {}, None, None),
            ("cast_start", {}, "casting", 5),
            ("cast_cancelled", {"reason": "world_free"}, "idle", 6),
            ("run_end", {}, None, None),
        ], AttemptOutcome.CANCELLED.value),
        ("stopped", [
            ("run_start", {}, None, None),
            ("cast_start", {}, "casting", 5),
            ("bobber", {}, "wait_bite", 6),
            ("bite", {"cc": 0.9}, "reel", 7),
            ("touch", {"action": "down", "reason": "bite_hookset",
                       "seq": 7}, "reel", 7),
            ("touch", {"action": "up", "reason": "stop", "seq": 8},
             "reel", 8),
            ("run_end", {}, None, None),
        ], AttemptOutcome.INDETERMINATE.value),
        ("error", [
            ("run_start", {}, None, None),
            ("cast_start", {}, "casting", 5),
            ("error", {"error": "transport"}, "casting", 6),
            ("run_end", {}, None, None),
        ], AttemptOutcome.INDETERMINATE.value),
        ("positive_not_accredited", [
            ("run_start", {}, None, None),
            ("cast_start", {}, "casting", 5),
            ("bobber", {}, "wait_bite", 6),
            ("bite", {"cc": 0.9}, "reel", 7),
            ("reel_result", {"outcome": "caught", "evidence": "e07_positive",
                             "toast_score": 88.0, "idle": True}, "result", 20),
            ("run_end", {}, None, None),
        ], AttemptOutcome.INDETERMINATE.value),
    ]
    results = {}
    for name, events, expected in specs:
        run = _write_run(tmp / "runs", name, events)
        payload = replay_run(run)
        outcome = payload["report"]["terminal"]["outcome"]
        ok = (outcome == expected
              and payload["report"]["counts"]["terminals"] == 1
              and payload["report"]["counts"]["open"] == 0)
        check(f"replay_{name}", ok, {"expected": expected, "got": outcome})
        results[name] = payload["report"]
    results["live_auto_03"] = report
    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="e03-verify-"))
    physical = {}
    replays = {}
    try:
        test_persistence_and_duplicates()
        test_hud_priority_and_conflicts()
        test_stale_and_stream_loss()
        test_action_authorization()
        test_classification_and_ledger()
        physical = test_real_frame_signals()
        test_stop_release(tmp)
        test_reel_transition(tmp)
        test_static_contracts()
        replays = test_replays(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for c in CHECKS if c["pass"])
    failed = len(CHECKS) - passed
    report = {
        "schema": "petit.e03.verification.v1",
        "branch": BRANCH,
        "initial_sha": INITIAL_SHA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "e07_positive_accredited": E07_POSITIVE_ACCREDITED,
        "summary": {"checks": len(CHECKS), "passed": passed,
                    "failed": failed, "ok": failed == 0},
        "checks": CHECKS,
        "physical_frames": physical,
        "replays": {name: {
            "terminal": r["terminal"],
            "counts": r["counts"],
            "duplicates": r["duplicates"],
            "checks": r["checks"],
        } for name, r in replays.items()},
    }
    out = ROOT / "artifacts" / "e03" / "e03_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"summary": report["summary"], "out": str(out)},
                     indent=2))
    if failed:
        for item in CHECKS:
            if not item["pass"]:
                print(f"FAIL {item['id']}: {item['detail']}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())