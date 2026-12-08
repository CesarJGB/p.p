#!/usr/bin/env python3
"""E00 offline verification (stdlib only, no Android transport).

Checks:
  1. The checked-in V00 run reproduces the acceptance counts.
  2. Two analyses produce the same replay fingerprint.
  3. The checked-in analysis.json (if present) has the same fingerprint.
  4. Missing assets and unknown timestamps are explicit.
  5. Importing/executing the offline path does not load scrcpy, cv2, ONNX
     Runtime or petit.semiauto, and an audit hook rejects socket/subprocess
     activity for the duration of the analysis.

Run with the system Python (no cv2/onnxruntime needed):

    python3 scripts/e00_verify.py
"""
from __future__ import annotations

import ast
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "artifacts" / "fishing" / "live_auto_03"
sys.path.insert(0, str(ROOT / "src"))

BLOCKED_EVENTS = {
    "socket.connect", "socket.bind", "socket.getaddrinfo",
    "subprocess.Popen", "os.system", "os.exec", "os.spawn",
}


def _audit_hook(event: str, args: tuple) -> None:
    if event in BLOCKED_EVENTS:
        raise RuntimeError(f"E00 offline boundary violated: {event}")


def main() -> int:
    from petit import offline
    from petit.offline import analyze_run

    # Install the boundary before the first analysis so every read is covered.
    sys.addaudithook(_audit_hook)

    checks: list[dict] = []

    def check(check_id: str, passed: bool, detail) -> None:
        checks.append({"id": check_id, "pass": bool(passed), "detail": detail})

    # -- 1. acceptance -----------------------------------------------------
    report = analyze_run(RUN)
    acceptance = report["acceptance"]
    for item in acceptance["checks"]:
        check(f"acceptance:{item['id']}", item["pass"], item.get("actual"))

    # -- 2. determinism ----------------------------------------------------
    report_a = analyze_run(RUN)
    report_b = analyze_run(RUN)
    fp_a = report_a["fingerprints"]["replay_fingerprint"]
    fp_b = report_b["fingerprints"]["replay_fingerprint"]
    check("deterministic_replay_fingerprint", fp_a == fp_b, fp_a)
    check("event_timeline_stable",
          report_a["event_replay"]["timeline"] == report_b["event_replay"]["timeline"],
          f"{len(report_a['event_replay']['timeline'])} events")
    check("monotonic_file_order",
          report_a["event_replay"]["file_order_matches_clock"]
          and report_a["event_replay"]["monotonic_non_decreasing"],
          report_a["event_replay"]["clock"])

    # -- 3. no transport / no ML imports ----------------------------------
    forbidden = ["petit.scrcpy", "petit.semiauto", "cv2", "onnxruntime"]
    loaded = [name for name in forbidden if name in sys.modules]
    check("no_scrcpy_cv2_onnx_imported", not loaded, loaded)
    tree = ast.parse(inspect.getsource(offline))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden_modules = {"socket", "subprocess", "scrcpy", "cv2", "onnxruntime",
                         "semiauto"}
    check("offline_module_imports_only_stdlib",
          not (imported & forbidden_modules),
          sorted(imported))

    # -- 4. explicit gaps --------------------------------------------------
    coverage = report["frames"]["coverage"]
    check("untimed_frames_explicit",
          coverage["without_event_log_timestamp"] == 16,
          coverage["untimed_frames"])
    missing_ids = [m["id"] for m in report["manifest"]["assets"]["missing"]]
    check("missing_assets_explicit",
          "model_and_template_versions" in missing_ids
          and "android_motion_event_log" in missing_ids
          and "raw_h264_or_full_frame_stream" in missing_ids,
          missing_ids)
    asset_list = report["manifest"]["assets"]["assets"]
    external_ids = {"fish_det.onnx", "coastal_seg.onnx", "reticle_cls.onnx",
                    "bite_icon.png"}
    external = [a for a in asset_list if a["id"] in external_ids]
    check("external_asset_hashes_recorded",
          len(external) == 4
          and all(a.get("sha256") for a in external)
          and all(a.get("available_in_private_checkout") for a in external)
          and report["manifest"]["assets"].get("inventory_file") is not None,
          {a["id"]: (a.get("sha256") or "")[:16] for a in external})
    check("snapshot_template_recorded",
          any(a["id"] == "reticle_ring.png" and a["in_snapshot"]
              and a.get("sha256") for a in asset_list),
          "config/templates/reticle_ring.png")
    unknown_fields = [u["field"] for u in report["manifest"]["unknowns"]]
    check("unknown_metadata_explicit",
          "pre_bite_frame_capture_times" in unknown_fields
          and "frame_pts_identity" in unknown_fields
          and "android_effective_touch_durations" in unknown_fields,
          unknown_fields)
    check("classification_separates_history",
          report["result"]["primary_historical_label"] == "caught"
          and report["result"]["confirmed_catches"] == 0
          and report["result"]["observed_result"] == "indeterminate",
          {k: report["result"][k] for k in
           ("primary_historical_label", "confirmed_catches", "observed_result")})

    # -- 5. checked-in evidence matches -----------------------------------
    analysis_path = RUN / "analysis.json"
    if analysis_path.is_file():
        try:
            saved = json.loads(analysis_path.read_text(encoding="utf-8"))
            saved_fp = saved.get("fingerprints", {}).get("replay_fingerprint")
            check("checked_in_analysis_fingerprint", saved_fp == fp_a,
                  {"saved": saved_fp, "regenerated": fp_a})
            check("checked_in_analysis_passed",
                  saved.get("acceptance", {}).get("passed") is True,
                  saved.get("acceptance", {}).get("passed"))
        except json.JSONDecodeError as exc:
            check("checked_in_analysis_readable", False, str(exc))
    else:
        check("checked_in_analysis_present", False,
              "run --write-analysis to create artifacts/.../analysis.json")

    passed = all(c["pass"] for c in checks)
    print(json.dumps({
        "schema": "petit.e00.verify.v1",
        "run": str(RUN.relative_to(ROOT)),
        "python": sys.version.split()[0],
        "checks": checks,
        "passed": passed,
    }, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if passed else 1



if __name__ == "__main__":
    raise SystemExit(main())