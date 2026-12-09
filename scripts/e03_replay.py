#!/usr/bin/env python3
"""Write the E03 replay of a recorded run (stdlib only).

    PYTHONPATH=src .venv/bin/python scripts/e03_replay.py \
        artifacts/fishing/live_auto_03 \
        --out artifacts/e03/live_auto_03_replay

The original ``events.jsonl`` and ``artifacts/fishing/live_auto_03/replay.jsonl``
are read-only; this writes a new derived replay under the requested directory.
Exit code 0 means every E03 replay check passed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.e03_replay import replay_run, render_text, write_replay  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", help="recorded run directory with events.jsonl")
    ap.add_argument("--out", required=True)
    ap.add_argument("--json", action="store_true",
                    help="print the full report instead of the text summary")
    args = ap.parse_args()
    payload = replay_run(Path(args.run))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_replay(payload, out / "replay.jsonl")
    (out / "report.json").write_text(
        json.dumps(payload["report"], ensure_ascii=False, indent=2,
                   sort_keys=True) + "\n", encoding="utf-8")
    text = render_text(payload)
    (out / "report.txt").write_text(text + "\n", encoding="utf-8")
    print(json.dumps(payload["report"], ensure_ascii=False, indent=2,
                     sort_keys=True) if args.json else text)
    return 0 if payload["report"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())