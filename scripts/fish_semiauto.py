#!/usr/bin/env python3
"""Semi-automatic fishing on the Android tablet (P01).

The player casts manually; this tool waits for the cast, detects the golden
hook bite, reels with red-line anti-snap, reports the result and returns to a
safe idle state.  It does not patrol, aim, eat or manage inventory (P02+).

Examples
--------
    # normal use: cast manually on the tablet after the READY banner
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --mode manual

    # keep waiting for another manual cast after each attempt
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --mode manual --loop

    # self-test without a human: the tool casts straight ahead
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --mode auto --max-attempts 2

    # analyse a recorded run afterwards
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --analyze artifacts/fishing/<run>

Safety: create artifacts/STOP (or press Ctrl-C) to stop; the touch is always
released.  A run directory with events.jsonl, summary.json and event frames is
written under artifacts/fishing/.
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.scrcpy import ScrcpyClient                      # noqa: E402
from petit.semiauto import (DEFAULT_RUNS, DEFAULT_STOP, SemiAutoFisher,  # noqa: E402
                            summarize_run)


def _print_summary(summary: dict) -> None:
    totals = summary.get("totals", {})
    lat = summary.get("latency", {})
    print("\n================ RESUMEN ================")
    print(f"modo            : {summary.get('mode')}")
    print(f"captura         : {summary.get('capture')}")
    print(f"intentos        : {totals.get('attempts', 0)}")
    print(f"lanzamientos    : {totals.get('casts', 0)}")
    print(f"picaduras       : {totals.get('bites', 0)}")
    print(f"capturas        : {totals.get('catches', 0)}")
    print(f"regresos a idle : {totals.get('idle_returns', 0)}")
    print(f"eventos táctiles: {summary.get('touch_events', 0)}")
    print(f"fotogramas      : {summary.get('frames_saved', 0)} guardados")
    if lat:
        print(f"intervalo frames: p50={lat.get('gap_ms_p50')} ms  "
              f"p90={lat.get('gap_ms_p90')} ms  max={lat.get('gap_ms_max')} ms")
        print(f"edad rel. frame : p50={lat.get('age_above_best_ms_p50')} ms  "
              f"p90={lat.get('age_above_best_ms_p90')} ms")
    for a in summary.get("attempts", []):
        print(f"  intento {a.get('n')}: {a.get('result')} "
              f"{a.get('outcome', {})}")
    print("=========================================\n")


def _run(args: argparse.Namespace) -> int:
    if DEFAULT_STOP.exists():
        print(f"ERROR: existe {DEFAULT_STOP}. Bórralo para arrancar "
              f"(rm {DEFAULT_STOP}) o usa --stop-file.")
        return 4

    run_dir = Path(args.out) if args.out else (
        DEFAULT_RUNS / f"run_{time.strftime('%Y%m%d_%H%M%S')}")
    print(f"[semiauto] abriendo captura scrcpy ({args.size}px, {args.max_fps} fps, "
          f"{args.bitrate} bps)…")
    client = ScrcpyClient(serial=args.serial, max_size=args.size,
                          max_fps=args.max_fps, bitrate=args.bitrate).start()
    print(f"[semiauto] captura lista: {client.info}")
    print(f"[semiauto] grabación: {run_dir}")
    session = SemiAutoFisher(
        client, run_dir=run_dir, mode=args.mode, stop_file=Path(args.stop_file),
        cast_hold_s=args.cast_hold, bite_timeout_s=args.bite_timeout,
        reel_timeout_s=args.reel_timeout, record_frames=not args.no_record,
    )

    def _sigint(_signo, _frame):
        print("\n[semiauto] Ctrl-C: parando y soltando el toque…")
        session.request_stop()

    old = signal.signal(signal.SIGINT, _sigint)
    try:
        summary = session.run(max_attempts=args.max_attempts,
                              once=not args.loop)
    finally:
        signal.signal(signal.SIGINT, old)
        client.close()
    _print_summary(summary)
    ok = summary.get("totals", {}).get("catches", 0) > 0
    return 0 if ok else 3


def _analyze(path: str) -> int:
    info = summarize_run(Path(path))
    print(json.dumps(info, ensure_ascii=False, indent=2)[:12000])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=("manual", "auto"), default="manual",
                    help="manual: espera tu lanzamiento; auto: lanza recto (pruebas)")
    ap.add_argument("--max-attempts", type=int, default=1)
    ap.add_argument("--loop", action="store_true",
                    help="seguir armado tras cada intento (modo manual)")
    ap.add_argument("--cast-hold", type=float, default=0.45,
                    help="hold del botón en modo auto (s)")
    ap.add_argument("--bite-timeout", type=float, default=30.0)
    ap.add_argument("--reel-timeout", type=float, default=45.0)
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-record", action="store_true",
                    help="no guardar fotogramas (sí JSONL y summary)")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--max-fps", type=int, default=12)
    ap.add_argument("--bitrate", type=int, default=900_000)
    ap.add_argument("--stop-file", default=str(DEFAULT_STOP))
    ap.add_argument("--analyze", default=None,
                    help="analiza un run ya grabado y sale")
    args = ap.parse_args()

    if args.analyze:
        return _analyze(args.analyze)
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("\n[semiauto] interrumpido.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())