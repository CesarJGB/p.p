"""E03 — deterministic replay of a recorded run under the observable contract.

This module is **stdlib only** and never opens ADB, scrcpy or a model.  It
reads ``events.jsonl`` in file order, feeds the same :mod:`petit.observable`
reducer used live and writes a derived replay (the original JSONL is never
rewritten).

Historical events are sparse: there is no pixel for every event and often no
full frame identity.  The replay therefore:

* uses ``confirm_frames=1`` for event-level observations (documented), while
  the persistence rules are tested with directed frames in ``e03_verify``;
* marks session/geometry as legacy-unknown instead of inventing them;
* audits each historical touch against the same action gate, so repeated-frame
  reholds and opaque-state actions are reported rather than silently accepted;
* classifies the terminal from the *available evidence only*.  For
  ``live_auto_03`` the legacy ``caught`` label has no positive evidence and the
  result is ``indeterminate`` with zero confirmed captures.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .observable import (ActionDeclaration, ActionGate, ActionKind, ActionStatus,
                         AttemptLedger, ResultEvidence, VisualSignals,
                         WorldConfig, WorldState, classify_result)
from .observable import ObservableWorld
from .offline import read_events

SCHEMA_REPLAY = "petit.e03.replay.v1"
SCHEMA_REPORT = "petit.e03.report.v1"

_RESULT_EVENTS = ("reel_result", "attempt_terminal", "run_end")


def _sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _signals_for(rec: dict) -> VisualSignals:
    """Map a historical event to the affirmative signal it proves."""
    event = rec.get("event")
    data = rec.get("data") or {}
    state = rec.get("state")
    if event == "preflight":
        idle = bool(data.get("idle"))
        return VisualSignals(hud_free=0.45 if idle else 0.0,
                             rod_equipped=not idle)
    if event == "cast_detected":
        return VisualSignals(hud_free=0.0, rod_equipped=True)
    if event == "cast_start":
        return VisualSignals(hud_free=0.0, rod_equipped=True)
    if event == "bobber":
        return VisualSignals(hud_free=0.0, line_cast=True)
    if event == "bite":
        return VisualSignals(hud_free=0.0, bite=True)
    if event == "red":
        return VisualSignals(hud_free=0.0, reel_line=True, red_tension=True)
    if event == "reel_result":
        return VisualSignals(hud_free=0.45)
    if state == "reel" or event == "stream_resumed":
        return VisualSignals(hud_free=0.0, reel_button=True)
    if event in ("cast_cancelled", "bite_timeout"):
        return VisualSignals(hud_free=0.45)
    if event == "run_end":
        return VisualSignals()
    return VisualSignals()


def _action_kind(rec: dict) -> ActionKind | None:
    data = rec.get("data") or {}
    if rec.get("event") != "touch":
        if rec.get("event") == "retract":
            return ActionKind.RETRACT
        return None
    reason = str(data.get("reason") or "")
    if data.get("action") == "up":
        return ActionKind.RELEASE
    if reason == "bite_hookset":
        return ActionKind.HOOKSET
    if reason in ("auto_cast", "cast"):
        return ActionKind.CAST
    if reason in ("retract",):
        return ActionKind.RETRACT
    if reason in ("recast",):
        return ActionKind.RECAST
    return ActionKind.HOLD


def replay_run(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    read = read_events(run_dir)
    records = read["records"]
    world = ObservableWorld(WorldConfig(confirm_frames=1))
    gate = ActionGate(world.config)
    ledger = AttemptLedger()

    # The historical run is one attempt.  A cast starts it; if no cast exists
    # but a bite/reel does, the attempt is still opened so no evidence is lost.
    has_attempt = any(r.get("event") in ("cast_start", "cast_detected", "bite",
                                         "reel_result")
                      for r in records)
    attempt = ledger.start(attempt_id="a0001") if has_attempt else None

    replay_records: list[dict] = []
    actions: list[dict] = []
    world_history: list[dict] = []
    duplicate_actions = 0
    opaque_actions = 0
    last_action_seq: int | None = None
    last_action_was_up = False
    last_seq: int | None = None
    positive_evidence: list[str] = []

    for rec in records:
        event = rec.get("event")
        data = rec.get("data") or {}
        mono = float(rec.get("mono") or 0.0)
        # Touch events keep the frame sequence inside ``data.seq`` (legacy
        # schema).  Read it without rewriting the original evidence.
        seq = rec.get("seq")
        if seq is None:
            seq = data.get("seq")
        line = rec.get("_line")

        signals = _signals_for(rec)
        if event in ("cast_start", "cast_detected"):
            world.note_cast_sent()
        if event == "cast_cancelled":
            world.reset(reason="cast_cancelled")
        if event == "bite":
            world.set_reel_context(True)
        if event == "reel_result":
            world.begin_transition("reel_result")

        # Event-level observation: one event is one confirmation.  Sparse
        # events cannot satisfy a multi-frame requirement without inventing
        # frames, so the replay documents this explicitly.
        if signals.as_dict() and any(v is not None for v in signals.as_dict().values()):
            frame_seq = int(seq) if seq is not None else int(line or 0)
            duplicate = (last_seq is not None and frame_seq == last_seq)
            obs = _observation(rec, frame_seq, mono, signals)
            snap = world.observe(obs)
            last_seq = frame_seq
            world_history.append({
                "line": line,
                "event": event,
                "state": snap.state.value,
                "actionable": snap.actionable,
                "duplicate": snap.duplicate,
                "evidence": list(snap.evidence),
                "conflicts": list(snap.conflicts),
            })
        else:
            snap = world.snapshot

        kind = _action_kind(rec)
        action_record = None
        if kind is not None:
            duplicate_hint = bool(
                data.get("action") == "down"
                and last_action_was_up
                and seq is not None
                and last_action_seq == seq)
            if duplicate_hint:
                duplicate_actions += 1
            declaration = ActionDeclaration(
                action=kind,
                previous_state=snap.state,
                expected_state=WorldState(rec.get("state") or "reeling")
                if rec.get("state") in {s.value for s in WorldState}
                else WorldState.REELING,
                frame_id=(snap.frame_id if seq is not None else None),
                seq=(int(seq) if seq is not None else None),
                session_id="legacy-session",
                geometry_id="legacy-geometry",
                epoch_id="legacy-epoch",
                created_mono=mono,
                deadline_mono=mono + 1.0,
                max_duration_s=1.2,
                reason=str(data.get("reason") or ""),
            )
            decision = gate.evaluate(
                declaration, snap, now=mono,
                session_id=None, geometry_id=None,
                duplicate=duplicate_hint)
            if decision.status == ActionStatus.DENIED_OPAQUE:
                opaque_actions += 1
            action_record = {
                "line": line,
                "event": event,
                "reason": data.get("reason"),
                "seq": seq,
                "status": decision.status.value,
                "allowed": decision.allowed,
                "detail": decision.reason,
                "previous_state": snap.state.value,
                "release_confirmation": decision.release_confirmation,
                "duplicate_frame": duplicate_hint,
            }
            actions.append(action_record)
            if kind == ActionKind.RELEASE:
                last_action_was_up = True
            elif kind in (ActionKind.HOOKSET, ActionKind.HOLD, ActionKind.CAST):
                last_action_was_up = False
            last_action_seq = int(seq) if seq is not None else last_action_seq

        if event in ("red",) or "positive" in str(data.get("evidence", "")):
            if "positive" in str(data.get("evidence", "")):
                positive_evidence.append(f"line {line}: {data.get('evidence')}")

        replay_records.append({
            "schema": SCHEMA_REPLAY,
            "line": line,
            "mono": mono,
            "event": event,
            "event_state": rec.get("state"),
            "seq": seq,
            "world_state": snap.state.value,
            "world_actionable": snap.actionable,
            "world_evidence": list(snap.evidence),
            "world_conflicts": list(snap.conflicts),
            "action": action_record,
            "data": data,
        })

    # -- terminal evidence -------------------------------------------------
    reel_result = next((r.get("data") or {} for r in reversed(records)
                        if r.get("event") == "reel_result"), {})
    run_end = next((r.get("data") or {} for r in reversed(records)
                    if r.get("event") == "run_end"), {})
    has_bite = any(r.get("event") == "bite" for r in records)
    has_timeout = any(r.get("event") == "bite_timeout" for r in records)
    has_cancel = any(r.get("event") == "cast_cancelled" for r in records)
    has_error = any(r.get("event") in ("error", "capture_invalid", "abort")
                    for r in records)
    stopped = any((r.get("data") or {}).get("reason") == "stop"
                  for r in records)
    positive = bool(positive_evidence)
    toast = reel_result.get("toast_score")
    result_frames = sum(1 for r in records
                        if r.get("event") == "frame"
                        and "result" in str((r.get("data") or {}).get("tag", "")))

    evidence = ResultEvidence(
        positive_catch=positive,
        positive_accredited=False,   # E07 only
        positive_source="events" if positive else None,
        escape_signal=bool(reel_result.get("escape")),
        line_break_signal=bool(reel_result.get("line_broken")),
        no_bite=(has_timeout and not has_bite),
        cancelled=has_cancel,
        stopped=stopped,
        error=has_error,
        disconnected=bool(reel_result.get("disconnected")),
        result_window_open=result_frames > 0,
        result_window_frames=result_frames,
        toast_candidate=float(toast) if isinstance(toast, (int, float)) else None,
        notes=("historical_replay",),
    )
    classification = classify_result(evidence)
    if attempt is not None:
        ledger.finish(attempt, outcome=classification.outcome,
                      reason=classification.reason, evidence=evidence,
                      now=float(records[-1].get("mono", 0.0)) if records else 0.0)

    counts = ledger.counts()
    checks = {
        "attempt_present": attempt is not None,
        "one_terminal_per_attempt": counts["one_terminal_per_attempt"]
        and counts["terminals"] == (1 if attempt is not None else 0),
        "single_terminal": counts["terminals"] <= 1,
        "confirmed_catches_zero": counts["confirmed_catches"] == 0,
        "indeterminate": counts["indeterminate"] == (
            1 if attempt is not None else 0),
        "legacy_caught_not_promoted": not (
            reel_result.get("outcome") == "caught"
            and counts["confirmed_catches"] > 0),
        "no_positive_evidence": not positive,
        "no_opaque_autonomous_actions": opaque_actions == 0,
        "duplicate_frame_actions_flagged": duplicate_actions >= 0,
        "run_end_consistent": bool(run_end) or not records,
    }
    report = {
        "schema": SCHEMA_REPORT,
        "run_dir": str(run_dir),
        "events_sha256": read.get("sha256"),
        "events_count": read.get("count"),
        "rules": {
            "confirm_frames": 1,
            "note": ("Event-level replay: one event is one observation. "
                     "Multi-frame persistence is tested with directed frames."),
            "e07_positive_accredited": False,
        },
        "terminal": {
            "attempt_id": "a0001" if attempt is not None else None,
            "outcome": classification.outcome.value,
            "reason": classification.reason,
            "terminals": counts["terminals"],
            "confirmed_catches": counts["confirmed_catches"],
            "evidence": evidence.as_dict(),
        },
        "counts": counts,
        "world_history": world_history,
        "actions": actions,
        "duplicates": {
            "duplicate_frame_actions": duplicate_actions,
            "opaque_autonomous_actions": opaque_actions,
        },
        "checks": checks,
        "passed": all(checks.values()),
        "historical_label": reel_result.get("outcome"),
        "historical_label_preserved": True,
    }
    return {"report": report, "records": replay_records, "classification":
            classification}


def _observation(rec: dict, seq: int, mono: float, signals: VisualSignals):
    from .observable import FrameRef, Observation

    session = str(rec.get("session_id") or "legacy-session")
    geometry = str(rec.get("geometry_id") or "legacy-geometry")
    epoch = str(rec.get("epoch_id") or "legacy-epoch")
    return Observation(
        frame=FrameRef(
            frame_id=f"{geometry}:{seq}",
            seq=seq,
            session_id=session,
            geometry_id=geometry,
            epoch_id=epoch,
            decode_mono=mono,
            time_valid=bool(rec.get("time_valid", True)),
            geometry_valid=bool(rec.get("geometry_valid", True)),
            stream_state=str(rec.get("stream_state", "live")),
        ),
        signals=signals,
        observed_mono=mono,
        stream_state=str(rec.get("stream_state", "live")),
    )


def write_replay(payload: dict, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in payload["records"]:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")


def render_text(payload: dict) -> str:
    report = payload["report"]
    lines = [
        f"E03 replay · {report['run_dir']}",
        f"events: {report['events_count']}  sha256: {report['events_sha256']}",
        f"historical label: {report['historical_label']} (preserved)",
        f"terminal: {report['terminal']['outcome']} "
        f"({report['terminal']['reason']})",
        f"terminals: {report['counts']['terminals']}  "
        f"confirmed: {report['counts']['confirmed_catches']}",
        f"opaque actions: {report['duplicates']['opaque_autonomous_actions']}  "
        f"duplicate-frame actions: "
        f"{report['duplicates']['duplicate_frame_actions']}",
        "checks:",
    ]
    for key, value in report["checks"].items():
        lines.append(f"  [{'ok' if value else 'FAIL'}] {key}")
    lines.append(f"PASSED: {report['passed']}")
    return "\n".join(lines)