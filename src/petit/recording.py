"""Asynchronous diagnostics recorder (E02).

The detection/action path must never encode a JPEG, draw an overlay, touch the
disk or write to a console.  :class:`RunRecorder` keeps that work on a single
writer thread:

    producer (fisher)                 writer (one thread)
    ------------------                --------------------
    log(event)      -> bounded queue -> JSONL (occurrence time)
    save_frame(ref) -> bounded queue -> overlay + JPEG + disk
    push_ring(ref)  -> bounded ring  -> (no work on the producer thread)

Design rules:

* **Occurrence time, not write time.**  ``log()`` stamps ``t`` and ``mono`` when
  the event happens.  The writer never rewrites them.
* **Bounded by items and bytes.**  Events have a capacity; images have an item
  limit and a byte budget; the pre-event ring has an item and byte limit.  The
  producer never blocks on a full queue: it evicts optional work or drops it and
  increments explicit loss counters.
* **Priority.**  Terminal/release events are protected from eviction.  Terminal
  images (bite/result) outrank red frames, which outrank the pre-bite ring and
  routine frames.  Under saturation the cheapest optional work is dropped.
* **No silent loss.**  ``stats()`` and ``summary["diagnostics"]`` report drops,
  pressure, I/O errors, flush timeouts and the ``diagnostic_complete`` flag.
* **Safe close.**  ``close()`` is called after the contact has been released.
  It drains with a deadline, writes the final summary atomically and never
  touches the actuator path.

The recorder is deliberately dependency-light: NumPy/OpenCV are imported only
inside the writer when an image is actually encoded.  E00's stdlib-only offline
path never imports this module.
"""
from __future__ import annotations

import collections
import copy
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

SCHEMA = "petit.e02.recorder.v1"

#: Events that must survive queue pressure.  A release (``touch`` with
#: ``action=up``), a bite, a result and errors are the evidence of what the
#: actuator did; they are cached in memory as a last-resort journal.
TERMINAL_EVENTS = frozenset({
    "bite",
    "touch",
    "reel_result",
    "run_end",
    "capture_invalid",
    "error",
    "abort",
    "stop",
    "io_error",
    "diagnostic_incomplete",
})

#: Image priorities (lower number = more important).
PRIORITY_TERMINAL = 0
PRIORITY_RED = 1
PRIORITY_RING = 2
PRIORITY_OPTIONAL = 3


def _safe_tag(tag: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(tag))
    return (cleaned or "frame")[:64]


def _percentiles(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "min": None, "p50": None, "p90": None, "max": None}
    ordered = sorted(values)
    n = len(ordered)

    def pick(p: float) -> float:
        if n == 1:
            return ordered[0]
        pos = (n - 1) * p / 100.0
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        frac = pos - lo
        return ordered[lo] * (1.0 - frac) + ordered[hi] * frac

    return {
        "n": n,
        "min": round(ordered[0], 3),
        "p50": round(pick(50), 3),
        "p90": round(pick(90), 3),
        "max": round(ordered[-1], 3),
    }


def _draw_overlay(frame: Any, spec: dict) -> Any:
    # Imported lazily so importing the recorder (e.g. static audit tooling)
    # does not pull OpenCV/NumPy into a stdlib-only process.
    from .android_vision import draw_overlay

    return draw_overlay(frame, **spec)


def _write_jpeg(path: Path, frame: Any, quality: int) -> bool:
    import cv2

    return bool(cv2.imwrite(str(path), frame,
                            [cv2.IMWRITE_JPEG_QUALITY, int(quality)]))


@dataclass
class _Event:
    record: dict
    terminal: bool


@dataclass
class _ImageJob:
    img: Any
    path: str
    abs_path: Path
    tag: str
    overlay: dict | None
    priority: int
    enqueue_perf: float
    capture_mono: float
    enqueued_mono: float
    nbytes: int


class RunRecorder:
    """Bounded, asynchronous JSONL + image recorder.

    Parameters are exposed so V02 can reproduce the same trace with a normal,
    artificially slow, saturated, failing or absent writer.  Production code
    uses the defaults.
    """

    def __init__(
        self,
        root: Path,
        *,
        frames: bool = True,
        ring_fps: float = 6.0,
        quality: int = 88,
        event_capacity: int = 4096,
        image_items: int = 48,
        image_bytes: int = 96 * 1024 * 1024,
        ring_items: int = 16,
        ring_bytes: int = 48 * 1024 * 1024,
        terminal_cache: int = 1024,
        slow_write_s: float = 0.0,
        fault: str | None = None,
        start_writer: bool = True,
        clock: Callable[[], float] = time.monotonic,
        wallclock: Callable[[], float] = time.time,
        perf_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if event_capacity < 4:
            raise ValueError("event_capacity must be >= 4")
        if image_items < 1 or image_bytes < 1:
            raise ValueError("image queue must be bounded")
        if ring_items < 1 or ring_bytes < 1:
            raise ValueError("ring must be bounded")
        if fault not in (None, "image_error", "event_error", "disconnected"):
            raise ValueError(f"unknown writer fault: {fault!r}")

        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.frames_enabled = bool(frames)
        self.frames_dir = self.root / "frames"
        if self.frames_enabled:
            self.frames_dir.mkdir(exist_ok=True)

        self.ring_fps = float(ring_fps)
        self.quality = int(quality)
        self.event_capacity = int(event_capacity)
        self.image_items = int(image_items)
        self.image_bytes = int(image_bytes)
        self.ring_items = int(ring_items)
        self.ring_bytes = int(ring_bytes)
        self.terminal_cache_size = int(terminal_cache)
        self.slow_write_s = max(0.0, float(slow_write_s))
        self.fault = fault
        self._start_writer = bool(start_writer) and fault != "disconnected"

        self._clock = clock
        self._wallclock = wallclock
        self._perf = perf_clock

        self._cv = threading.Condition(threading.RLock())
        self._events: collections.deque[_Event] = collections.deque()
        self._images: collections.deque[_ImageJob] = collections.deque()
        self._terminal_cache: collections.deque[dict] = collections.deque()
        self._ring: collections.deque[tuple[float, int, Any]] = collections.deque()
        self._ring_bytes = 0
        self._last_ring_at = -1e30

        self._event_seq = 0
        self._frame_seq = 0
        self._closing = False
        self._closed = False

        self._events_enqueued = 0
        self._events_written = 0
        self._events_dropped = 0
        self._critical_events_evicted = 0
        self._critical_events_dropped = 0
        self._terminal_events_recovered = 0
        self._event_queue_peak = 0
        self._event_pressure_events = 0

        self._images_enqueued = 0
        self._images_saved = 0
        self._images_encoded = 0
        self._overlays_drawn = 0
        self._images_dropped = 0
        self._images_failed = 0
        self._image_pressure_events = 0
        self._image_bytes_queued = 0
        self._image_queue_peak_items = 0
        self._image_queue_peak_bytes = 0
        self._image_drops_by_priority: dict[int, int] = {}
        self._dropped_samples: list[dict] = []
        self._ring_frames_stored = 0
        self._ring_frames_dropped = 0
        self._ring_peak_bytes = 0

        self._io_errors = 0
        self._last_error: str | None = None
        self._flush_timeout = False
        self._writer_started = False
        self._writer_error: str | None = None

        self._write_samples: collections.deque[float] = collections.deque(maxlen=1024)
        self._image_write_samples: collections.deque[float] = collections.deque(maxlen=1024)
        self._event_write_samples: collections.deque[float] = collections.deque(maxlen=1024)
        self._last_written_event_seq = -1
        self._summary_jobs: collections.deque[dict] = collections.deque(maxlen=2)
        self._thread: threading.Thread | None = None
        self._fh = None
        self._fh_lock = threading.Lock()

        if self._start_writer:
            self._open_event_file()
            self._thread = threading.Thread(
                target=self._writer_loop, name="petit-diagnostics",
                daemon=True)
            self._writer_started = True
            self._thread.start()

    # ------------------------------------------------------------------ paths
    def _allocate_frame_path(self, tag: str) -> str:
        with self._cv:
            self._frame_seq += 1
            number = self._frame_seq
        return f"frames/{number:03d}_{_safe_tag(tag)}.jpg"

    def _abs(self, rel: str) -> Path:
        return self.root / rel

    # ------------------------------------------------------------ event queue
    def log(self, event: str, *, state: str | None = None,
            data: dict | None = None, seq: int | None = None,
            frame: Any | None = None, save: bool = False,
            tag: str | None = None, overlay: dict | None = None,
            priority: int = PRIORITY_OPTIONAL,
            detect_end_mono: float | None = None,
            terminal: bool | None = None) -> dict:
        """Record an event at occurrence time and return its record.

        The call is non-blocking: it only appends small objects to bounded
        queues and, when a frame is requested, enqueues a *reference* to the
        immutable frame for the writer to encode.
        """
        mono = float(self._clock())
        rec: dict = {
            "t": round(float(self._wallclock()), 4),
            "mono": round(mono, 6),
            "event": event,
            "state": state,
            "data": dict(data or {}),
        }
        if seq is not None:
            rec["seq"] = int(seq)
        if detect_end_mono is not None:
            rec["data"]["detect_end_mono"] = round(float(detect_end_mono), 6)
            rec["data"]["intent_enqueued_mono"] = round(mono, 6)
            rec["data"]["detect_to_enqueue_ms"] = round(
                max(0.0, mono - float(detect_end_mono)) * 1000.0, 3)
        image_path: str | None = None
        if frame is not None and save and self.frames_enabled:
            image_path = self._allocate_frame_path(tag or event)
            rec["frame"] = image_path
            rec["data"].setdefault("path", image_path)
            rec["data"].setdefault("tag", tag or event)
        is_terminal = event in TERMINAL_EVENTS if terminal is None else bool(terminal)
        # The event record is queued before the image job, so a fast writer
        # can never emit frame_written before the frame intent it belongs to.
        self._enqueue_event(rec, is_terminal)
        if image_path is not None:
            self._enqueue_image(frame, image_path, tag or event, overlay,
                                priority, mono)
        return rec

    def _enqueue_event(self, rec: dict, terminal: bool) -> bool:
        with self._cv:
            seq = self._event_seq
            self._event_seq += 1
            rec["event_seq"] = seq
            self._events_enqueued += 1
            self._event_queue_peak = max(self._event_queue_peak, len(self._events))

            if len(self._events) >= self.event_capacity:
                self._event_pressure_events += 1
                # First: evict the oldest non-critical event.  A terminal
                # record is never the first victim while optional work exists.
                index = next((i for i, item in enumerate(self._events)
                              if not item.terminal), None)
                if index is not None:
                    del self._events[index]
                    self._events_dropped += 1
                elif not terminal:
                    self._events_dropped += 1
                    return False
                else:
                    # Pathological: a full queue of terminal records.  The
                    # terminal cache keeps the evicted record; this is an
                    # eviction from the queue, not a lost diagnostic.
                    self._events.popleft()
                    self._critical_events_evicted += 1

            item = _Event(rec, terminal)
            self._events.append(item)
            if terminal:
                self._terminal_cache.append(rec)
                if len(self._terminal_cache) > self.terminal_cache_size:
                    self._terminal_cache.popleft()
                    self._critical_events_dropped += 1
            self._cv.notify()
            return True

    # ------------------------------------------------------------ image queue
    def _drop_image(self, job: _ImageJob | None, reason: str) -> None:
        self._images_dropped += 1
        if job is not None:
            self._image_drops_by_priority[job.priority] = (
                self._image_drops_by_priority.get(job.priority, 0) + 1)
            if len(self._dropped_samples) < 32:
                self._dropped_samples.append({
                    "path": job.path, "tag": job.tag, "priority": job.priority,
                    "reason": reason, "enqueue_mono": round(job.enqueued_mono, 6),
                })

    def _enqueue_image(self, img: Any, path: str, tag: str,
                       overlay: dict | None, priority: int,
                       enqueued_mono: float,
                       capture_mono: float | None = None) -> bool:
        if not self.frames_enabled:
            return False
        nbytes = int(getattr(img, "nbytes", 0) or 0)
        with self._cv:
            self._images_enqueued += 1
            job = _ImageJob(
                img=img, path=path, abs_path=self._abs(path), tag=tag,
                overlay=overlay, priority=int(priority),
                enqueue_perf=float(self._perf()),
                capture_mono=float(enqueued_mono if capture_mono is None else capture_mono),
                enqueued_mono=float(enqueued_mono), nbytes=nbytes)

            def full() -> bool:
                return (len(self._images) >= self.image_items
                        or self._image_bytes_queued + nbytes > self.image_bytes)

            if full():
                self._image_pressure_events += 1
                # Evict lower-priority (higher numeric) optional work first.
                while full() and self._images:
                    victim_index = None
                    victim_priority = -1
                    for i, candidate in enumerate(self._images):
                        if candidate.priority > int(priority):
                            if candidate.priority > victim_priority:
                                victim_index = i
                                victim_priority = candidate.priority
                    if victim_index is None:
                        break
                    victim = self._images[victim_index]
                    del self._images[victim_index]
                    self._image_bytes_queued -= victim.nbytes
                    self._drop_image(victim, "evicted_for_priority")
                if full():
                    self._drop_image(job, "queue_full")
                    self._cv.notify()
                    return False

            self._images.append(job)
            self._image_bytes_queued += nbytes
            self._image_queue_peak_items = max(self._image_queue_peak_items,
                                               len(self._images))
            self._image_queue_peak_bytes = max(self._image_queue_peak_bytes,
                                               self._image_bytes_queued)
            self._cv.notify()
            return True

    def save_frame(self, img: Any, tag: str, *,
                   overlay: dict | None = None,
                   priority: int = PRIORITY_OPTIONAL) -> str | None:
        """Enqueue one frame for the writer; return its planned relative path.

        Returns ``None`` without allocating a path or touching pixels when
        ``frames=False`` (``--no-record``).
        """
        if not self.frames_enabled:
            return None
        path = self._allocate_frame_path(tag)
        self._enqueue_image(img, path, tag, overlay, priority,
                            float(self._clock()))
        return path

    # ------------------------------------------------------------------- ring
    def push_ring(self, img: Any, seq: int, now: float | None = None) -> None:
        """Keep a bounded reference ring for pre-event diagnostics.

        No JPEG encoding and no copy happen here.  The old implementation
        encoded every sampled frame on the producer thread.
        """
        if not self.frames_enabled:
            return
        now = float(self._clock()) if now is None else float(now)
        with self._cv:
            if now - self._last_ring_at < 1.0 / max(1e-6, self.ring_fps):
                return
            self._last_ring_at = now
            nbytes = int(getattr(img, "nbytes", 0) or 0)
            while self._ring and (len(self._ring) >= self.ring_items
                                  or self._ring_bytes + nbytes > self.ring_bytes):
                _t, _s, old = self._ring.popleft()
                self._ring_bytes -= int(getattr(old, "nbytes", 0) or 0)
                self._ring_frames_dropped += 1
            if nbytes > self.ring_bytes:
                self._ring_frames_dropped += 1
                return
            self._ring.append((now, int(seq), img))
            self._ring_bytes += nbytes
            self._ring_frames_stored += 1
            self._ring_peak_bytes = max(self._ring_peak_bytes, self._ring_bytes)

    def dump_ring(self, prefix: str) -> list[str]:
        """Move the ring to the image queue (still no encode on this thread)."""
        if not self.frames_enabled:
            self._ring.clear()
            self._ring_bytes = 0
            return []
        with self._cv:
            items = list(self._ring)
            self._ring.clear()
            self._ring_bytes = 0
        out: list[str] = []
        for i, (capture_mono, seq, img) in enumerate(items):
            tag = f"{prefix}_pre{i:02d}_s{seq}"
            path = self._allocate_frame_path(tag)
            self._enqueue_image(img, path, tag, None, PRIORITY_RING,
                                float(self._clock()), capture_mono=capture_mono)
            out.append(path)
        return out

    # ---------------------------------------------------------------- summary
    def write_summary(self, summary: dict) -> None:
        """Queue a summary snapshot; the final summary is written by close()."""
        try:
            snapshot = copy.deepcopy(summary)
        except Exception:
            snapshot = dict(summary)
        with self._cv:
            self._summary_jobs.append(snapshot)
            self._cv.notify()

    def _write_summary_sync(self, summary: dict) -> bool:
        path = self.root / "summary.json"
        tmp = self.root / ".summary.json.tmp"
        try:
            tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2,
                                      default=str) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            return True
        except Exception as exc:
            self._note_io_error(f"summary: {exc}")
            return False

    def _note_io_error(self, message: str) -> None:
        self._io_errors += 1
        self._last_error = message

    # ----------------------------------------------------------------- writer
    def _open_event_file(self) -> None:
        try:
            self._fh = (self.root / "events.jsonl").open(
                "a", encoding="utf-8")
        except Exception as exc:
            self._fh = None
            self._note_io_error(f"open events.jsonl: {exc}")

    def _write_records(self, records: list[dict]) -> None:
        if not records:
            return
        if self.fault == "event_error":
            raise OSError("injected event writer failure")
        if self._fh is None:
            self._open_event_file()
        if self._fh is None:
            raise OSError("events.jsonl is not open")
        t0 = self._perf()
        lines = "".join(json.dumps(rec, ensure_ascii=False, default=str) + "\n"
                        for rec in records)
        with self._fh_lock:
            self._fh.write(lines)
            self._fh.flush()
        elapsed_ms = (self._perf() - t0) * 1000.0
        self._event_write_samples.append(elapsed_ms)
        with self._cv:
            self._events_written += len(records)
            for rec in records:
                seq = rec.get("event_seq")
                if isinstance(seq, int) and seq > self._last_written_event_seq:
                    self._last_written_event_seq = seq

    def _process_image(self, job: _ImageJob) -> None:
        t0 = self._perf()
        try:
            if self.slow_write_s:
                time.sleep(self.slow_write_s)
            if self.fault == "image_error":
                raise OSError("injected image writer failure")
            if job.overlay is not None:
                frame = _draw_overlay(job.img, job.overlay)
                with self._cv:
                    self._overlays_drawn += 1
            else:
                frame = job.img
            t_encode = self._perf()
            ok = _write_jpeg(job.abs_path, frame, self.quality)
            if not ok:
                raise OSError("JPEG encoder returned false")
            written = self._perf()
            write_ms = (written - t0) * 1000.0
            encode_ms = (written - t_encode) * 1000.0
            enqueue_to_written_ms = (written - job.enqueue_perf) * 1000.0
            with self._cv:
                self._images_saved += 1
                self._images_encoded += 1
                self._write_samples.append(enqueue_to_written_ms)
                self._image_write_samples.append(write_ms)
            try:
                size = job.abs_path.stat().st_size
            except OSError:
                size = None
            self._enqueue_event({
                "t": round(float(self._wallclock()), 4),
                "mono": round(float(self._clock()), 6),
                "event": "frame_written",
                "state": None,
                "data": {
                    "tag": job.tag,
                    "path": job.path,
                    "priority": job.priority,
                    "enqueue_mono": round(job.enqueued_mono, 6),
                    "capture_mono": round(job.capture_mono, 6),
                    "written_mono": round(float(self._clock()), 6),
                    "enqueue_to_written_ms": round(enqueue_to_written_ms, 3),
                    "write_ms": round(write_ms, 3),
                    "encode_ms": round(encode_ms, 3),
                    "bytes": size,
                },
            }, terminal=False)
        except Exception as exc:
            with self._cv:
                self._images_failed += 1
            self._note_io_error(f"image {job.path}: {exc}")
            self._enqueue_event({
                "t": round(float(self._wallclock()), 4),
                "mono": round(float(self._clock()), 6),
                "event": "io_error",
                "state": None,
                "data": {"stage": "image", "path": job.path, "tag": job.tag,
                         "priority": job.priority, "error": str(exc)},
            }, terminal=True)

    def _writer_loop(self) -> None:
        try:
            while True:
                events_batch: list[_Event] = []
                job: _ImageJob | None = None
                summary: dict | None = None
                with self._cv:
                    while (not self._events and not self._images
                           and not self._summary_jobs and not self._closing):
                        self._cv.wait(0.05)
                    if self._closing and not self._events and not self._images:
                        # A pending summary is handled before exiting.
                        if not self._summary_jobs:
                            break
                    if self._events:
                        events_batch = list(self._events)
                        self._events.clear()
                    if self._images:
                        # Terminal/release images (priority 0) are written
                        # before red frames, the ring and routine frames,
                        # even if they were enqueued later.  FIFO is kept
                        # inside each priority class.
                        best = min(range(len(self._images)),
                                   key=lambda i: (self._images[i].priority, i))
                        job = self._images[best]
                        del self._images[best]
                        self._image_bytes_queued -= job.nbytes
                    if self._summary_jobs:
                        summary = self._summary_jobs.pop()
                if events_batch:
                    try:
                        self._write_records([item.record for item in events_batch])
                    except Exception as exc:
                        self._note_io_error(f"events: {exc}")
                        self._writer_error = str(exc)
                        with self._cv:
                            # The batch is no longer in the queue; terminal
                            # records remain in the in-memory journal and are
                            # recovered by close().
                            self._events_dropped += len(events_batch)
                if summary is not None:
                    self._write_summary_sync(summary)
                if job is not None:
                    self._process_image(job)
        except Exception as exc:  # never let the writer take the session down
            self._writer_error = str(exc)
            self._note_io_error(f"writer loop: {exc}")

    # ----------------------------------------------------------------- status
    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            with self._cv:
                if (not self._events and not self._images
                        and not self._summary_jobs):
                    return True
            time.sleep(0.005)
        with self._cv:
            return not self._events and not self._images and not self._summary_jobs

    def stats(self) -> dict:
        with self._cv:
            write_samples = list(self._write_samples)
            image_write = list(self._image_write_samples)
            event_write = list(self._event_write_samples)
            drops = dict(self._image_drops_by_priority)
            reasons: list[str] = []
            if self._images_dropped:
                reasons.append("image_dropped")
            if self._images_failed:
                reasons.append("image_write_failed")
            if self._events_dropped:
                reasons.append("event_dropped")
            if self._critical_events_dropped:
                reasons.append("critical_event_dropped")
            if self._io_errors:
                reasons.append("io_error")
            if self._flush_timeout:
                reasons.append("flush_timeout")
            if not self._writer_started:
                reasons.append("writer_not_started")
            return {
                "schema": SCHEMA,
                "frames_enabled": self.frames_enabled,
                "writer_started": self._writer_started,
                "writer_alive": bool(self._thread and self._thread.is_alive()),
                "writer_error": self._writer_error,
                "event_queue": {
                    "capacity": self.event_capacity,
                    "peak": self._event_queue_peak,
                    "pressure_events": self._event_pressure_events,
                    "enqueued": self._events_enqueued,
                    "written": self._events_written,
                    "dropped": self._events_dropped,
                    "critical_evicted": self._critical_events_evicted,
                    "critical_dropped": self._critical_events_dropped,
                },
                "image_queue": {
                    "capacity_items": self.image_items,
                    "capacity_bytes": self.image_bytes,
                    "peak_items": self._image_queue_peak_items,
                    "peak_bytes": self._image_queue_peak_bytes,
                    "pressure_events": self._image_pressure_events,
                    "enqueued": self._images_enqueued,
                    "saved": self._images_saved,
                    "encoded": self._images_encoded,
                    "dropped": self._images_dropped,
                    "failed": self._images_failed,
                    "drops_by_priority": {str(k): v for k, v in sorted(drops.items())},
                    "dropped_samples": list(self._dropped_samples),
                },
                "ring": {
                    "stored": self._ring_frames_stored,
                    "dropped": self._ring_frames_dropped,
                    "peak_bytes": self._ring_peak_bytes,
                },
                "overlays_drawn": self._overlays_drawn,
                "enqueue_to_written_ms": _percentiles(write_samples),
                "image_write_ms": _percentiles(image_write),
                "event_write_ms": _percentiles(event_write),
                "io_errors": self._io_errors,
                "last_error": self._last_error,
                "flush_timeout": self._flush_timeout,
                "terminal_events_cached": len(self._terminal_cache),
                "terminal_events_recovered": self._terminal_events_recovered,
                "diagnostic_incomplete_reasons": reasons,
                "diagnostic_complete": not reasons,
            }

    # ------------------------------------------------------------------ close
    def _fallback_events(self) -> None:
        """Write unwritten terminal/queued records after the writer stopped.

        This is the last-resort journal for a disconnected writer.  It runs
        only in ``close()``, after the actuator has released its contact, so it
        cannot extend the touch deadline.
        """
        with self._cv:
            pending: dict[int, dict] = {}
            for item in self._events:
                seq = item.record.get("event_seq")
                if isinstance(seq, int):
                    pending[seq] = item.record
            for rec in self._terminal_cache:
                seq = rec.get("event_seq")
                if isinstance(seq, int) and seq > self._last_written_event_seq:
                    pending.setdefault(seq, rec)
        records = [pending[seq] for seq in sorted(pending)
                   if seq > self._last_written_event_seq]
        if not records:
            return
        try:
            if self._fh is None:
                self._open_event_file()
            if self._fh is None:
                return
            self._write_records(records)
            with self._cv:
                self._terminal_events_recovered = sum(
                    1 for rec in records if rec.get("event") in TERMINAL_EVENTS)
        except Exception as exc:
            self._note_io_error(f"fallback events: {exc}")

    def close(self, final_summary: dict | None = None,
              timeout_s: float = 2.0) -> dict:
        with self._cv:
            if self._closed:
                return self.stats()
            self._closing = True
            self._cv.notify_all()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(max(0.0, timeout_s))
            if self._thread.is_alive():
                self._flush_timeout = True
                with self._cv:
                    self._cv.notify_all()
        else:
            # No writer: drain the small event/terminal journal synchronously.
            self._fallback_events()

        if self._thread is not None and not self._thread.is_alive():
            self._fallback_events()

        # If no writer can drain them anymore, pending images are an explicit
        # diagnostic loss, not an invisible memory leak.
        if self._thread is None or not self._thread.is_alive():
            with self._cv:
                pending = list(self._images)
                self._images.clear()
                self._image_bytes_queued = 0
                for job in pending:
                    self._drop_image(job, "abandoned_at_close")
                self._ring_frames_dropped += len(self._ring)
                self._ring.clear()
                self._ring_bytes = 0

        stats = self.stats()
        if final_summary is not None:
            final_summary["frames_saved"] = int(self._images_saved)
            final_summary["frames_queued"] = int(self._images_enqueued)
            final_summary["diagnostics"] = stats
            final_summary["diagnostic_complete"] = stats["diagnostic_complete"]
        # One compact close marker in the event log (best effort, after release).
        close_event = {
            "t": round(float(self._wallclock()), 4),
            "mono": round(float(self._clock()), 6),
            "event": "recording_summary",
            "state": None,
            "data": {k: stats[k] for k in (
                "frames_enabled", "diagnostic_complete",
                "diagnostic_incomplete_reasons", "io_errors")},
        }
        try:
            self._write_records([close_event])
        except Exception:
            pass
        if final_summary is not None:
            self._write_summary_sync(final_summary)
        with self._fh_lock:
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None
        with self._cv:
            self._closed = True
        return self.stats()

    # ------------------------------------------------------------------ misc
    @property
    def saved_frames(self) -> int:
        with self._cv:
            return int(self._images_saved)

    @property
    def diagnostics(self) -> dict:
        return self.stats()


class AsyncConsole:
    """Bounded console writer used by default by :class:`SemiAutoFisher`.

    ``print`` can block on a pipe/terminal; that must not happen between a
    detection and its touch decision.  Messages are queued and printed by a
    daemon thread.  If the queue is full the oldest message is dropped and the
    drop count is reported with the session diagnostics.
    """

    def __init__(self, *, capacity: int = 256, stream=None) -> None:
        self._capacity = max(1, int(capacity))
        self._stream = stream
        self._q: collections.deque[str] = collections.deque()
        self._cv = threading.Condition()
        self._closing = False
        self.dropped = 0
        self.printed = 0
        self._thread = threading.Thread(target=self._loop, name="petit-console",
                                        daemon=True)
        self._thread.start()

    def __call__(self, message: str) -> None:
        with self._cv:
            if len(self._q) >= self._capacity:
                self._q.popleft()
                self.dropped += 1
            self._q.append(str(message))
            self._cv.notify()

    def _loop(self) -> None:
        import sys
        stream = self._stream or sys.stdout
        while True:
            with self._cv:
                while not self._q and not self._closing:
                    self._cv.wait(0.1)
                if not self._q and self._closing:
                    return
                message = self._q.popleft()
            try:
                print(message, file=stream, flush=True)
                self.printed += 1
            except Exception:
                pass

    def close(self, timeout: float = 1.0) -> None:
        with self._cv:
            self._closing = True
            self._cv.notify_all()
        if self._thread is not threading.current_thread():
            self._thread.join(max(0.0, timeout))

    def stats(self) -> dict:
        return {"capacity": self._capacity, "printed": self.printed,
                "dropped": self.dropped}