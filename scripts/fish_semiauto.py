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

    # analyse a recorded run afterwards (offline: no ADB, scrcpy or ONNX)
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --analyze artifacts/fishing/<run>

    # machine check of the V00 acceptance criteria
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --analyze artifacts/fishing/live_auto_03 --check

    # regenerate the checked-in evidence
    PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py \\
        --analyze artifacts/fishing/live_auto_03 \\
        --write-manifest --write-analysis --write-replay

Safety: create artifacts/STOP (or press Ctrl-C) to stop; the touch is always
released.  A run directory with events.jsonl, summary.json and event frames is
written under artifacts/fishing/.

`--analyze` imports only :mod:`petit.offline` (stdlib).  The live imports of
scrcpy/semiauto happen inside ``_run`` so an offline analysis cannot initialise
an Android transport.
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
    print(f"fotogramas      : {summary.get('frames_saved', 0)} guardados "
          f"({summary.get('frames_queued', 0)} encolados)")
    diag = summary.get("diagnostics") or {}
    if diag:
        state = "completo" if summary.get("diagnostic_complete") else "INCOMPLETO"
        print(f"diagnóstico     : {state} "
              f"(cola img pico={diag.get('image_queue', {}).get('peak_items')}, "
              f"descartes={diag.get('image_queue', {}).get('dropped', 0)}, "
              f"errores E/S={diag.get('io_errors', 0)})")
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
    # Live imports are intentionally local: --analyze must never reach them.
    from petit.actuator import (BackendId, GeometryRef, LocalAndroidActuator,
                                ScrcpyActuator)
    from petit.recovery import RecoveryConfig
    from petit.semiauto import DEFAULT_RUNS, DEFAULT_STOP, SemiAutoFisher
    from petit.scrcpy import ScrcpyClient

    stop_file = Path(args.stop_file) if args.stop_file else DEFAULT_STOP
    if stop_file.exists():
        print(f"ERROR: existe {stop_file}. Bórralo para arrancar "
              f"(rm {stop_file}) o usa --stop-file.")
        return 4

    run_dir = Path(args.out) if args.out else (
        DEFAULT_RUNS / f"run_{time.strftime('%Y%m%d_%H%M%S')}")
    print(f"[semiauto] abriendo captura scrcpy ({args.size}px, {args.max_fps} fps, "
          f"{args.bitrate} bps)…")
    client = ScrcpyClient(serial=args.serial, max_size=args.size,
                          max_fps=args.max_fps, bitrate=args.bitrate).start()
    print(f"[semiauto] captura lista: {client.info}")
    print(f"[semiauto] grabación: {run_dir}")
    geom = client.grabber.geometry
    geometry = GeometryRef(width=geom.width, height=geom.height,
                           geometry_id=geom.geometry_id,
                           session_id=client.session_id)
    if args.actuator == "local":
        actuator = LocalAndroidActuator(
            args.serial, jar=args.actuator_jar, max_pulse_ms=1500,
            ack_timeout_s=1.0)
        actuator.update_geometry(geometry)
        actuator.open()
        print(f"[semiauto] actuador B local: pid={actuator.health().get('pid')} "
              f"geometría={geom.width}x{geom.height}")
    else:
        actuator = ScrcpyActuator(client, max_pulse_ms=1500)
        actuator.update_geometry(geometry)
        actuator.open()
        print("[semiauto] actuador A scrcpy remoto (sin garantía de liberación "
              "si se pierde el enlace)")
    recovery_config = (RecoveryConfig.lab_neutral()
                       if args.recovery_profile == "lab" else None)
    session = SemiAutoFisher(
        client, run_dir=run_dir, mode=args.mode, stop_file=stop_file,
        cast_hold_s=args.cast_hold, bite_timeout_s=args.bite_timeout,
        reel_timeout_s=args.reel_timeout, record_frames=not args.no_record,
        actuator=actuator, recovery_config=recovery_config,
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


def _analyze(args: argparse.Namespace) -> int:
    """Offline E00 analysis.  No transport, no models, no tablet."""
    from petit.offline import analyze_run, render_text, write_replay_jsonl

    run_dir = Path(args.analyze)
    report = analyze_run(run_dir,
                         include_local_assets=(args.assets == "local"))
    if args.write_manifest:
        path = run_dir / "manifest.json"
        path.write_text(json.dumps(report["manifest"], ensure_ascii=False,
                                   indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
        print(f"[e00] manifiesto: {path}", file=sys.stderr)
    if args.write_analysis:
        path = run_dir / "analysis.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                   sort_keys=True) + "\n", encoding="utf-8")
        print(f"[e00] análisis:   {path}", file=sys.stderr)
    if args.write_replay:
        path = run_dir / "replay.jsonl"
        write_replay_jsonl(report, path)
        print(f"[e00] replay:     {path}", file=sys.stderr)
    if args.check:
        print(json.dumps(report["acceptance"], ensure_ascii=False, indent=2,
                         sort_keys=True))
        return 0 if report["acceptance"]["passed"] else 1
    if args.format == "text":
        print(render_text(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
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
                    help="sin imágenes: cero copia/overlay/JPEG/escritura "
                         "(sí JSONL de eventos y summary)")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--max-fps", type=int, default=12)
    ap.add_argument("--bitrate", type=int, default=900_000)
    ap.add_argument("--stop-file", default=None,
                    help="fichero de parada (por defecto artifacts/STOP)")
    ap.add_argument("--actuator", choices=("scrcpy", "local"), default="local",
                    help="backend B local (seleccionado por V03) o A scrcpy remoto "
                         "(solo diagnóstico supervisado)")
    ap.add_argument("--actuator-jar", default="artifacts/e04/build/e04touch.jar",
                    help="jar del helper local E04Touch (backend B)")
    ap.add_argument("--recovery-profile", choices=("compat", "lab"),
                    default="compat",
                    help="compat: envolvente histórica provisional; lab: pulsos "
                         "cortos del receptor neutro")
    ap.add_argument("--analyze", default=None,
                    help="analiza un run ya grabado y sale (offline)")
    ap.add_argument("--check", action="store_true",
                    help="con --analyze: comprueba los criterios V00/E00")
    ap.add_argument("--format", choices=("json", "text"), default="json",
                    help="formato de salida de --analyze")
    ap.add_argument("--write-manifest", action="store_true",
                    help="con --analyze: escribe <run>/manifest.json")
    ap.add_argument("--write-analysis", action="store_true",
                    help="con --analyze: escribe <run>/analysis.json")
    ap.add_argument("--write-replay", action="store_true",
                    help="con --analyze: escribe <run>/replay.jsonl")
    ap.add_argument("--assets", choices=("local", "snapshot"), default="local",
                    help="con --analyze: sondear activos locales o asumir el snapshot")
    args = ap.parse_args()

    if args.analyze:
        return _analyze(args)
    offline_flags = (args.check or args.write_manifest or args.write_analysis
                     or args.write_replay or args.assets != "local")
    if offline_flags:
        print("ERROR: --check/--write-* /--assets requieren --analyze.",
              file=sys.stderr)
        return 2
    try:
        return _run(args)
    except KeyboardInterrupt:
        print("\n[semiauto] interrumpido.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())