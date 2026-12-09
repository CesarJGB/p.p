#!/usr/bin/env python3
"""P11 offline replay: detections, identities, trajectories and selection.

Runs the canonical ``petit.perception`` pipeline over existing visual evidence.
It never opens ADB, scrcpy or the tablet.  Timestamps come from:

* ``--run``: the ``mono`` field of the recorded ``events.jsonl`` (irregular,
  real capture times);
* ``--frames``: file modification times by default, or an explicit uniform
  interval for sensitivity analysis (documented as a nominal cadence, not a
  PTS).

The replay writes a compact per-frame trace, a summary, a Markdown report,
annotated/masked frames and a detection cache.  Accuracy/recall are **not**
computed: there are no suitable ground-truth annotations for these frames.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import resource
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.android_vision import AndroidFishingVision  # noqa: E402
from petit.perception import (DetectionConfig, DetectionContext,  # noqa: E402
                              FishPerception, FrameIdentity, Occluder,
                              OnnxFishDetector, PerceptionConfig,
                              CachedDetections)

DEFAULT_MODEL = ROOT / "research/MaaPetit/resource/model/fish/fish_det.onnx"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
UID_MASK = (0.86, 0.93)   # x, y origin of the bottom-right UID patch


@dataclass(frozen=True)
class FrameItem:
    index: int
    path: Path
    label: str
    decode_mono: float
    synthetic: str = ""
    time_source: str = "mtime"


def _numeric_key(path: Path) -> tuple[int, str]:
    match = re.search(r"(\d+)", path.stem)
    return (int(match.group(1)) if match else 10**9, path.name)


def _relative_times(paths: list[Path], mode: str,
                    interval_ms: float) -> list[float]:
    if mode == "uniform":
        dt = max(0.001, interval_ms / 1000.0)
        return [1000.0 + i * dt for i in range(len(paths))]
    # File mtimes are observed write times, not video PTS.  They are the only
    # per-frame timing available for the old burst directories.
    raw = [p.stat().st_mtime for p in paths]
    base = min(raw)
    times: list[float] = []
    last = -1.0
    for value in raw:
        t = 1000.0 + max(0.0, value - base)
        if t <= last:
            t = last + 0.001
        times.append(t)
        last = t
    return times


def load_frames_dir(path: Path, *, mode: str, interval_ms: float,
                    stride: int = 1, limit: int | None = None
                    ) -> list[FrameItem]:
    paths = [p for p in sorted(path.iterdir(), key=_numeric_key)
             if p.suffix.lower() in IMAGE_SUFFIXES]
    paths = paths[::max(1, stride)]
    if limit:
        paths = paths[:limit]
    times = _relative_times(paths, mode, interval_ms)
    return [FrameItem(i, p, p.stem, times[i],
                      time_source=("uniform" if mode == "uniform" else "mtime"))
            for i, p in enumerate(paths)]


def load_run(path: Path, *, stride: int = 1, limit: int | None = None
             ) -> list[FrameItem]:
    events = path / "events.jsonl"
    if not events.exists():
        return load_frames_dir(path / "frames", mode="mtime",
                               interval_ms=125.0, stride=stride, limit=limit)
    # The recorder saves some frames (the pre-bite burst) without a matching
    # event.  Replay every image in the frames directory, using event mono
    # where available and interpolating the gaps by filename order.  This is
    # explicitly a replay clock, not a substitute for the original PTS.
    event_time: dict[str, float] = {}
    base: float | None = None
    with events.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            data = rec.get("data") or {}
            rel = rec.get("frame") or data.get("path") or data.get("frame")
            if not isinstance(rel, str):
                continue
            mono = rec.get("mono")
            if base is None and isinstance(mono, (int, float)):
                base = float(mono)
            if isinstance(mono, (int, float)):
                event_time[rel] = float(mono)
            elif isinstance(rec.get("t"), (int, float)):
                event_time.setdefault(rel, float(rec["t"]))
    paths = [p for p in sorted((path / "frames").iterdir(), key=_numeric_key)
             if p.suffix.lower() in IMAGE_SUFFIXES]
    if not paths:
        return []
    base = base if base is not None else 1000.0
    known: dict[int, float] = {}
    for i, p in enumerate(paths):
        rel = str(p.relative_to(path))
        if rel in event_time:
            known[i] = event_time[rel]
        elif p.name in event_time:
            known[i] = event_time[p.name]
    if not known:
        known = {0: base}
    times: list[float] = []
    for i in range(len(paths)):
        if i in known:
            times.append(known[i])
            continue
        before = max((k for k in known if k < i), default=None)
        after = min((k for k in known if k > i), default=None)
        if before is not None and after is not None:
            frac = (i - before) / max(1, after - before)
            times.append(known[before] + frac * (known[after] - known[before]))
        elif before is not None:
            times.append(known[before] + (i - before) * 0.125)
        else:
            times.append(known[after] - (after - i) * 0.125)
    items = [
        FrameItem(i, p, p.stem, times[i],
                  time_source=("event_mono"
                               if i in known else "interpolated"))
        for i, p in enumerate(paths)
    ]
    items = items[::max(1, stride)]
    if limit:
        items = items[:limit]
    return items


def mask_uid(img: np.ndarray) -> np.ndarray:
    out = img.copy()
    h, w = out.shape[:2]
    x0, y0 = int(UID_MASK[0] * w), int(UID_MASK[1] * h)
    cv2.rectangle(out, (x0, y0), (w - 1, h - 1), (0, 0, 0), -1)
    return out


def _pct(values: Iterable[float], q: float) -> float | None:
    data = sorted(float(v) for v in values)
    if not data:
        return None
    idx = min(len(data) - 1, max(0, int(round((len(data) - 1) * q))))
    return data[idx]


def _timing_stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "p50": round(statistics.median(values), 3),
        "p95": round(_pct(values, 0.95) or 0.0, 3),
        "max": round(max(values), 3),
        "mean": round(sum(values) / len(values), 3),
    }


def _draw_result(img: np.ndarray, result, *, show_rejected: bool = True
                 ) -> np.ndarray:
    out = mask_uid(img)
    h, w = out.shape[:2]
    if show_rejected:
        for det in result.batch.rejected:
            x1, y1, x2, y2 = det.bbox_norm
            p1 = (int(x1 * w), int(y1 * h))
            p2 = (int(x2 * w), int(y2 * h))
            cv2.rectangle(out, p1, p2, (60, 60, 220), 1)
            cv2.putText(out, f"rej:{det.rejection_reason}", (p1[0], max(10, p1[1] - 3)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.32, (60, 60, 220), 1,
                        cv2.LINE_AA)
    for det in result.batch.detections:
        x1, y1, x2, y2 = det.bbox_norm
        colour = (80, 230, 255) if det.fish_class.value == "gold_fish" else (0, 230, 0)
        cv2.rectangle(out, (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h)),
                      colour, 2)
        cv2.putText(out, f"{det.fish_class.value} {det.confidence:.2f}",
                    (int(x1 * w), max(12, int(y1 * h) - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, colour, 1, cv2.LINE_AA)
    for track in result.tracks:
        cx, cy = track.center_norm
        px, py = int(cx * w), int(cy * h)
        cv2.circle(out, (px, py), 4, (255, 160, 0), -1)
        cv2.putText(out, f"{track.track_id} {track.state.value} q={track.quality:.2f}",
                    (px + 6, py - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.38,
                    (255, 160, 0), 1, cv2.LINE_AA)
        if track.state.value in ("lost", "tentative"):
            px2 = int(track.predicted_center_norm[0] * w)
            py2 = int(track.predicted_center_norm[1] * h)
            cv2.circle(out, (px2, py2), 5, (255, 120, 0), 1)
    if result.target is not None:
        t = result.target
        cx, cy = t.position_norm
        px, py = int(cx * w), int(cy * h)
        cv2.drawMarker(out, (px, py), (255, 0, 255), cv2.MARKER_CROSS, 22, 2)
        cv2.putText(out, f"TARGET {t.target_id} {t.status.value}",
                    (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.60,
                    (255, 0, 255), 2, cv2.LINE_AA)
    status = result.frame_status.value
    cv2.putText(out, f"frame {result.frame.frame_id} [{status}] sel={result.selection_status.value}",
                (10, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                (255, 255, 255), 1, cv2.LINE_AA)
    return out


def _contact_sheet(images: list[Path], out_path: Path,
                   *, cols: int = 4) -> None:
    if not images:
        return
    loaded = [cv2.imread(str(p)) for p in images]
    loaded = [im for im in loaded if im is not None]
    if not loaded:
        return
    thumb_w = 400
    thumbs = []
    for img in loaded:
        h, w = img.shape[:2]
        thumb_h = max(1, int(round(h * thumb_w / w)))
        thumbs.append(cv2.resize(img, (thumb_w, thumb_h)))
    rows = int(math.ceil(len(thumbs) / cols))
    cell_h = max(t.shape[0] for t in thumbs)
    sheet = np.full((rows * cell_h, cols * thumb_w, 3), 20, np.uint8)
    for i, thumb in enumerate(thumbs):
        r, c = divmod(i, cols)
        sheet[r * cell_h:r * cell_h + thumb.shape[0],
              c * thumb_w:c * thumb_w + thumb.shape[1]] = thumb
    cv2.imwrite(str(out_path), sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])


def _compact(result, now: float) -> dict:
    target = result.target
    return {
        "frame_id": result.frame.frame_id,
        "status": result.frame_status.value,
        "age_ms": round(result.frame.age_s(now) * 1000.0, 3),
        "timings_ms": {k: round(v, 3) for k, v in result.timings_ms.items()},
        "detections": [
            {"id": d.detection_id, "bbox": [round(v, 5) for v in d.bbox_norm],
             "center": [round(v, 5) for v in d.center_norm],
             "conf": round(d.confidence, 4), "class": d.fish_class.value,
             "valid": d.valid, "reason": d.rejection_reason}
            for d in list(result.batch.detections) + list(result.batch.rejected)
        ],
        "tracks": [
            {"id": t.track_id, "state": t.state.value,
             "center": [round(v, 5) for v in t.center_norm],
             "predicted": [round(v, 5) for v in t.predicted_center_norm],
             "velocity": [round(v, 5) for v in t.velocity_norm_s],
             "conf": round(t.confidence, 4), "quality": round(t.quality, 4),
             "uncertainty": round(t.position_uncertainty_norm, 5),
             "hits": t.hits, "misses": t.misses,
             "age_s": round(t.observation_age_s, 4),
             "reacquired": t.reacquired}
            for t in result.tracks
        ],
        "target": None if target is None else {
            "id": target.target_id, "status": target.status.value,
            "reason": target.reason, "class": target.fish_class.value,
            "position": [round(v, 5) for v in target.position_norm],
            "predicted": [round(v, 5) for v in target.prediction.center_norm],
            "uncertainty": round(target.uncertainty_norm, 5),
            "confidence": round(target.confidence, 4),
            "observation_age_s": round(target.observation_age_s, 4),
            "track_state": target.track_state.value,
        },
        "selection": {"status": result.selection_status.value,
                      "reason": result.selection_reason,
                      "abstain": result.abstain_reason},
        "candidates": [{"id": c.track.track_id, "score": round(c.score, 4),
                        "eligible": c.eligible,
                        "reason": c.ineligible_reason}
                       for c in result.candidates[:4]],
        "counts": {"raw": result.diagnostics.get("raw_detections", 0),
                   "valid": len(result.batch.detections),
                   "rejected": len(result.batch.rejected)},
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--run", type=Path, help="recorded run with events.jsonl")
    src.add_argument("--frames", type=Path, help="directory of existing frames")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    ap.add_argument("--detections", type=Path,
                    help="cached detections JSON (no model needed)")
    ap.add_argument("--timestamps", choices=("mtime", "uniform"),
                    default="mtime")
    ap.add_argument("--interval-ms", type=float, default=125.0)
    ap.add_argument("--stride", type=int, default=1)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--latency-ms", type=float, default=0.0,
                    help="simulated consumer latency added to frame age")
    ap.add_argument("--duplicate-every", type=int, default=0,
                    help="inject a duplicate of every Nth frame (semantic test)")
    ap.add_argument("--fish-conf", type=float, default=0.28)
    ap.add_argument("--gold-conf", type=float, default=0.35)
    ap.add_argument("--no-exclusions", action="store_true")
    ap.add_argument("--bobber-occluder", action="store_true",
                    help="use the existing bobber detector as a context occluder")
    ap.add_argument("--annotate-every", type=int, default=25)
    ap.add_argument("--export-frames", type=int, default=0,
                    help="export this many masked source frames")
    ap.add_argument("--max-age-s", type=float, default=1.0)
    ap.add_argument("--source-name", default=None,
                    help="stable source name used in frame identities/cache")
    return ap


def main() -> int:
    args = build_parser().parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    frames_dir = out / "frames"
    frames_dir.mkdir(exist_ok=True)

    if args.run:
        items = load_run(args.run, stride=args.stride, limit=args.limit)
        source_name = args.run.name
    else:
        items = load_frames_dir(args.frames, mode=args.timestamps,
                                interval_ms=args.interval_ms,
                                stride=args.stride, limit=args.limit)
        source_name = args.frames.name
    if not items:
        print("no frames found", file=sys.stderr)
        return 2
    if args.source_name:
        source_name = args.source_name
    first = cv2.imread(str(items[0].path))
    if first is None:
        print(f"cannot read {items[0].path}", file=sys.stderr)
        return 2
    height, width = first.shape[:2]

    cfg = DetectionConfig(
        fish_conf=args.fish_conf, gold_conf=args.gold_conf,
        use_default_exclusions=not args.no_exclusions)
    if args.detections:
        detector = CachedDetections(args.detections)
    else:
        if not args.model.exists():
            print(f"model not found: {args.model}\n"
                  "use --model or --detections (the public snapshot does not "
                  "redistribute the weights)", file=sys.stderr)
            return 2
        detector = OnnxFishDetector(args.model, cfg)
    bobber = AndroidFishingVision(log=lambda *_: None) if args.bobber_occluder else None

    def context_provider(img, identity: FrameIdentity) -> DetectionContext:
        if bobber is None:
            return DetectionContext(source="p11-replay")
        hit = bobber.detect_bobber(img)
        if hit is None:
            return DetectionContext(source="p11-replay+bobber")
        x, y, _area = hit
        r = max(9.0, 0.035 * min(width, height))
        occ = Occluder(
            bbox_norm=((x - r) / width, (y - r) / height,
                       (x + r) / width, (y + r) / height),
            label="bobber", confidence=0.8, source="android_vision.detect_bobber")
        return DetectionContext(occluders=(occ,), source="p11-replay+bobber")

    perception = FishPerception(
        detector, detection_config=cfg,
        config=PerceptionConfig(max_frame_age_s=args.max_age_s, live=False),
        context_provider=context_provider)

    trace_path = out / "trace.jsonl"
    cache: dict[str, list] = {}
    timings: dict[str, list[float]] = {}
    status_counts: dict[str, int] = {}
    reject_reasons: dict[str, int] = {}
    selection_counts: dict[str, int] = {}
    target_ids: set[str] = set()
    track_ids: set[str] = set()
    tracks_created = 0
    track_lost_events = 0
    track_reacquired_events = 0
    track_expired_events = 0
    max_simultaneous_tracks = 0
    det_counts: list[int] = []
    raw_counts: list[int] = []
    valid_counts: list[int] = []
    target_switches = 0
    last_target_id: str | None = None
    last_status: str | None = None
    loss_events = 0
    recovery_events = 0
    annotated: list[Path] = []
    exported = 0
    total_frames = 0
    peak_memory = 0

    with trace_path.open("w", encoding="utf-8") as trace:
        for item in items:
            img = cv2.imread(str(item.path))
            if img is None:
                continue
            h, w = img.shape[:2]
            identity = FrameIdentity.replay_frame(
                frame_id=f"{source_name}:{item.index}:{item.label}",
                seq=item.index, decode_mono=item.decode_mono,
                width=w, height=h, session_id=f"replay:{source_name}",
                geometry_id=f"{w}x{h}", epoch_id=f"epoch:{source_name}")
            now = identity.decode_mono + max(0.0, args.latency_ms) / 1000.0
            result = perception.process(
                img, identity=identity, now_mono=now,
                context=context_provider(img, identity))
            total_frames += 1
            status_counts[result.frame_status.value] = (
                status_counts.get(result.frame_status.value, 0) + 1)
            selection_counts[result.selection_status.value] = (
                selection_counts.get(result.selection_status.value, 0) + 1)
            for key, value in result.timings_ms.items():
                timings.setdefault(key, []).append(float(value))
            raw_counts.append(int(result.diagnostics.get("raw_detections", 0)))
            valid_counts.append(len(result.batch.detections))
            det_counts.append(len(result.batch.detections) + len(result.batch.rejected))
            max_simultaneous_tracks = max(max_simultaneous_tracks, len(result.tracks))
            for track in result.tracks:
                track_ids.add(track.track_id)
            tracker_diag = result.diagnostics.get("tracker") or {}
            tracks_created += len(tracker_diag.get("new_track_ids", ()) or ())
            track_lost_events += len(tracker_diag.get("lost_track_ids", ()) or ())
            track_reacquired_events += len(tracker_diag.get("reacquired_track_ids", ()) or ())
            track_expired_events += len(tracker_diag.get("expired_track_ids", ()) or ())
            for det in result.batch.rejected:
                reason = det.rejection_reason or "unknown"
                reject_reasons[reason] = reject_reasons.get(reason, 0) + 1
            target = result.target
            previous_target_id = last_target_id
            if target is not None:
                target_ids.add(target.target_id)
                if last_target_id is not None and target.target_id != last_target_id:
                    target_switches += 1
                last_target_id = target.target_id
            if result.selection_status.value == "selected":
                if last_status in ("held", "abstained"):
                    recovery_events += 1
            elif result.selection_status.value in ("held", "abstained"):
                if last_status == "selected":
                    loss_events += 1
            last_status = result.selection_status.value
            entry = _compact(result, now)
            entry["i"] = item.index
            entry["time_source"] = item.time_source
            entry["source"] = str(item.path.relative_to(item.path.parents[0]))
            if item.synthetic:
                entry["synthetic"] = item.synthetic
            trace.write(json.dumps(entry, ensure_ascii=False) + "\n")

            cache[identity.frame_id] = [
                {"bbox_norm": [round(v, 6) for v in d.bbox_norm],
                 "confidence": round(d.confidence, 6),
                 "class": d.fish_class.value}
                for d in list(result.batch.detections) + list(result.batch.rejected)
            ]

            should_annotate = (total_frames == 1
                               or (args.annotate_every > 0
                                   and (item.index % args.annotate_every == 0))
                               or (target is not None
                                   and target.target_id != previous_target_id))
            if should_annotate:
                vis = _draw_result(img, result)
                path = frames_dir / f"{item.index:05d}_{item.label}.jpg"
                cv2.imwrite(str(path), vis, [cv2.IMWRITE_JPEG_QUALITY, 90])
                annotated.append(path)
            if args.export_frames and exported < args.export_frames:
                path = frames_dir / f"source_{item.index:05d}.jpg"
                cv2.imwrite(str(path), mask_uid(img),
                            [cv2.IMWRITE_JPEG_QUALITY, 90])
                exported += 1

            # Inject a duplicate frame for semantic validation.  It must not
            # advance tracking or create a new identity.
            if args.duplicate_every and (item.index + 1) % args.duplicate_every == 0:
                dup = perception.process(
                    img, identity=identity, now_mono=now,
                    context=context_provider(img, identity))
                status_counts[dup.frame_status.value] = (
                    status_counts.get(dup.frame_status.value, 0) + 1)
                selection_counts[dup.selection_status.value] = (
                    selection_counts.get(dup.selection_status.value, 0) + 1)
                entry = _compact(dup, now)
                entry["i"] = item.index
                entry["synthetic"] = "duplicate"
                trace.write(json.dumps(entry, ensure_ascii=False) + "\n")
                total_frames += 1

            if total_frames % 25 == 0:
                peak_memory = max(peak_memory,
                                  resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)

    peak_memory = max(peak_memory, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    cache_path = out / "detections_cache.json"
    cache_path.write_text(json.dumps({
        "detector": detector.descriptor().as_dict(),
        "frames": cache,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    if annotated:
        _contact_sheet(annotated[:12], out / "contact_sheet.jpg")
    descriptor = detector.descriptor().as_dict()
    summary = {
        "schema": "petit.p11.replay.v1",
        "source": {"kind": "run" if args.run else "frames",
                   "name": source_name,
                   "path": str((args.run or args.frames).resolve()),
                   "width": width, "height": height,
                   "frames_loaded": len(items),
                   "frames_processed": total_frames,
                   "timestamp_mode": args.timestamps if args.frames else "run_mono",
                   "time_sources": {src: sum(1 for it in items
                                             if it.time_source == src)
                                    for src in {it.time_source for it in items}},
                   "source_name_override": args.source_name,
                   "simulated_latency_ms": args.latency_ms,
                   "duplicate_every": args.duplicate_every},
        "detector": descriptor,
        "detection": {
            "status_counts": status_counts,
            "rejected_reasons": reject_reasons,
            "timings_ms": {k: _timing_stats(v) for k, v in timings.items()},
            "peak_memory_kb": peak_memory,
        },
        "tracking": {
            "track_ids": sorted(track_ids),
            "tracks_created": tracks_created,
            "max_simultaneous_tracks": max_simultaneous_tracks,
            "track_lost_events": track_lost_events,
            "track_reacquired_events": track_reacquired_events,
            "track_expired_events": track_expired_events,
            "detections_per_frame": {
                "mean": round(sum(det_counts) / max(1, len(det_counts)), 4),
                "max": max(det_counts) if det_counts else 0,
            },
            "valid_detections_per_frame": {
                "mean": round(sum(valid_counts) / max(1, len(valid_counts)), 4),
                "max": max(valid_counts) if valid_counts else 0,
            },
            "raw_detections_per_frame": {
                "mean": round(sum(raw_counts) / max(1, len(raw_counts)), 4),
                "max": max(raw_counts) if raw_counts else 0,
            },
            "target_ids": sorted(target_ids),
            "target_switches": target_switches,
            "selected_frames": selection_counts.get("selected", 0),
            "held_frames": selection_counts.get("held", 0),
            "abstained_frames": selection_counts.get("abstained", 0),
            "loss_events": loss_events,
            "recovery_events": recovery_events,
            "selection_counts": selection_counts,
        },
        "annotated_frames": len(annotated),
        "exported_frames": exported,
        "accuracy": {
            "computed": False,
            "reason": "no ground-truth annotations for these frames; "
                      "detection precision/recall must not be inferred from "
                      "synthetic or cache data",
        },
        "physical_validation": {
            "performed": False,
            "reason": "offline policy: tablet/ADB/scrcpy/game were not used",
            "pending_scenarios": [
                "continuous real gameplay at the production capture profile",
                "two or more fish crossing, with identity switches",
                "fish entering/leaving the HUD or character occlusion",
                "camera rotation and zoom changes (geometry transform)",
                "false positives on bobber, action icon and water highlights",
                "reachable-zone/range calibration for target selection",
                "long-run 30+ minutes thermal/memory behaviour",
            ],
        },
        "reproduce": {
            "command": " ".join([sys.executable, str(Path(__file__).name),
                                 *sys.argv[1:]]),
            "cache": str(cache_path.relative_to(out)),
            "trace": str(trace_path.relative_to(out)),
        },
    }
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_report(out / "report.md", summary)
    print(json.dumps({
        "out": str(out),
        "frames": total_frames,
        "selected": selection_counts.get("selected", 0),
        "abstained": selection_counts.get("abstained", 0),
        "target_switches": target_switches,
        "timings": {k: v.get("p50") for k, v in summary["detection"]["timings_ms"].items()},
    }, indent=1))
    return 0


def _write_report(path: Path, summary: dict) -> None:
    d = summary["detection"]
    t = summary["tracking"]
    lines = [
        "# P11 offline replay report",
        "",
        f"- Source: `{summary['source']['path']}` ({summary['source']['name']})",
        f"- Frames loaded/processed: **{summary['source']['frames_loaded']} / "
        f"{summary['source']['frames_processed']}**",
        f"- Time source: `{summary['source']['timestamp_mode']}`; "
        f"simulated latency: {summary['source']['simulated_latency_ms']} ms",
        f"- Detector: `{summary['detector']['model_path']}`",
        f"- Model SHA-256: `{summary['detector']['model_sha256']}`",
        f"- Input/output: `{summary['detector']['input_shape']}` → "
        f"`{summary['detector']['output_shape']}`",
        f"- Classes: {summary['detector']['classes']}; thresholds "
        f"{summary['detector']['thresholds']}; NMS {summary['detector']['nms_iou']}",
        "",
        "## Timings (ms, offline host)",
        "",
        "| Stage | p50 | p95 | max | n |",
        "|---|---:|---:|---:|---:|",
    ]
    for key, stats in d["timings_ms"].items():
        lines.append(f"| {key} | {stats.get('p50')} | {stats.get('p95')} | "
                     f"{stats.get('max')} | {stats.get('n')} |")
    lines += [
        "",
        "## Detection / gating",
        "",
        f"- Frame status: `{json.dumps(d['status_counts'], ensure_ascii=False)}`",
        f"- Rejection reasons: `{json.dumps(d['rejected_reasons'], ensure_ascii=False)}`",
        f"- Peak RSS: **{d['peak_memory_kb']} KiB**",
        "",
        "## Tracking and selection",
        "",
        f"- Track identities seen: `{t['track_ids']}`; created: {t['tracks_created']}; "
        f"max simultaneous: {t['max_simultaneous_tracks']}",
        f"- Track lost/reacquired/expired events: {t['track_lost_events']}/"
        f"{t['track_reacquired_events']}/{t['track_expired_events']}",
        f"- Target identities: `{t['target_ids']}`",
        f"- Selected frames: **{t['selected_frames']}**; held: "
        f"{t['held_frames']}; abstained: {t['abstained_frames']}",
        f"- Target switches: **{t['target_switches']}**; loss events: "
        f"{t['loss_events']}; recovery events: {t['recovery_events']}",
        "",
        "## What this evidence does and does not prove",
        "",
        "It proves the offline pipeline runs end-to-end on existing frames, "
        "that frame/session/geometry/epoch identity is preserved, and that the "
        "tracker/selector produce explicit states and reasons.  It does **not** "
        "prove in-game accuracy, reachability, catch rate or physical latency: "
        "no tablet, ADB, scrcpy or game session was used.",
        "",
        "Accuracy/recall are **not computed** because there are no suitable "
        "ground-truth annotations. Synthetic/cached detection fixtures are "
        "used only for semantic tests, never as accuracy evidence.",
        "",
        "## Pending physical scenarios",
        "",
    ]
    lines += [f"- {item}" for item in summary["physical_validation"]["pending_scenarios"]]
    lines += ["", f"Generated: {time.strftime('%Y-%m-%dT%H:%M:%S%z')}", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())