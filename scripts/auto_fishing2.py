#!/usr/bin/env python3
"""Fish aiming by camera rotation + cast + reel (Android).

Why rotate instead of dragging the marker: measured on the real tablet, the
cast marker's horizontal displacement saturates (~0.2 px per finger px), while
a camera drag moves the whole scene ~1:1. So we bring the fish to the marker's
resting spot (measured at ~0.50W, 0.57H) and then cast straight ahead.

Stages mirror MaaPetit's spot fishing loop; see docs/04-port-maapetit.md.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from petit.scrcpy import ScrcpyClient                       # noqa: E402
from petit.android_vision import draw_overlay, ACTION_BTN  # noqa: E402
from auto_fishing import FishingRun                         # noqa: E402

SWEET = (0.50, 0.57)      # marker resting spot (fraction of frame)
CAM_ANCHOR = (0.62, 0.42)  # safe camera-drag origin (no UI buttons)


class CameraAimRun(FishingRun):
    def camera_drag(self, dx: float, dy: float = 0.0) -> None:
        f = self.frame()
        h, w = f.shape[:2]
        x0, y0 = CAM_ANCHOR[0] * w, CAM_ANCHOR[1] * h
        self.client.swipe(x0, y0, x0 + dx, y0 + dy, duration_s=0.30, steps=10)
        time.sleep(0.35)

    def aim_by_camera(self, *, max_steps: int = 8, tol: float = 0.055) -> dict:
        """Rotate the view until the best fish sits near the marker resting spot."""
        info = {"steps": []}
        f = self.frame()
        h, w = f.shape[:2]
        sx, sy = SWEET[0] * w, SWEET[1] * h
        gain = None          # scene px per finger px (measured on the fly)
        for step in range(max_steps):
            f = self.frame()
            fish = self.find_fish(f)
            if not fish:
                info["error"] = "no_fish"
                return info
            # prefer the fish closest to the sweet spot
            tgt = min(fish, key=lambda d: np.hypot(d.cx - sx, d.cy - sy))
            err = tgt.cx - sx
            info["steps"].append({"fish": [int(tgt.cx), int(tgt.cy)],
                                  "err": round(float(err), 1),
                                  "conf": round(tgt.conf, 2)})
            self.log(f"aim step {step}: fish=({tgt.cx:.0f},{tgt.cy:.0f}) err={err:+.0f}px "
                     f"conf={tgt.conf:.2f}")
            if abs(err) < tol * w:
                info["aligned"] = True
                self.save(draw_overlay(f, text=f"aligned err={err:.0f}"),
                          "aim_aligned")
                return info
            # proportional step, bounded; sign learned on the first move
            step_px = float(np.clip(err * (1.0 if gain is None else 1.0 / max(gain, 0.2)),
                                    -220, 220))
            if gain is None:
                step_px = 90.0 if err > 0 else -90.0
            before = tgt.cx
            self.camera_drag(step_px, 0.0)
            f2 = self.frame()
            fish2 = self.find_fish(f2)
            if fish2:
                t2 = min(fish2, key=lambda d: np.hypot(d.cx - sx, d.cy - sy))
                moved = t2.cx - before
                if abs(step_px) > 20:
                    g = moved / step_px
                    gain = g if gain is None else 0.5 * gain + 0.5 * g
                    info["gain"] = round(float(gain), 3)
                    self.log(f"  camera gain={gain:+.2f} (moved {moved:+.0f} for {step_px:+.0f})")
            self.save(draw_overlay(f2 if fish2 else f, text=f"cam step {step}"),
                      f"cam_{step}")
        info["error"] = "not_aligned"
        return info

    def run_camera(self, *, max_attempts: int = 4) -> dict:
        self.calibrate_idle()
        out: list[dict] = []
        for attempt in range(1, max_attempts + 1):
            if (ROOT / "artifacts" / "STOP").exists():
                self.log("STOP file -> abort")
                break
            aim = self.aim_by_camera()
            entry = {"attempt": attempt, "aim": aim}
            self.log(f"attempt {attempt}: aim={aim.get('aligned', aim.get('error'))}")
            if not aim.get("aligned"):
                if aim.get("error") == "no_fish":
                    break
                out.append(entry)
                continue
            # cast straight ahead
            f = self.frame()
            h, w = f.shape[:2]
            bx, by = ACTION_BTN[0] * w, ACTION_BTN[1] * h
            self.client.hold_start(bx, by)
            time.sleep(0.42)
            self.save(draw_overlay(self.frame(), text="cast release"), "cast_release")
            self.client.hold_end(bx, by)
            time.sleep(1.0)
            f = self.frame()
            bob, target, dist = self.bobber_near_fish(f)
            entry.update({"bobber": None if bob is None else [round(bob[0]), round(bob[1])],
                          "target": None if target is None else [int(target.cx), int(target.cy)],
                          "dist": None if dist > 1e8 else round(dist, 1)})
            self.save(draw_overlay(f, bobber=bob, text=f"dist {dist:.0f}"), f"verify_{attempt}")
            self.log(f"  bobber={entry['bobber']} dist={entry['dist']}")
            if bob is None:
                out.append(entry)
                continue
            if dist > 85:
                self.log("  not close enough -> retract")
                self.retract()
                out.append(entry)
                continue
            hit, f = self.wait_bite(bob, timeout_s=22)
            entry["bite"] = None if hit is None else {"cc": round(hit.cc, 3),
                                                      "at": [hit.cx, hit.cy]}
            if hit is None:
                self.retract()
                out.append(entry)
                continue
            entry["reel"] = self.reel(timeout_s=20)
            out.append(entry)
            # E04: the recovery policy is not executable from this aiming
            # prototype.  Stop after the bite and leave a clean line.
            if entry["reel"]["outcome"] in ("caught", "new_catch",
                                            "recovery_disabled_e04"):
                self.retract()
                break
            self.retract()
        (self.out / "run.json").write_text(json.dumps(out, indent=2))
        return {"results": out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-attempts", type=int, default=4)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    run_dir = Path(args.out or f"{ROOT}/artifacts/runs/cam_{time.strftime('%Y%m%d_%H%M%S')}")
    client = ScrcpyClient(max_size=1024, max_fps=12, bitrate=900_000).start()
    try:
        run = CameraAimRun(client, run_dir)
        summary = run.run_camera(max_attempts=args.max_attempts)
        print(json.dumps(summary, indent=1)[:1500])
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())