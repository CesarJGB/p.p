#!/usr/bin/env python3
"""First end-to-end Android fishing prototype (ported from MaaPetit).

Pipeline (each stage maps to a MaaPetit stage, see docs/04-port-maapetit.md):
  1. calibrate     : capture the idle HUD (cast-button icon) for end detection
  2. find fish     : fish_det.onnx  (coastal_ai.FishDetectorAI)
  3. aim + cast    : hold the action button, steer with cast_bobber_* templates
                     (coastal_vision.detect_cast_reticle), release on hit
  4. verify cast   : bobber (red/white float) vs fish screen position
  5. wait bite     : gold-hook template (fishing_vision.detect_bite)
  6. reel          : continuous hold + red-line anti-snap (run_reel_loop)
  7. result        : catch toast / idle HUD back

Safety: hard limits on casts/time, STOP file, aborts on unknown full-screen
states. Every step writes annotated frames to artifacts/runs/<run>/.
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

from petit.scrcpy import ScrcpyClient                      # noqa: E402
from petit.vision import FishDetector, draw_detections      # noqa: E402
from petit.android_vision import (AndroidFishingVision, draw_overlay, px_roi,  # noqa: E402
                                  ACTION_BTN, TOOL_BTN, WATER_ROI)
from petit.fishing import ReelController, RED_HOLD_S, RED_RELEASE_S  # noqa: E402

WATER_EXCLUDE = [(0.80, 0.45, 0.20, 0.50),   # right side tool/action buttons
                 (0.00, 0.00, 1.00, 0.10),   # top bar
                 (0.00, 0.00, 0.30, 0.22)]   # quest panel


class FishingRun:
    def __init__(self, client: ScrcpyClient, outdir: Path, *, dry_run: bool = False) -> None:
        self.client = client
        self.out = outdir
        self.out.mkdir(parents=True, exist_ok=True)
        self.dry = dry_run
        self.vision = AndroidFishingVision(log=self.log)
        self.detector = FishDetector(threads=3)
        self.layout_btn = ACTION_BTN
        self.idle_btn: np.ndarray | None = None
        self.events: list[dict] = []
        self.frame_n = 0

    def log(self, msg: str) -> None:
        print(f"[fish {time.strftime('%H:%M:%S')}] {msg}", flush=True)

    # ---------------------------------------------------------------- utils
    def frame(self) -> np.ndarray:
        f = self.client.frame(max_age_s=3.0)
        if f is None:
            f, _ = self.client.wait_frame(timeout=3.0)
        if f is None:
            raise RuntimeError("no frame from capture")
        return f

    def save(self, img: np.ndarray, name: str) -> None:
        self.frame_n += 1
        cv2.imwrite(str(self.out / f"{self.frame_n:03d}_{name}.jpg"), img,
                    [cv2.IMWRITE_JPEG_QUALITY, 92])

    def btn_px(self, frame: np.ndarray, point=ACTION_BTN) -> tuple[float, float]:
        h, w = frame.shape[:2]
        return point[0] * w, point[1] * h

    def btn_crop(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        cx, cy = ACTION_BTN[0] * w, ACTION_BTN[1] * h
        r = int(0.075 * min(w, h))
        x0, y0 = max(0, int(cx - r)), max(0, int(cy - r))
        return frame[y0:y0 + 2 * r, x0:x0 + 2 * r]

    # ------------------------------------------------------------ fish pick
    def find_fish(self, frame: np.ndarray) -> list:
        dets = self.detector.detect(frame, conf=0.30)
        h, w = frame.shape[:2]
        keep = []
        for d in dets:
            nx, ny = d.cx / w, d.cy / h
            if not (WATER_ROI[0] < nx < WATER_ROI[0] + WATER_ROI[2]):
                continue
            if not (WATER_ROI[1] < ny < WATER_ROI[1] + WATER_ROI[3]):
                continue
            if any(x0 <= nx <= x0 + rw and y0 <= ny <= y0 + rh
                   for x0, y0, rw, rh in WATER_EXCLUDE):
                continue
            if d.w < 14 or d.h < 10:
                continue
            keep.append(d)
        keep.sort(key=lambda d: -d.conf * np.sqrt(d.area))
        return keep

    # -------------------------------------------------------------- reticle
    def find_reticle(self, frame: np.ndarray) -> tuple[float, float, float] | None:
        """cast_bobber_hit/miss templates + ellipse-ring verification (ported)."""
        hp = self._whiteness_highpass(frame)
        best = None
        for name in ("cast_bobber_hit.png", "cast_bobber_miss.png"):
            tpl0 = cv2.imread(str(ROOT / "research/MaaPetit/resource/image/fishing" / name),
                              cv2.IMREAD_GRAYSCALE)
            if tpl0 is None:
                continue
            for s in (0.9, 1.0, 1.15, 1.3, 1.5, 1.7, 1.9, 2.2, 2.5, 2.8):
                h, w = tpl0.shape
                tpl = cv2.resize(tpl0, (max(6, int(w * s)), max(6, int(h * s))),
                                 interpolation=cv2.INTER_CUBIC)
                if tpl.shape[0] >= hp.shape[0] or tpl.shape[1] >= hp.shape[1]:
                    continue
                res = cv2.matchTemplate(hp, tpl, cv2.TM_CCOEFF_NORMED)
                _, mx, _, ml = cv2.minMaxLoc(res)
                if best is None or mx > best[0]:
                    best = (float(mx), float(ml[0] + tpl.shape[1] / 2),
                            float(ml[1] + tpl.shape[0] / 2), s)
        if best is None or best[0] < 0.52:
            return None
        return best[1], best[2], best[0]

    @staticmethod
    def _whiteness_highpass(bgr: np.ndarray) -> np.ndarray:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        V = hsv[:, :, 2].astype(np.float32)
        S = hsv[:, :, 1].astype(np.float32)
        base = np.clip(V - 0.45 * S, 0, 255)
        blur = cv2.GaussianBlur(base, (0, 0), 5.0)
        return np.clip(base - blur + 128, 0, 255).astype(np.uint8)

    # --------------------------------------------------------------- states
    def calibrate_idle(self) -> None:
        frame = self.frame()
        self.idle_btn = self.btn_crop(frame).copy()
        self.save(frame, "calibrate_idle")
        self.log("idle HUD calibrated")

    def is_idle_hud(self, frame: np.ndarray) -> bool:
        if self.idle_btn is None:
            return False
        crop = self.btn_crop(frame)
        if crop.shape != self.idle_btn.shape:
            return False
        a = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
        b = cv2.cvtColor(self.idle_btn, cv2.COLOR_BGR2GRAY).astype(np.float32)
        a -= a.mean(); b -= b.mean()
        denom = (np.linalg.norm(a) * np.linalg.norm(b)) or 1.0
        return float((a * b).sum() / denom) > 0.90

    # ------------------------------------------------------------ cast flow
    def cast_with_drag(self, drag: tuple[float, float]) -> dict:
        """Hold the action button, drag by `drag`, release -> cast.

        Mirrors MaaPetit's hold-and-steer cast: the button becomes a stick while
        held; the released drag vector displaces the landing marker.
        """
        frame = self.frame()
        bx, by = self.btn_px(frame, ACTION_BTN)
        dx, dy = drag
        self.client.hold_start(bx, by)
        time.sleep(0.30)
        steps = max(4, int(np.hypot(dx, dy) / 40))
        for i in range(1, steps + 1):
            self.client.hold_move(bx + dx * i / steps, by + dy * i / steps)
            time.sleep(0.035)
        time.sleep(0.10)
        self.save(draw_overlay(self.frame(), text=f"cast drag=({dx:.0f},{dy:.0f})"), "before_release")
        self.client.hold_end(bx + dx, by + dy)
        return {"drag": [round(dx), round(dy)]}

    def retract(self) -> None:
        """One short press cancels/retracts the line (MaaPetit retract_cast_and_wait)."""
        frame = self.frame()
        bx, by = self.btn_px(frame, ACTION_BTN)
        self.client.tap(bx, by, hold_s=0.08)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if self.is_idle_hud(self.frame()):
                break
            time.sleep(0.15)
        time.sleep(0.35)

    def bobber_near_fish(self, frame: np.ndarray, *, max_dist: float = 80.0
                         ) -> tuple[tuple | None, object | None, float]:
        bob = self.vision.detect_bobber(frame)
        if bob is None:
            return None, None, 1e9
        fish = self.find_fish(frame)
        if not fish:
            return bob, None, 1e9
        nearest = min(fish, key=lambda d: np.hypot(d.cx - bob[0], d.cy - bob[1]))
        dist = float(np.hypot(nearest.cx - bob[0], nearest.cy - bob[1]))
        return bob, nearest, dist

    def wait_bite(self, bobber_xy, timeout_s: float = 20.0) -> tuple[object | None, np.ndarray]:
        t0 = time.time()
        best = 0.0
        frame = self.frame()
        while time.time() - t0 < timeout_s:
            frame = self.frame()
            hit = self.vision.detect_bite(frame, exclude_bobber=bobber_xy)
            if hit is not None:
                self.log(f"BITE detected cc={hit.cc:.2f} sq={hit.sq:.2f} at "
                         f"({hit.cx},{hit.cy}) after {time.time()-t0:.1f}s")
                self.save(draw_overlay(frame, bite=hit, text=f"BITE {hit.cc:.2f}"), "bite")
                return hit, frame
            if int(time.time() - t0) % 4 == 0:
                best = max(best, 0.0)
            time.sleep(0.05)
        self.save(draw_overlay(frame, text="bite timeout"), "bite_timeout")
        self.log(f"no bite within {timeout_s}s")
        return None, frame

    def reel(self, timeout_s: float = 18.0) -> dict:
        ctrl = ReelController(
            self.client, layout=self._layout(),
            red_detector=lambda f: self.vision.detect_red_line(f),
            idle_detector=self.is_idle_hud,
            stop_check=lambda: (ROOT / "artifacts" / "STOP").exists(),
            log=self.log,
        )
        t0 = time.time()
        res = ctrl.run(timeout_s=timeout_s, red_hold_s=RED_HOLD_S,
                       red_release_s=RED_RELEASE_S)
        frame = self.frame()
        toast = self.vision.score_catch_toast(frame)
        self.save(draw_overlay(frame, text=f"reel {res.outcome} red={res.red_events}"),
                  "reel_result")
        self.log(f"reel outcome={res.outcome} red_events={res.red_events} "
                 f"frames={res.frames} elapsed={time.time()-t0:.1f}s toast={toast:.0f}")
        return {"outcome": res.outcome, "red_events": res.red_events,
                "toast": toast, "elapsed": round(time.time() - t0, 1)}

    def _layout(self):
        from petit.fishing import Layout
        return Layout(action_btn=ACTION_BTN, tool_btn=TOOL_BTN)

    # ------------------------------------------------------------------ run
    def run(self, *, max_casts: int = 4) -> dict:
        self.calibrate_idle()
        results: list[dict] = []
        drag = (0.0, 0.0)
        for cast_i in range(1, max_casts + 1):
            if (ROOT / "artifacts" / "STOP").exists():
                self.log("STOP file -> abort")
                break
            frame = self.frame()
            fish = self.find_fish(frame)
            self.save(draw_detections(frame, fish), f"detect_{cast_i}")
            self.log(f"cast {cast_i}: {len(fish)} fish, drag={drag}")
            if not fish:
                self.log("no fish visible -> stop")
                break
            entry = {"cast": cast_i, "drag": [round(drag[0]), round(drag[1])],
                     "fish": [[int(d.cx), int(d.cy), round(d.conf, 2)] for d in fish[:4]]}
            self.cast_with_drag(drag)
            time.sleep(0.9)
            frame = self.frame()
            bob, target, dist = self.bobber_near_fish(frame)
            self.save(draw_overlay(frame, bobber=bob,
                                   text=f"bobber-fish {dist:.0f}px"), f"verify_{cast_i}")
            entry.update({"bobber": None if bob is None else [round(bob[0]), round(bob[1])],
                          "target": None if target is None else [int(target.cx), int(target.cy)],
                          "dist": None if dist > 1e8 else round(dist, 1)})
            self.log(f"  bobber={entry['bobber']} target={entry['target']} dist={entry['dist']}")
            if bob is None:
                entry["error"] = "no_bobber"
                results.append(entry)
                self.retract()
                continue
            if dist > 80.0:
                # fixed-point correction: assume the drag displaces the marker 1:1
                if target is not None:
                    drag = (drag[0] + (target.cx - bob[0]), drag[1] + (target.cy - bob[1]))
                self.log(f"  far -> retract and recast with drag={tuple(round(v) for v in drag)}")
                results.append(entry)
                self.retract()
                continue
            hit, frame = self.wait_bite(bob, timeout_s=22)
            entry["bite"] = None if hit is None else {"cc": round(hit.cc, 3),
                                                      "at": [hit.cx, hit.cy]}
            if hit is None:
                results.append(entry)
                self.retract()
                continue
            entry["reel"] = self.reel(timeout_s=20)
            results.append(entry)
            if entry["reel"]["outcome"] in ("caught", "new_catch"):
                break
            self.retract()
        (self.out / "run.json").write_text(json.dumps(results, indent=2))
        return {"results": results}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-casts", type=int, default=3)
    ap.add_argument("--out", default=None)
    ap.add_argument("--stdin-flag", action="store_true", default=True)
    args = ap.parse_args()
    run_dir = Path(args.out or f"{ROOT}/artifacts/runs/run_{time.strftime('%Y%m%d_%H%M%S')}")
    client = ScrcpyClient(max_size=1024, max_fps=12, bitrate=900_000).start()
    try:
        run = FishingRun(client, run_dir)
        summary = run.run(max_casts=args.max_casts)
        print(json.dumps(summary, indent=1)[:2000])
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())