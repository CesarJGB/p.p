#!/usr/bin/env python3
"""E02 / V02 offline verification: diagnostics outside the touch deadline.

The same virtual trace is replayed with six recorder configurations:

* normal writer;
* artificially slow writer;
* saturated image/event queues;
* writer with image I/O errors;
* disconnected writer (no writer thread, memory journal fallback);
* ``--no-record`` (frames disabled).

It then measures, with real monotonic clocks, the paths the roadmap names:

* ``detect_end -> intent_enqueued`` in ``SemiAutoFisher._wait_bite``;
* ``scheduled_up -> sent_up`` in ``SemiAutoFisher._release``;
* ``enqueue -> written`` in the writer.

No tablet, ADB, scrcpy-server, network or physical game is used.  Run inside the
project venv (NumPy + OpenCV + PyAV):

    PYTHONPATH=src .venv/bin/python scripts/e02_verify.py

Exit code 0 means every offline V02 check passed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from petit.android_vision import BiteHit  # noqa: E402
from petit.recording import (PRIORITY_OPTIONAL, PRIORITY_RED,
                             PRIORITY_RING, PRIORITY_TERMINAL,
                             TERMINAL_EVENTS, RunRecorder)  # noqa: E402
from petit.semiauto import SemiAutoFisher  # noqa: E402
from petit.video import FakeClock, FramePacket, PTS_VERIFIED  # noqa: E402

INITIAL_SHA = "08cdce76992f485bec9b4cfcb8dc04e619a31d77"
BRANCH = "e02/diagnostico-asinc"
UP_BUDGET_MS = 25.0
DETECT_ENQUEUE_BUDGET_MS = 5.0
POST_DETECT_BUDGET_MS = 20.0
ENQUEUE_CALL_BUDGET_MS = 20.0

CHECKS: list[dict] = []


def check(check_id: str, passed: bool, detail=None) -> None:
    CHECKS.append({"id": check_id, "pass": bool(passed), "detail": detail})


# ---------------------------------------------------------------------------
# Trace definition (virtual monotonic clock, identical in every scenario)
# ---------------------------------------------------------------------------
# Each row: (offset_s, event, data, terminal, image, ring, detect_delta_s)
#   image = None | (tag, priority, overlay)
TRACE: list[tuple] = [
    (0.000, "run_start", {"mode": "manual", "max_attempts": 1, "once": True},
     False, None, False, None),
    (0.010, "phase", {"note": "preflight"}, False, None, False, None),
    (0.020, "preflight", {"tool_panel_score": 0.454, "idle": True},
     False, ("preflight", PRIORITY_OPTIONAL, None), False, None),
    (0.100, "phase", {"note": "casting"}, False, None, False, None),
    (0.110, "cast_detected", {"source": "manual", "tool_panel": 0.0},
     False, None, False, None),
    (0.500, "touch", {"action": "down", "reason": "auto_cast"},
     True, None, False, None),
    (1.000, "touch", {"action": "up", "reason": "auto_cast",
                      "scheduled_up_mono": 1.000, "sent_up_mono": 1.0002},
     True, None, False, None),
    (1.100, "phase", {"note": "wait_bite"}, False, None, False, None),
    (1.150, "bobber", {"x": 479.0, "y": 320.4, "area": 197},
     False, ("cast_landed", PRIORITY_OPTIONAL, {"text": "cast landed"}),
     False, None),
    (1.200, "phase", {"note": "waiting"}, False, None, False, None),
    (1.300, "waiting", {"elapsed_s": 0.2}, False,
     ("waiting_1", PRIORITY_OPTIONAL, None), True, None),
    (2.000, "waiting", {"elapsed_s": 0.9}, False,
     ("waiting_2", PRIORITY_OPTIONAL, None), True, None),
    (2.700, "waiting", {"elapsed_s": 1.6}, False, None, True, None),
    (4.000, "waiting", {"elapsed_s": 2.9}, False,
     ("waiting_3", PRIORITY_OPTIONAL, None), True, None),
    (5.000, "waiting", {"elapsed_s": 3.9}, False, None, True, None),
    (6.000, "bite", {"cc": 0.928, "sq": 0.986, "scale": 0.9,
                     "x": 512, "y": 300, "frames_waited": 5},
     True, ("bite", PRIORITY_TERMINAL, {"text": "BITE cc=0.93"}),
     False, 0.002),
    (6.001, "touch", {"action": "down", "reason": "bite_hookset"},
     True, None, False, None),
    (6.200, "red", {"event": 1, "held_ms": 400.8,
                    "segment": [334, 249, 636, 313]},
     False, ("red_1", PRIORITY_RED, {"text": "RED tension"}), False, 0.001),
    (6.450, "touch", {"action": "up", "reason": "heartbeat",
                      "scheduled_up_mono": 6.450, "sent_up_mono": 6.4502},
     True, None, False, None),
    (6.451, "touch", {"action": "down", "reason": "heartbeat_rehold"},
     True, None, False, None),
    (6.900, "red", {"event": 2, "held_ms": 212.6,
                    "segment": [283, 205, 852, 315]},
     False, ("red_2", PRIORITY_RED, {"text": "RED tension"}), False, 0.001),
    (6.901, "touch", {"action": "up", "reason": "red_flush",
                      "scheduled_up_mono": 6.900, "sent_up_mono": 6.9002},
     True, None, False, None),
    (7.000, "touch", {"action": "down", "reason": "red_rehold"},
     True, None, False, None),
    (8.000, "touch", {"action": "up", "reason": "red_flush",
                      "scheduled_up_mono": 8.000, "sent_up_mono": 8.0002},
     True, None, False, None),
    (8.001, "touch", {"action": "down", "reason": "rehold"},
     True, None, False, None),
    (10.000, "reel_result", {"outcome": "caught", "idle": True,
                             "toast_score": 0.0, "evidence": "idle_hud",
                             "red_events": 2, "frames": 12,
                             "elapsed_s": 4.0, "max_hold_ms": 449.0,
                             "holds": 4, "releases": 3, "blind_releases": 0},
     True, None, False, None),
    (10.001, "frame", {"tag": "result_caught"},
     False, ("result_caught", PRIORITY_TERMINAL, {"text": "result caught"}),
     False, None),
    (10.002, "phase", {"note": "result"}, False, None, False, None),
    (10.003, "phase", {"note": "run_end"}, False, None, False, None),
    (10.004, "run_end", {"attempts": 1, "casts": 1, "bites": 1,
                         "catches": 1, "idle_returns": 0, "aborts": 0},
     True, None, False, None),
]

SCENARIOS: dict[str, dict] = {
    "normal": dict(frames=True, slow_write_s=0.0, image_items=32,
                   event_capacity=4096, fault=None, start_writer=True),
    "slow": dict(frames=True, slow_write_s=0.020, image_items=32,
                 event_capacity=4096, fault=None, start_writer=True),
    "saturated": dict(frames=True, slow_write_s=0.020, image_items=3,
                      event_capacity=20, fault=None, start_writer=True),
    "writer_error": dict(frames=True, slow_write_s=0.0, image_items=32,
                         event_capacity=4096, fault="image_error",
                         start_writer=True),
    "disconnected": dict(frames=True, slow_write_s=0.0, image_items=3,
                         event_capacity=8, fault=None, start_writer=False),
    "no_record": dict(frames=False, slow_write_s=0.0, image_items=32,
                      event_capacity=4096, fault=None, start_writer=True),
}


def make_frame(seed: int, width: int = 96, height: int = 64) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, size=(height, width, 3), dtype=np.uint8)


def replay_trace(name: str, config: dict, root: Path) -> tuple[dict, dict]:
    clock = FakeClock(1_000.0)
    rec = RunRecorder(
        root, frames=config["frames"], ring_fps=1_000.0,
        event_capacity=config["event_capacity"],
        image_items=config["image_items"], image_bytes=8 * 1024 * 1024,
        slow_write_s=config["slow_write_s"], fault=config["fault"],
        start_writer=config["start_writer"], clock=clock,
        perf_clock=time.monotonic)
    frames = [make_frame(i) for i in range(len(TRACE) + 1)]
    previous = 0.0
    for i, (offset, event, data, terminal, image, ring, detect_delta) in enumerate(TRACE):
        clock.advance(offset - previous)
        previous = offset
        if ring:
            rec.push_ring(frames[i], seq=100 + i)
        detect_end = (clock.now - detect_delta) if detect_delta is not None else None
        tag = overlay = None
        priority = PRIORITY_OPTIONAL
        save = False
        if image is not None:
            tag, priority, overlay = image
            save = True
        rec.log(event, data=data, terminal=terminal, seq=100 + i,
                frame=frames[i] if save else None, save=save, tag=tag,
                overlay=overlay, priority=priority,
                detect_end_mono=detect_end)
        if event == "bite":
            rec.dump_ring("pre_bite")
    summary = {
        "mode": "manual",
        "attempts": [{"n": 1, "result": "caught"}],
        "totals": {"attempts": 1, "casts": 1, "bites": 1, "catches": 1,
                   "idle_returns": 0, "aborts": 0},
        "latency": {},
    }
    stats = rec.close(final_summary=summary, timeout_s=8.0)
    return stats, summary


def read_events(root: Path) -> list[dict]:
    path = root / "events.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def event_view(records: list[dict], *, only_terminal: bool = False,
               exclude: set[str] | None = None) -> list[dict]:
    exclude = exclude or set()
    view = []
    for rec in records:
        event = rec.get("event")
        if event in exclude:
            continue
        if event in ("frame_written", "recording_summary", "frame"):
            continue
        if only_terminal and event not in TERMINAL_EVENTS:
            continue
        data = dict(rec.get("data") or {})
        # ``path``/``tag`` are added only when an image was requested; they
        # are diagnostic payload, not semantic trace state.  Ignoring them
        # lets normal and --no-record traces compare event-by-event.
        data.pop("path", None)
        data.pop("tag", None)
        view.append({
            "event": event,
            "mono": rec.get("mono"),
            "state": rec.get("state"),
            "data": data,
        })
    return view


def result_view(records: list[dict]) -> list[dict]:
    return [{"event": r.get("event"), "data": r.get("data")}
            for r in records if r.get("event") in ("reel_result", "run_end")]


def frame_written(records: list[dict]) -> dict[str, dict]:
    return {r.get("data", {}).get("path"): r for r in records
            if r.get("event") == "frame_written"}


def sha256_dir(path: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file():
            h.update(p.name.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Fake actuator/frame that exercises the real SemiAutoFisher path
# ---------------------------------------------------------------------------
class FakeClient:
    info = "fake-capture"
    max_fps = 12
    bitrate = 900_000

    def __init__(self) -> None:
        self._served = 0
        self.hold_ends = 0
        self.last_up: float | None = None

    def frame_packet(self):
        if self._served >= 1:
            return None
        self._served += 1
        now = time.monotonic()
        return FramePacket(
            img=make_frame(99), seq=7, pts_us=0,
            recv_mono=now, decode_mono=now, publish_mono=now,
            consume_mono=now, width=96, height=64, session_id="s",
            geometry_id="g", geometry_generation=1, epoch_id="e",
            session_epoch=1, packet_seq=1, decode_index=1,
            pts_identity=PTS_VERIFIED, time_valid=True, actionable=True)

    def hold_start(self, x, y):
        return None

    def hold_end(self, x, y):
        self.hold_ends += 1
        self.last_up = time.monotonic()

    def tap(self, x, y, hold_s=0.1):
        return None


class FakeVision:
    def __init__(self, *, detect_sleep_s: float = 0.002) -> None:
        self.detect_sleep_s = detect_sleep_s
        self.detect_end: float | None = None

    def tool_panel_score(self, frame):
        return 0.0

    def detect_bite(self, frame):
        time.sleep(self.detect_sleep_s)
        self.detect_end = time.monotonic()
        return BiteHit(cx=10, cy=10, cc=0.93, sq=0.99, scale=0.9)

    def detect_bobber(self, frame):
        return None

    def detect_red_line(self, frame):
        return None

    def score_catch_toast(self, frame):
        return 0.0


def wait_bite_probe(root: Path, *, frames: bool, slow_write_s: float,
                    prefill: int) -> dict:
    rec = RunRecorder(root, frames=frames, image_items=2,
                      slow_write_s=slow_write_s, ring_fps=1_000.0)
    img = make_frame(123)
    for i in range(prefill):
        rec.log("waiting", data={"prefill": i}, frame=img, save=True,
                tag=f"prefill_{i}", priority=PRIORITY_OPTIONAL)
    vision = FakeVision()
    fisher = SemiAutoFisher(FakeClient(), run_dir=root, recorder=rec,
                            vision=vision, log=lambda _m: None)
    started = time.monotonic()
    hit = fisher._wait_bite(None)
    returned = time.monotonic()
    post_detect_ms = ((returned - vision.detect_end) * 1000.0
                      if vision.detect_end is not None else None)
    stats = rec.close(final_summary={"attempts": []}, timeout_s=5.0)
    records = read_events(root)
    bite = next((r for r in records if r.get("event") == "bite"), None)
    return {
        "hit": hit is not None,
        "return_ms": round((returned - started) * 1000.0, 3),
        "post_detect_ms": (round(post_detect_ms, 3)
                           if post_detect_ms is not None else None),
        "detect_to_enqueue_ms": (bite or {}).get("data", {}).get(
            "detect_to_enqueue_ms"),
        "bite_before_frame": (
            next((i for i, r in enumerate(records)
                  if r.get("event") == "bite"), 10**9)
            < next((i for i, r in enumerate(records)
                    if r.get("event") == "frame"
                    and r.get("data", {}).get("tag") == "bite"), 10**9)),
        "stats": stats,
        "events": records,
    }


def release_probe(root: Path, *, config: dict, prefill_images: int,
                  prefill_events: int, trials: int = 8) -> dict:
    rec = RunRecorder(
        root, frames=config["frames"], image_items=config["image_items"],
        event_capacity=config["event_capacity"],
        slow_write_s=config["slow_write_s"], fault=config["fault"],
        start_writer=config["start_writer"])
    img = make_frame(321)
    for i in range(prefill_images):
        rec.log("waiting", data={"prefill": i}, frame=img, save=True,
                tag=f"prefill_{i}", priority=PRIORITY_OPTIONAL)
    for i in range(prefill_events):
        rec.log("phase", data={"prefill": i})
    client = FakeClient()
    fisher = SemiAutoFisher(client, run_dir=root, recorder=rec,
                            vision=FakeVision(detect_sleep_s=0.0),
                            log=lambda _m: None)
    samples = []
    for _ in range(trials):
        scheduled = time.monotonic()
        fisher._down = True
        fisher._down_at = scheduled - 0.5
        fisher._down_xy = (100.0, 200.0)
        fisher._release(reason="red_flush", scheduled_up_mono=scheduled)
        if client.last_up is None:
            samples.append(float("inf"))
        else:
            samples.append((client.last_up - scheduled) * 1000.0)
    after_release = time.monotonic()
    stats = rec.close(final_summary={"attempts": []}, timeout_s=8.0)
    records = read_events(root)
    ups = [r for r in records if r.get("event") == "touch"
           and r.get("data", {}).get("action") == "up"]
    return {
        "samples_ms": [round(v, 3) for v in samples],
        "max_ms": round(max(samples), 3),
        "p50_ms": round(sorted(samples)[len(samples) // 2], 3),
        "hold_end_calls": client.hold_ends,
        "after_trials_ms": round((after_release - scheduled) * 1000.0, 3),
        "stats": stats,
        "ups": ups,
        "events": records,
    }


# ---------------------------------------------------------------------------
# Static audit
# ---------------------------------------------------------------------------
def static_checks() -> dict:
    semiauto = (ROOT / "src" / "petit" / "semiauto.py").read_text(encoding="utf-8")
    recording = (ROOT / "src" / "petit" / "recording.py").read_text(encoding="utf-8")
    cli = (ROOT / "scripts" / "fish_semiauto.py").read_text(encoding="utf-8")

    check("static/semiauto_has_no_image_io",
          "cv2.imwrite" not in semiauto and "cv2.imencode" not in semiauto
          and "draw_overlay" not in semiauto,
          "no JPEG encoder or overlay painter in the session module")
    check("static/save_only_enqueues",
          "self.rec.log(" in semiauto and "save_frame(frame" not in semiauto,
          "SemiAutoFisher._save delegates to the bounded recorder")
    check("static/push_ring_has_no_encoder",
          "imencode" not in recording,
          "ring stores immutable frame references only")

    bite_start = semiauto.index('self.rec.log("bite"')
    bite_ring = semiauto.index('self.rec.dump_ring("pre_bite"', bite_start)
    bite_save = semiauto.index('self._save(pkt.img, "bite"', bite_ring)
    check("static/bite_intent_before_images",
          bite_start < bite_ring < bite_save,
          {"intent_line": semiauto[:bite_start].count("\n") + 1,
           "ring_line": semiauto[:bite_ring].count("\n") + 1,
           "image_line": semiauto[:bite_save].count("\n") + 1})

    release_start = semiauto.index("def _release(")
    release_end = semiauto.index("def _age_rel_ms", release_start)
    release_src = semiauto[release_start:release_end]
    check("static/up_contract_recorded",
          "scheduled_up_mono" in release_src and "sent_up_mono" in release_src
          and release_src.index("sent = self._clock()")
          < release_src.index('self.rec.log("touch"'),
          "sent time is sampled before the event is queued")
    # E04 moved the recovery loop into petit.recovery.RecoveryPolicy.  The
    # intent of this check is unchanged: a release must be driven by an
    # absolute policy deadline, not by the next frame or by the writer.  Accept
    # either the pre-E04 direct call sites or the canonical E04 command with
    # its monotonic deadline.
    recovery_src = (ROOT / "src/petit/recovery.py").read_text(encoding="utf-8")
    legacy_deadline = (
        "scheduled_up_mono=red_release_due" in semiauto
        and "scheduled_up_mono=self._down_at + HEARTBEAT_HOLD_S" in semiauto)
    canonical_deadline = (
        "class RecoveryCommand" in recovery_src
        and "deadline_mono" in recovery_src
        and "run_recovery" in semiauto
        and "run_recovery" in recovery_src)
    check("static/red_due_uses_policy_clock",
          legacy_deadline or canonical_deadline,
          "release is driven by an absolute monotonic policy deadline")
    check("static/no_record_flag",
          "record_frames=not args.no_record" in cli,
          "--no-record disables frames at the recorder boundary")
    check("static/bounded_queues",
          all(token in recording for token in
              ("event_capacity", "image_items", "image_bytes",
               "ring_items", "ring_bytes")),
          "event, image and ring queues are bounded")
    check("static/single_writer_thread",
          'name="petit-diagnostics"' in recording
          and recording.count("threading.Thread(") == 2,
          "one diagnostics writer (and one console writer)")
    try:
        diff = subprocess.check_output(
            ["git", "diff", "--name-only", INITIAL_SHA, "--",
             "requirements.txt"], cwd=str(ROOT), text=True).strip()
    except Exception:
        diff = "unknown"
    check("static/release_before_close",
          semiauto.index('self._release(reason="shutdown")')
          < semiauto.index('self.rec.close(final_summary=self.summary)'),
          "the shutdown release is emitted before the recorder flush")
    check("static/default_console_async",
          "self.log = log if log is not None else AsyncConsole()" in semiauto
          and "print(" not in semiauto,
          "the default console sink is the bounded writer thread")
    check("static/no_new_dependencies", diff == "",
          {"requirements_diff": diff})
    return {
        "semiauto_lines": len(semiauto.splitlines()),
        "recording_lines": len(recording.splitlines()),
        "cli_lines": len(cli.splitlines()),
    }


# ---------------------------------------------------------------------------
# Recorder unit checks
# ---------------------------------------------------------------------------
def recorder_unit_checks(tmp: Path) -> dict:
    # 1. Occurrence timestamp is not rewritten when the writer is absent.
    clock = FakeClock(500.0)
    root = tmp / "occurrence"
    rec = RunRecorder(root, frames=False, start_writer=False, clock=clock)
    rec.log("run_start", data={"probe": True})
    clock.advance(54.321)
    rec.close({"a": 1})
    records = read_events(root)
    logged = next(r for r in records if r.get("event") == "run_start")
    check("unit/occurrence_timestamp_preserved",
          logged.get("mono") == 500.0,
          {"recorded_mono": logged.get("mono"), "clock_at_close": clock.now})

    # 2. Producer never blocks on a slow, full image queue.
    root = tmp / "nonblocking"
    rec = RunRecorder(root, frames=True, image_items=2,
                      slow_write_s=0.050, event_capacity=4096)
    img = make_frame(5)
    for i in range(10):
        rec.log("waiting", data={"i": i}, frame=img, save=True,
                tag=f"pre_{i}")
    durations = []
    for i in range(20):
        t0 = time.monotonic()
        rec.log("waiting", data={"i": i}, frame=img, save=True, tag=f"x_{i}")
        durations.append((time.monotonic() - t0) * 1000.0)
    stats = rec.close({"a": 1}, timeout_s=5.0)
    check("unit/producer_nonblocking",
          max(durations) < ENQUEUE_CALL_BUDGET_MS,
          {"max_ms": round(max(durations), 3),
           "budget_ms": ENQUEUE_CALL_BUDGET_MS,
           "dropped": stats["image_queue"]["dropped"]})

    # 3. Priority: a terminal image evicts optional work, never the reverse.
    root = tmp / "priority"
    rec = RunRecorder(root, frames=True, image_items=3, start_writer=False)
    for i in range(3):
        rec.log("waiting", data={"i": i}, frame=img, save=True,
                tag=f"opt_{i}", priority=PRIORITY_OPTIONAL)
    rec.log("bite", data={}, terminal=True, frame=img, save=True, tag="bite",
            priority=PRIORITY_TERMINAL)
    # Inspect the queue policy before close(): with no writer the pending
    # terminal job is later counted as an explicit close-time loss, which is
    # a different (and correctly reported) condition.
    before_close = rec.stats()
    stats = rec.close({"a": 1})
    drops = before_close["image_queue"]["drops_by_priority"]
    check("unit/terminal_image_priority",
          drops.get(str(PRIORITY_OPTIONAL), 0) >= 1
          and drops.get(str(PRIORITY_TERMINAL), 0) == 0
          and before_close["image_queue"]["enqueued"] == 4,
          {"drops_before_close": drops,
           "drops_at_close": stats["image_queue"]["drops_by_priority"]})

    # 4. Terminal events survive an event queue full of optional records.
    root = tmp / "event_priority"
    rec = RunRecorder(root, frames=False, event_capacity=8, start_writer=False)
    for i in range(20):
        rec.log("phase", data={"i": i})
    rec.log("touch", data={"action": "up", "reason": "red_flush"},
            terminal=True)
    stats = rec.close({"a": 1})
    records = read_events(root)
    check("unit/terminal_event_priority",
          any(r.get("event") == "touch" for r in records)
          and stats["event_queue"]["dropped"] >= 1
          and stats["event_queue"]["critical_dropped"] == 0,
          {"dropped": stats["event_queue"]["dropped"],
           "critical_evicted": stats["event_queue"]["critical_evicted"],
           "critical_dropped": stats["event_queue"]["critical_dropped"],
           "records": len(records)})

    # 5. No-record performs zero image work.
    root = tmp / "no_record_unit"
    rec = RunRecorder(root, frames=False)
    rec.log("waiting", frame=img, save=True, tag="never", overlay={"text": "x"})
    rec.push_ring(img, 1)
    rec.dump_ring("pre_bite")
    stats = rec.close({"a": 1})
    check("unit/no_record_zero_image_work",
          stats["image_queue"]["enqueued"] == 0
          and stats["image_queue"]["saved"] == 0
          and stats["image_queue"]["encoded"] == 0
          and stats["overlays_drawn"] == 0
          and stats["ring"]["stored"] == 0
          and not (root / "frames").exists(),
          {"stats": {k: stats[k] for k in ("overlays_drawn",)},
           "frames_dir": (root / "frames").exists()})
    return {"nonblocking_max_ms": round(max(durations), 3),
            "priority_drops": drops,
            "event_drops": stats["event_queue"]["dropped"]}


# ---------------------------------------------------------------------------
# Regression suites
# ---------------------------------------------------------------------------
def regression_checks(tmp: Path) -> dict:
    e00 = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "e00_verify.py")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180)
    try:
        e00_json = json.loads(e00.stdout)
    except json.JSONDecodeError:
        e00_json = {}
    check("regression/e00_26",
          e00.returncode == 0 and e00_json.get("passed") is True,
          {"returncode": e00.returncode, "passed": e00_json.get("passed"),
           "checks": len(e00_json.get("checks", []))})

    out = tmp / "e01"
    e01 = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "e01_verify.py"),
         "--out", str(out)], cwd=str(ROOT), capture_output=True,
        text=True, timeout=240)
    try:
        e01_json = json.loads(e01.stdout)
    except json.JSONDecodeError:
        e01_json = {}
    check("regression/e01_54",
          e01.returncode == 0 and e01_json.get("verdict") == "PASS"
          and e01_json.get("checks") == 54,
          {"returncode": e01.returncode,
           "verdict": e01_json.get("verdict"),
           "checks": e01_json.get("checks")})
    return {"e00": e00_json.get("passed"), "e01": e01_json.get("verdict"),
            "e01_checks": e01_json.get("checks")}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="artifacts/e02")
    ap.add_argument("--keep-trace", action="store_true",
                    help="copy the normal trace to <out>/v02_trace")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="petit-e02-"))

    scenario_metrics: dict[str, dict] = {}
    scenario_roots: dict[str, Path] = {}
    records_by: dict[str, list[dict]] = {}
    try:
        # -- trace replay across writer conditions -------------------------
        for name, config in SCENARIOS.items():
            root = tmp / f"trace_{name}"
            stats, summary = replay_trace(name, config, root)
            records = read_events(root)
            scenario_metrics[name] = {
                "stats": stats,
                "summary": {k: summary.get(k) for k in
                            ("frames_saved", "frames_queued",
                             "diagnostic_complete")},
                "events": len(records),
                "trace_sha256": sha256_dir(root),
            }
            scenario_roots[name] = root
            records_by[name] = records

        normal = event_view(records_by["normal"])
        slow = event_view(records_by["slow"])
        no_record = event_view(records_by["no_record"])
        error = event_view(records_by["writer_error"])
        saturated_terminal = event_view(records_by["saturated"],
                                        only_terminal=True)
        normal_terminal = event_view(records_by["normal"],
                                     only_terminal=True)
        disconnected_terminal = event_view(records_by["disconnected"],
                                           only_terminal=True)

        check("trace/normal_slow_identical",
              normal == slow,
              {"normal_events": len(normal), "slow_events": len(slow)})
        check("trace/normal_error_events_identical",
              event_view(records_by["writer_error"],
                         exclude={"io_error"}) == normal,
              {"error_events": len(error)})
        check("trace/no_record_events_identical", normal == no_record,
              {"no_record_events": len(no_record)})
        check("trace/saturated_terminal_identical",
              normal_terminal == saturated_terminal,
              {"normal": len(normal_terminal),
               "saturated": len(saturated_terminal)})
        check("trace/disconnected_terminal_recovered",
              normal_terminal == disconnected_terminal,
              {"normal": len(normal_terminal),
               "disconnected": len(disconnected_terminal)})
        check("trace/terminal_results_preserved",
              result_view(records_by["normal"]) == result_view(records_by["slow"])
              == result_view(records_by["writer_error"])
              == result_view(records_by["no_record"])
              == result_view(records_by["saturated"])
              == result_view(records_by["disconnected"]),
              result_view(records_by["normal"]))

        # -- writer behaviour ---------------------------------------------
        nstats = scenario_metrics["normal"]["stats"]
        sstats = scenario_metrics["slow"]["stats"]
        sat = scenario_metrics["saturated"]["stats"]
        err = scenario_metrics["writer_error"]["stats"]
        dis = scenario_metrics["disconnected"]["stats"]
        nor = scenario_metrics["no_record"]["stats"]

        check("writer/normal_complete",
              nstats["diagnostic_complete"] is True
              and nstats["image_queue"]["saved"] >= 6
              and nstats["image_queue"]["dropped"] == 0
              and nstats["io_errors"] == 0,
              {"saved": nstats["image_queue"]["saved"],
               "dropped": nstats["image_queue"]["dropped"]})
        check("writer/slow_complete",
              sstats["diagnostic_complete"] is True
              and sstats["image_queue"]["saved"]
              == nstats["image_queue"]["saved"]
              and sstats["image_queue"]["dropped"] == 0,
              {"saved": sstats["image_queue"]["saved"],
               "enqueue_to_written_ms": sstats["enqueue_to_written_ms"]})
        slow_max = sstats["enqueue_to_written_ms"]["max"] or 0.0
        normal_max = nstats["enqueue_to_written_ms"]["max"] or 0.0
        check("writer/slow_writer_is_slower",
              slow_max > normal_max + 10.0,
              {"normal_max_ms": normal_max, "slow_max_ms": slow_max})
        check("writer/saturated_drops_visible",
              sat["diagnostic_complete"] is False
              and sat["image_queue"]["dropped"] > 0
              and "image_dropped" in sat["diagnostic_incomplete_reasons"],
              {"dropped": sat["image_queue"]["dropped"],
               "reasons": sat["diagnostic_incomplete_reasons"],
               "by_priority": sat["image_queue"]["drops_by_priority"]})
        terminal_files = {p.name for p in
                          (scenario_roots["saturated"] / "frames").glob("*.jpg")}
        check("writer/saturated_preserves_terminal_images",
              any("bite" in name for name in terminal_files)
              and any("result" in name for name in terminal_files),
              sorted(terminal_files))
        check("writer/error_visible_and_actuator_safe",
              err["io_errors"] > 0
              and err["image_queue"]["failed"] > 0
              and err["diagnostic_complete"] is False,
              {"io_errors": err["io_errors"],
               "failed": err["image_queue"]["failed"]})
        check("writer/disconnected_fallback",
              dis["writer_started"] is False
              and dis["terminal_events_recovered"] > 0
              and dis["image_queue"]["dropped"] > 0
              and dis["diagnostic_complete"] is False
              and (scenario_roots["disconnected"] / "summary.json").is_file(),
              {"recovered": dis["terminal_events_recovered"],
               "dropped": dis["image_queue"]["dropped"]})
        check("writer/no_record_zero_images",
              nor["frames_enabled"] is False
              and nor["image_queue"]["enqueued"] == 0
              and nor["image_queue"]["saved"] == 0
              and nor["image_queue"]["encoded"] == 0
              and nor["overlays_drawn"] == 0
              and nor["ring"]["stored"] == 0
              and not (scenario_roots["no_record"] / "frames").exists()
              and nor["diagnostic_complete"] is True,
              {"images": nor["image_queue"],
               "frames_dir": (scenario_roots["no_record"] / "frames").exists()})
        check("writer/enqueue_to_written_instrumented",
              nstats["enqueue_to_written_ms"]["n"] >= 6
              and nstats["enqueue_to_written_ms"]["p50"] is not None,
              nstats["enqueue_to_written_ms"])
        bounds = []
        for name, st in scenario_metrics.items():
            iq = st["stats"]["image_queue"]
            eq = st["stats"]["event_queue"]
            bounds.append({
                "scenario": name,
                "event_peak": eq["peak"], "event_capacity": eq["capacity"],
                "image_peak_items": iq["peak_items"],
                "image_capacity_items": iq["capacity_items"],
                "image_peak_bytes": iq["peak_bytes"],
                "image_capacity_bytes": iq["capacity_bytes"],
            })
        check("writer/queues_bounded",
              all(b["event_peak"] <= b["event_capacity"]
                  and b["image_peak_items"] <= b["image_capacity_items"]
                  and b["image_peak_bytes"] <= b["image_capacity_bytes"]
                  for b in bounds),
              bounds)

        # -- detect_end -> intent_enqueued (real method) -------------------
        wb_slow = wait_bite_probe(tmp / "wait_bite_slow", frames=True,
                                  slow_write_s=0.050, prefill=3)
        check("timing/detect_end_to_intent",
              wb_slow["hit"] is True
              and wb_slow["detect_to_enqueue_ms"] is not None
              and wb_slow["detect_to_enqueue_ms"] <= DETECT_ENQUEUE_BUDGET_MS,
              {"detect_to_enqueue_ms": wb_slow["detect_to_enqueue_ms"],
               "budget_ms": DETECT_ENQUEUE_BUDGET_MS})
        check("timing/no_image_work_after_detect",
              wb_slow["post_detect_ms"] is not None
              and wb_slow["post_detect_ms"] <= POST_DETECT_BUDGET_MS
              and wb_slow["bite_before_frame"],
              {"post_detect_ms": wb_slow["post_detect_ms"],
               "budget_ms": POST_DETECT_BUDGET_MS,
               "bite_before_frame": wb_slow["bite_before_frame"]})
        wb_no = wait_bite_probe(tmp / "wait_bite_no_record", frames=False,
                                slow_write_s=0.0, prefill=0)
        check("timing/no_record_no_image_work",
              wb_no["hit"] is True
              and wb_no["stats"]["image_queue"]["enqueued"] == 0
              and wb_no["stats"]["overlays_drawn"] == 0
              and wb_no["stats"]["ring"]["stored"] == 0,
              {"enqueued": wb_no["stats"]["image_queue"]["enqueued"]})

        # -- scheduled_up -> sent_up (real _release) -----------------------
        release_configs = {
            "normal": dict(frames=True, slow_write_s=0.0, image_items=32,
                           event_capacity=4096, fault=None, start_writer=True),
            "slow": dict(frames=True, slow_write_s=0.050, image_items=8,
                         event_capacity=4096, fault=None, start_writer=True),
            "saturated": dict(frames=True, slow_write_s=0.050, image_items=2,
                              event_capacity=8, fault=None, start_writer=True),
            "writer_error": dict(frames=True, slow_write_s=0.0,
                                 image_items=32, event_capacity=4096,
                                 fault="image_error", start_writer=True),
            "disconnected": dict(frames=True, slow_write_s=0.0, image_items=2,
                                 event_capacity=8, fault=None,
                                 start_writer=False),
            "no_record": dict(frames=False, slow_write_s=0.0, image_items=32,
                              event_capacity=4096, fault=None,
                              start_writer=True),
        }
        release_metrics = {}
        for name, config in release_configs.items():
            prefill_images = 10 if name in ("slow", "saturated") else 0
            prefill_events = 20 if name in ("saturated", "disconnected") else 0
            release_metrics[name] = release_probe(
                tmp / f"release_{name}", config=config,
                prefill_images=prefill_images,
                prefill_events=prefill_events)
        for name, metric in release_metrics.items():
            check(f"up/{name}_within_budget",
                  metric["max_ms"] <= UP_BUDGET_MS
                  and metric["hold_end_calls"] == 8,
                  {"max_ms": metric["max_ms"], "p50_ms": metric["p50_ms"],
                   "budget_ms": UP_BUDGET_MS})
        normal_up = release_metrics["normal"]["max_ms"]
        slow_up = release_metrics["slow"]["max_ms"]
        check("up/slow_writer_does_not_shift_up",
              abs(slow_up - normal_up) < 10.0,
              {"normal_max_ms": normal_up, "slow_max_ms": slow_up})
        up_events = [r for r in release_metrics["normal"]["events"]
                     if r.get("event") == "touch"
                     and r.get("data", {}).get("action") == "up"]
        check("up/contract_in_jsonl",
              len(up_events) >= 8
              and all("scheduled_up_mono" in r.get("data", {})
                      and "sent_up_mono" in r.get("data", {})
                      and r["data"].get("scheduled_to_sent_ms", 999)
                      <= UP_BUDGET_MS for r in up_events[-8:]),
              {"up_events": len(up_events),
               "last": up_events[-1].get("data") if up_events else None})

        # -- offline analyzer compatibility --------------------------------
        from petit.offline import analyze_run
        analysis = analyze_run(scenario_roots["normal"])
        replay = analysis.get("event_replay", {})
        check("offline/analyzer_reads_async_run",
              replay.get("event_count", 0) > 0
              and replay.get("file_order_matches_clock") is True
              and not replay.get("missing_mono_lines"),
              {"events": replay.get("event_count"),
               "file_order_matches_clock":
                   replay.get("file_order_matches_clock"),
               "missing_mono_lines": replay.get("missing_mono_lines")})
        coverage = analysis.get("frames", {}).get("coverage", {})
        check("offline/analyzer_frame_catalog",
              coverage.get("total_files", 0) >= 6
              and coverage.get("summary_frames_saved")
              == nstats["image_queue"]["saved"],
              {"total_files": coverage.get("total_files"),
               "summary_saved": coverage.get("summary_frames_saved"),
               "writer_saved": nstats["image_queue"]["saved"]})

        # -- static and unit ----------------------------------------------
        static_metrics = static_checks()
        unit_metrics = recorder_unit_checks(tmp)
        regression = regression_checks(tmp)

        passed = all(c["pass"] for c in CHECKS)
        try:
            head = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=str(ROOT),
                text=True).strip()
        except Exception:
            head = None
        report = {
            "schema": "petit.e02.v02.v1",
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "scope": ("offline V02; no tablet, ADB, scrcpy-server, network "
                      "or physical game"),
            "initial_sha": INITIAL_SHA,
            "branch": BRANCH,
            "head_at_generation": head,
            "environment": {
                "python": sys.version.split()[0],
                "numpy": np.__version__,
            },
            "budgets_offline_ms": {
                "scheduled_up_to_sent_up": UP_BUDGET_MS,
                "detect_end_to_intent_enqueued": DETECT_ENQUEUE_BUDGET_MS,
                "detect_end_to_wait_bite_return": POST_DETECT_BUDGET_MS,
                "single_enqueue_call": ENQUEUE_CALL_BUDGET_MS,
                "note": ("host-side offline budgets; they are not a physical "
                         "Android/network measurement"),
            },
            "scenarios": scenario_metrics,
            "release_probes": {k: {kk: vv for kk, vv in v.items()
                                   if kk not in ("events", "ups")}
                               for k, v in release_metrics.items()},
            "checks": CHECKS,
            "metrics": {
                "static": static_metrics,
                "unit": unit_metrics,
                "regression": regression,
                "wait_bite_slow": {
                    k: v for k, v in wb_slow.items()
                    if k not in ("events", "stats")
                },
                "wait_bite_no_record": {
                    k: v for k, v in wb_no.items()
                    if k not in ("events", "stats")
                },
            },
            "verdict": "PASS" if passed else "FAIL",
            "physical_validation": {
                "e01_gate": {
                    "status": "pending",
                    "executed": False,
                    "reason": ("E01 physical smoke on the tablet was not "
                               "authorised or executed in E02."),
                },
                "e02_gate": {
                    "status": "pending",
                    "executed": False,
                    "reason": ("E02 was verified offline with a virtual trace, "
                               "a fake actuator and a fake frame source; no "
                               "tablet or game session was used."),
                },
            },
            "limitations": [
                "Offline host measurements only; Android scheduling and USB/TCP "
                "touch delivery are not measured.",
                "The trace is synthetic and exercises event ordering, queue "
                "pressure and writer faults, not game detections.",
                "The 25 ms UP budget is an offline contract guard, not a "
                "physical reaction-window measurement.",
                "No detector, threshold or reel policy was changed.",
            ],
            "passed": passed,
        }
        if args.keep_trace:
            dest = out / "v02_trace"
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(scenario_roots["normal"], dest)
            report["trace_artifact"] = str(dest.resolve().relative_to(ROOT))
        report_path = out / "v02_report.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", encoding="utf-8")
        print(json.dumps({
            "schema": report["schema"],
            "verdict": report["verdict"],
            "checks": len(CHECKS),
            "failed": [c["id"] for c in CHECKS if not c["pass"]],
            "report": str(report_path),
        }, ensure_ascii=False, indent=2))
        return 0 if passed else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())