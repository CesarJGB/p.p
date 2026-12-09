#!/usr/bin/env python3
"""E03 physical state timeline over the frames captured on the tablet.

The eight annotated frames are fed, in order, to the same
:class:`petit.observable.ObservableWorld` used live.  The script proves that
the real HUD transitions reduce to the intended states and writes a contact
sheet for visual review.

It does not connect to the tablet and does not invent a catch: the observed
attempt is classified ``indeterminate`` because E03 has no accredited positive
signal (E07 owns that evidence).  The operator's manual observation is recorded
as a note, not as engine evidence.

    PYTHONPATH=src .venv/bin/python scripts/e03_physical_states.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from petit.observable import (AttemptLedger, AttemptOutcome, FrameRef,  # noqa: E402
                              Observation, ObservableWorld, ResultEvidence,
                              WorldConfig, WorldState, classify_result)
from petit.state_vision import StateVision  # noqa: E402

FRAMES = ROOT / "artifacts/e03/physical/transitions_01/frames"
OUT = ROOT / "artifacts/e03/physical/transitions_01"

STEPS = [
    ("001_free_idle.png", WorldState.FREE_CONFIRMED, None, False),
    ("002_rod_equipped.png", WorldState.ROD_EQUIPPED, None, False),
    ("003_aim.png", WorldState.ROD_EQUIPPED, None, False),
    ("004_line_cast.png", WorldState.LINE_CAST, "cast_sent", False),
    ("005_bite_gold.png", WorldState.BITE, None, False),
    ("006_tension_icon.png", WorldState.REELING, "hookset", True),
    ("007_reeling_red.png", WorldState.REELING, None, True),
    ("008_result_free.png", WorldState.FREE_CONFIRMED, "transition", False),
]


def main() -> int:
    sv = StateVision()
    world = ObservableWorld(WorldConfig(confirm_frames=1))
    steps: list[dict] = []
    ok = True
    t = 1_000.0
    for index, (name, expected, context, _reel) in enumerate(STEPS, 1):
        path = FRAMES / name
        img = cv2.imread(str(path))
        if img is None:
            print(f"missing frame {path}", file=sys.stderr)
            return 2
        if context == "cast_sent":
            world.note_cast_sent()
        elif context == "hookset":
            world.note_hookset()
        elif context == "transition":
            world.begin_transition("minigame_ended")
        signals, metrics = sv.signals(img)
        snap = world.observe(Observation(
            frame=FrameRef(frame_id=name, seq=index, session_id="physical",
                           geometry_id="physical", epoch_id="physical",
                           decode_mono=t),
            signals=signals, observed_mono=t + 0.05))
        match = snap.state == expected
        ok = ok and match
        steps.append({
            "frame": name,
            "expected": expected.value,
            "state": snap.state.value,
            "match": match,
            "actionable": snap.actionable,
            "evidence": list(snap.evidence),
            "conflicts": list(snap.conflicts),
            "signals": signals.as_dict(),
            "metrics": metrics.as_dict(),
        })
        t += 0.5

    # The operator reported that this physical attempt caught a fish.  E03 does
    # not reclassify that observation as engine evidence: the positive is E07's.
    ledger = AttemptLedger()
    attempt = ledger.start(attempt_id="physical1")
    evidence = ResultEvidence(
        positive_catch=True,
        positive_accredited=False,
        positive_source="operator_observation",
        result_window_open=True,
        result_window_frames=1,
        toast_candidate=0.0,
        notes=("operator_reported_catch", "e07_pending"),
    )
    classification = classify_result(evidence)
    ledger.finish(attempt, outcome=classification.outcome,
                  reason=classification.reason, evidence=evidence)
    counts = ledger.counts()

    # Contact sheet (visual evidence).
    tiles = []
    for name, *_ in STEPS:
        img = cv2.imread(str(FRAMES / name))
        img = cv2.resize(img, (512, 320), interpolation=cv2.INTER_AREA)
        cv2.putText(img, name.replace(".png", ""), (12, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2,
                    cv2.LINE_AA)
        tiles.append(img)
    sheet = np.vstack([np.hstack(tiles[0:4]), np.hstack(tiles[4:8])])
    OUT.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(OUT / "contact_sheet.png"), sheet)

    report = {
        "schema": "petit.e03.physical_timeline.v1",
        "source": "tablet SM-X810, capture 1024x640 @12/900k",
        "steps": steps,
        "states_match": ok,
        "terminal": {
            "outcome": classification.outcome.value,
            "reason": classification.reason,
            "evidence": evidence.as_dict(),
            "counts": counts,
        },
        "operator_note": (
            "The operator observed a fish caught during this physical attempt. "
            "E03 preserves that as a manual observation for E07; the engine "
            "terminal remains indeterminate because no positive signal is "
            "accredited in E03."),
        "checks": {
            "real_transitions_match": ok,
            "one_terminal": counts["terminals"] == 1,
            "zero_confirmed_in_e03": counts["confirmed_catches"] == 0,
            "manual_positive_not_promoted":
                classification.outcome == AttemptOutcome.INDETERMINATE,
        },
        "contact_sheet": str(OUT / "contact_sheet.png"),
    }
    report["passed"] = all(report["checks"].values())
    (OUT / "timeline.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "checks": report["checks"],
                      "states": [(s["frame"], s["state"]) for s in steps],
                      "out": str(OUT / "timeline.json")}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())