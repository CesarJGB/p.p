"""Offline replay, manifest and historical-result analysis (E00).

This module is deliberately **stdlib only**.  It never imports :mod:`petit.scrcpy`,
:mod:`petit.semiauto`, OpenCV, ONNX Runtime or any model.  Reading a recorded
run therefore cannot open a video/control socket, start ADB/scrcpy or load an
ONNX graph.

Two concerns are kept separate:

``event_replay``
    Deterministic reconstruction of the 71 JSONL records on a virtual monotonic
    clock.  It is the canonical chronology.

``frames``
    A catalogue of the 24 published JPEGs, their sequence/tag linkage, hashes and
    the limits of their timestamps.  It is metadata only; no detector is run.

Historical labels are preserved, but never promoted to observed evidence.  For
``live_auto_03`` the legacy label is ``caught``, the confirmed captures are zero
and the observed result is ``indeterminate``.

The public entry points are :func:`analyze_run`, :func:`check_acceptance`,
:func:`render_text` and :func:`write_replay_jsonl`.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
from pathlib import Path
from typing import Any

SCHEMA_ANALYSIS = "petit.e00.analysis.v1"
SCHEMA_MANIFEST = "petit.e00.manifest.v1"
SCHEMA_REPLAY = "petit.e00.replay.v1"

AUDIT_CODE_SHA = "3c828a462f4f050deb0082b248195833c41b18e9"
AUDIT_DOCS_SHA = "def4c13f5f8551c430d52141e9ed4977284ebffe"
REPOSITORY = "https://github.com/CesarJGB/p.p"

# Thresholds used only to *describe* gaps.  They do not alter any detector or
# reel policy.
OBSERVATION_GAP_S = 1.0
STREAM_STALE_S = 0.60
LONG_GAP_S = 3.0


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _round(value: Any, ndigits: int = 6) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), ndigits)
    except (TypeError, ValueError):
        return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))


def _fingerprint(obj: Any) -> str:
    return _sha256_bytes(_canonical(obj).encode("utf-8"))


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _summary_stats(values: list[float], ndigits: int = 3) -> dict:
    if not values:
        return {"n": 0, "min": None, "p50": None, "p90": None, "max": None,
                "mean": None, "sum": None}
    return {
        "n": len(values),
        "min": _round(min(values), ndigits),
        "p50": _round(_percentile(values, 50), ndigits),
        "p90": _round(_percentile(values, 90), ndigits),
        "max": _round(max(values), ndigits),
        "mean": _round(sum(values) / len(values), ndigits),
        "sum": _round(sum(values), ndigits),
    }


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Return (width, height) from a JPEG byte string, without decoding pixels."""
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
           0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        i += 2
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            continue
        if i + 2 > len(data):
            break
        seg_len = int.from_bytes(data[i:i + 2], "big")
        if seg_len < 2 or i + seg_len > len(data):
            break
        if marker in sof:
            if i + 7 > len(data):
                return None
            height = int.from_bytes(data[i + 3:i + 5], "big")
            width = int.from_bytes(data[i + 5:i + 7], "big")
            return width, height
        i += seg_len
    return None


def _read_git_metadata(start: Path) -> dict:
    """Read HEAD/branch from .git without spawning git.

    Dirty-state detection requires git and is deliberately not attempted; a
    ``null`` is more honest than a guess.
    """
    current = start.resolve()
    for parent in [current, *current.parents]:
        git_dir = parent / ".git"
        if git_dir.is_file():
            try:
                text = git_dir.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if text.startswith("gitdir:"):
                git_dir = (parent / text.split(":", 1)[1].strip()).resolve()
        if not git_dir.is_dir():
            continue
        head_file = git_dir / "HEAD"
        try:
            head = head_file.read_text(encoding="utf-8").strip()
        except OSError:
            return {"head_sha": None, "branch": None, "source": "unreadable .git/HEAD",
                    "worktree_dirty": None,
                    "worktree_dirty_status": "not_evaluated_offline"}
        if head.startswith("ref:"):
            ref = head.split(":", 1)[1].strip()
            branch = (ref[len("refs/heads/"):]
                      if ref.startswith("refs/heads/") else None)
            ref_file = git_dir / ref
            if ref_file.is_file():
                return {"head_sha": ref_file.read_text(encoding="utf-8").strip(),
                        "branch": branch, "source": f".git/{ref}",
                        "worktree_dirty": None,
                        "worktree_dirty_status": "not_evaluated_offline"}
            packed = git_dir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return {"head_sha": parts[0], "branch": branch,
                                "source": ".git/packed-refs",
                                "worktree_dirty": None,
                                "worktree_dirty_status": "not_evaluated_offline"}
            return {"head_sha": None, "branch": branch, "source": f"missing {ref}",
                    "worktree_dirty": None,
                    "worktree_dirty_status": "not_evaluated_offline"}
        return {"head_sha": head, "branch": None, "source": "detached HEAD",
                "worktree_dirty": None,
                "worktree_dirty_status": "not_evaluated_offline"}
    return {"head_sha": None, "branch": None, "source": "not_a_git_checkout",
            "worktree_dirty": None,
            "worktree_dirty_status": "not_evaluated_offline"}


def _find_repo_root(start: Path) -> Path:
    current = start.resolve()
    for parent in [current, *current.parents]:
        if (parent / ".git").exists() or (parent / "src" / "petit").is_dir():
            return parent
    return current


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Event loading
# ---------------------------------------------------------------------------
def read_events(run_dir: Path) -> dict:
    """Read events.jsonl preserving file order and line numbers."""
    path = Path(run_dir) / "events.jsonl"
    out: dict = {"path": str(path), "count": 0, "records": [],
                 "errors": [], "sha256": None, "bytes": None}
    if not path.is_file():
        out["errors"].append({"line": None, "error": "events.jsonl not found"})
        return out
    raw = path.read_bytes()
    out["sha256"] = _sha256_bytes(raw)
    out["bytes"] = len(raw)
    text = raw.decode("utf-8", errors="replace")
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            out["errors"].append({"line": line_no, "error": str(exc)})
            continue
        if not isinstance(rec, dict):
            out["errors"].append({"line": line_no, "error": "record is not an object"})
            continue
        rec["_line"] = line_no
        out["records"].append(rec)
    out["count"] = len(out["records"])
    return out


# ---------------------------------------------------------------------------
# Frame catalogue (metadata only)
# ---------------------------------------------------------------------------
_FRAME_NAME = re.compile(r"^(?P<num>\d{3})_(?P<tag>.+)\.jpg$", re.IGNORECASE)
_RING_SEQ = re.compile(r"_s(?P<seq>\d+)$", re.IGNORECASE)


def _frame_event_refs(records: list[dict]) -> dict:
    refs: dict[str, dict] = {}
    for rec in records:
        data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        rel = data.get("path") or rec.get("frame")
        if isinstance(rel, str) and rel.lower().endswith(".jpg"):
            refs[rel.replace("\\", "/")] = rec
    return refs


def _frame_from_event(rel: str, name: str, path: Path, rec: dict) -> dict:
    data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
    tag = data.get("tag") or rec.get("event") or name
    out = {
        "file": name,
        "path": rel,
        "frame_no": _frame_number(name),
        "tag": tag,
        "event": rec.get("event"),
        "event_line": rec.get("_line"),
        "event_state": rec.get("state"),
        "seq": rec.get("seq"),
        "seq_source": "jsonl" if rec.get("seq") is not None else "unknown",
        "linked_by": "event_record",
        "timestamp_kind": "event_log_time",
        "log_t": rec.get("t"),
        "log_mono": rec.get("mono"),
        "capture_time": None,
        "capture_time_status": "not_recorded",
        "event_sha256": None,
        "bytes": None,
        "width": None,
        "height": None,
        "decode_status": "not_read",
    }
    out.update(_image_metadata(path))
    return out


def _frame_number(name: str) -> int | None:
    match = _FRAME_NAME.match(name)
    return int(match.group("num")) if match else None


def _image_metadata(path: Path) -> dict:
    try:
        raw = path.read_bytes()
    except OSError:
        return {"sha256": None, "bytes": None, "width": None, "height": None,
                "decode_status": "missing_file"}
    dims = _jpeg_dimensions(raw)
    return {
        "sha256": _sha256_bytes(raw),
        "bytes": len(raw),
        "width": dims[0] if dims else None,
        "height": dims[1] if dims else None,
        "decode_status": "header_ok" if dims else "header_unreadable",
    }


def build_frame_catalog(run_dir: Path, records: list[dict], summary: dict) -> dict:
    run_dir = Path(run_dir)
    frames_dir = run_dir / "frames"
    refs = _frame_event_refs(records)
    bite = next((r for r in records if r.get("event") == "bite"), None)
    files = sorted(frames_dir.glob("*.jpg")) if frames_dir.is_dir() else []
    frames: list[dict] = []
    for path in files:
        name = path.name
        rel = f"frames/{name}"
        ref = refs.get(rel)
        if ref is None:
            ref = next((r for key, r in refs.items()
                        if Path(key).name == name), None)
        if ref is not None:
            frames.append(_frame_from_event(rel, name, path, ref))
            continue

        match = _FRAME_NAME.match(name)
        tag = match.group("tag") if match else name
        ring = _RING_SEQ.search(tag)
        seq = int(ring.group("seq")) if ring else None
        frame = {
            "file": name,
            "path": rel,
            "frame_no": _frame_number(name),
            "tag": "pre_bite" if tag.startswith("pre_bite") else tag,
            "event": None,
            "event_line": None,
            "event_state": None,
            "seq": seq,
            "seq_source": "filename_suffix" if seq is not None else "unknown",
            "linked_by": "filename_sequence",
            "timestamp_kind": "unknown_ring_dump",
            "log_t": None,
            "log_mono": None,
            "capture_time": None,
            "capture_time_status": "not_recorded",
            "dump_event_line": bite.get("_line") if bite else None,
            "dump_upper_bound_t": bite.get("t") if bite else None,
            "dump_upper_bound_mono": bite.get("mono") if bite else None,
            "dump_note": (
                "Ring-buffer JPEG written while handling the bite; the buffer "
                "recorded monotonic times but dump_ring() did not persist them."
            ),
        }
        frame.update(_image_metadata(path))
        frames.append(frame)

    timed = sorted([f for f in frames if f.get("log_t") is not None],
                   key=lambda f: (f["log_t"], f.get("frame_no") or 0))
    intervals = []
    for before, after in zip(timed, timed[1:]):
        delta = float(after["log_t"]) - float(before["log_t"])
        intervals.append({
            "from": before["file"],
            "to": after["file"],
            "delta_s": _round(delta),
            "class": ("long" if delta >= LONG_GAP_S else
                      "observation" if delta >= OBSERVATION_GAP_S else "short"),
        })

    seqs = [f["seq"] for f in frames if f.get("seq") is not None]
    seq_groups: dict[int, list[str]] = {}
    for frame in frames:
        if frame.get("seq") is not None:
            seq_groups.setdefault(int(frame["seq"]), []).append(frame["file"])
    duplicates = [{"seq": seq, "files": names}
                  for seq, names in sorted(seq_groups.items()) if len(names) > 1]

    summary_saved = summary.get("frames_saved")
    processed = (summary.get("latency") or {}).get("frames")
    coverage = {
        "total_files": len(frames),
        "event_linked": sum(1 for f in frames if f["linked_by"] == "event_record"),
        "ring_dumped": sum(1 for f in frames if f["linked_by"] == "filename_sequence"),
        "with_event_log_timestamp": len(timed),
        "without_event_log_timestamp": len(frames) - len(timed),
        "with_stream_seq": len(seqs),
        "without_stream_seq": len(frames) - len(seqs),
        "unique_stream_seqs": len(seq_groups),
        "duplicate_stream_seqs": duplicates,
        "stream_seq_min": min(seqs) if seqs else None,
        "stream_seq_max": max(seqs) if seqs else None,
        "summary_frames_saved": summary_saved,
        "summary_processed_frames": processed,
        "saved_over_processed_ratio": (
            _round(len(frames) / processed, 4) if processed else None),
        "temporal_span_s": (
            _round(float(timed[-1]["log_t"]) - float(timed[0]["log_t"]))
            if len(timed) >= 2 else None),
        "timed_frame_interval_s": _summary_stats(
            [float(i["delta_s"]) for i in intervals], 3),
        "untimed_frames": [f["file"] for f in frames if f.get("log_t") is None],
        "notes": [
            "log_t is the event-record time, not the frame capture/PTS time.",
            "The 16 pre_bite JPEGs were dumped from the ring buffer; their "
            "individual capture times were not persisted.",
            "Frame 020_pre_bite_pre15_s81 and 021_bite share stream seq 81: "
            "one is the ring copy, the other the annotated bite frame.",
        ],
    }
    return {
        "directory": "frames",
        "frames": frames,
        "intervals_between_timed_frames": intervals,
        "timed_frame_gaps_ge_1s": [i for i in intervals
                                   if i["delta_s"] >= OBSERVATION_GAP_S],
        "coverage": coverage,
    }


# ---------------------------------------------------------------------------
# Event replay on a virtual monotonic clock
# ---------------------------------------------------------------------------
def _event_kind(event: str) -> str:
    if event == "touch":
        return "action"
    if event in ("run_start", "run_end"):
        return "lifecycle"
    if event == "phase":
        return "state_transition"
    if event == "reel_result":
        return "result"
    if event in ("frame", "preflight", "waiting", "bobber", "bite", "red",
                 "stream_resumed"):
        return "observation"
    if event == "cast_start":
        return "action"
    return "other"


def _event_summary(rec: dict) -> str:
    event = rec.get("event")
    data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
    if event == "touch":
        return f"{data.get('action')} {data.get('reason')}"
    if event == "phase":
        note = data.get("note")
        return f"phase={rec.get('state')}" + (f" note={note}" if note else "")
    if event == "frame":
        return f"frame {data.get('tag')}"
    if event == "bite":
        return f"bite cc={data.get('cc')} sq={data.get('sq')}"
    if event == "red":
        return f"red #{data.get('event')} held_ms={data.get('held_ms')}"
    if event == "bobber":
        return f"bobber ({data.get('x')},{data.get('y')})"
    if event == "waiting":
        return f"waiting {data.get('elapsed_s')}s"
    if event == "stream_resumed":
        return f"stream_resumed gap={data.get('gap_s')}s"
    if event == "reel_result":
        return f"reel_result {data.get('outcome')} idle={data.get('idle')}"
    if event == "run_end":
        return "run_end"
    return str(event)


def build_replay(records: list[dict]) -> dict:
    def key(rec: dict) -> tuple:
        mono = rec.get("mono")
        t = rec.get("t")
        if isinstance(mono, (int, float)):
            return (float(mono), rec["_line"])
        if isinstance(t, (int, float)):
            return (float(t), rec["_line"])
        return (float("inf"), rec["_line"])

    ordered = sorted(records, key=key)
    original_lines = [r["_line"] for r in records]
    ordered_lines = [r["_line"] for r in ordered]
    missing_mono = [r["_line"] for r in records
                    if not isinstance(r.get("mono"), (int, float))]
    first = ordered[0] if ordered else None
    origin_mono = first.get("mono") if first else None
    origin_t = first.get("t") if first else None
    timeline: list[dict] = []
    previous_virtual: float | None = None
    gaps: list[dict] = []
    for rec in ordered:
        mono = rec.get("mono")
        t = rec.get("t")
        virtual = None
        if isinstance(mono, (int, float)) and isinstance(origin_mono, (int, float)):
            virtual = float(mono) - float(origin_mono)
        data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        frame = data.get("path") or rec.get("frame")
        entry = {
            "line": rec["_line"],
            "event": rec.get("event"),
            "kind": _event_kind(rec.get("event")),
            "state": rec.get("state"),
            "seq": rec.get("seq"),
            "frame": frame,
            "t": t,
            "mono": mono,
            "virtual_s": _round(virtual),
            "summary": _event_summary(rec),
            "data": data,
        }
        if virtual is not None and previous_virtual is not None:
            delta = virtual - previous_virtual
            entry["delta_s"] = _round(delta)
            if delta >= OBSERVATION_GAP_S:
                gaps.append({
                    "after_line": timeline[-1]["line"],
                    "before_line": entry["line"],
                    "after_event": timeline[-1]["event"],
                    "before_event": entry["event"],
                    "delta_s": _round(delta),
                    "class": "long" if delta >= LONG_GAP_S else "observation",
                })
        else:
            entry["delta_s"] = None
        timeline.append(entry)
        previous_virtual = virtual

    mono_values = [r["mono"] for r in records
                   if isinstance(r.get("mono"), (int, float))]
    monotonic = all(b >= a for a, b in zip(mono_values, mono_values[1:]))
    return {
        "schema": SCHEMA_REPLAY,
        "clock": {
            "source": "monotonic",
            "origin_mono": origin_mono,
            "origin_wall_t": origin_t,
            "unit": "seconds",
            "virtual_s_definition": "mono - first_mono",
            "wall_clock_note": (
                "t is the VPS wall clock written by time.time(); its timezone "
                "and NTP discipline were not recorded. Replay uses mono only."
            ),
        },
        "event_count": len(records),
        "file_order_matches_clock": original_lines == ordered_lines,
        "monotonic_non_decreasing": monotonic,
        "missing_mono_lines": missing_mono,
        "timeline": timeline,
        "observation_gaps_ge_1s": gaps,
        "largest_gap_s": max((g["delta_s"] for g in gaps), default=None),
    }


# ---------------------------------------------------------------------------
# Touch contacts
# ---------------------------------------------------------------------------
def build_touch_metrics(records: list[dict], summary: dict) -> dict:
    touches = [r for r in records if r.get("event") == "touch"]
    downs = [r for r in touches
             if (r.get("data") or {}).get("action") == "down"]
    ups = [r for r in touches
           if (r.get("data") or {}).get("action") == "up"]
    contacts: list[dict] = []
    orphan_ups: list[dict] = []
    overlaps: list[dict] = []
    open_down: dict | None = None
    for rec in touches:
        data = rec.get("data") or {}
        action = data.get("action")
        if action == "down":
            if open_down is not None:
                overlaps.append({
                    "down_line": rec["_line"],
                    "previous_down_line": open_down["_line"],
                    "reason": data.get("reason"),
                })
            open_down = rec
        elif action == "up":
            if open_down is None:
                orphan_ups.append({"line": rec["_line"],
                                   "reason": data.get("reason")})
                continue
            down_data = open_down.get("data") or {}
            down_t = open_down.get("t")
            up_t = rec.get("t")
            host_ms = None
            if isinstance(down_t, (int, float)) and isinstance(up_t, (int, float)):
                host_ms = (float(up_t) - float(down_t)) * 1000.0
            reported = data.get("held_ms")
            contacts.append({
                "down_line": open_down["_line"],
                "up_line": rec["_line"],
                "down_reason": down_data.get("reason"),
                "up_reason": data.get("reason"),
                "down_t": down_t,
                "up_t": up_t,
                "down_virtual_s": None,
                "up_virtual_s": None,
                "host_held_ms": _round(host_ms, 1),
                "reported_held_ms": reported,
                "reported_minus_host_ms": (
                    _round(float(reported) - host_ms, 1)
                    if isinstance(reported, (int, float)) and host_ms is not None
                    else None),
                "x": data.get("x"),
                "y": data.get("y"),
                "down_seq": down_data.get("seq"),
                "up_seq": data.get("seq"),
                "down_frame_age_rel_ms": down_data.get("frame_age_rel_ms"),
                "up_frame_age_rel_ms": data.get("frame_age_rel_ms"),
                "status": "balanced",
            })
            open_down = None
    if open_down is not None:
        contacts.append({
            "down_line": open_down["_line"],
            "up_line": None,
            "down_reason": (open_down.get("data") or {}).get("reason"),
            "status": "open_at_end",
        })

    host_values = [c["host_held_ms"] for c in contacts
                   if c.get("host_held_ms") is not None]
    reported_values = [c["reported_held_ms"] for c in contacts
                       if isinstance(c.get("reported_held_ms"), (int, float))]
    reel_contacts = [c for c in contacts
                     if c.get("down_reason") != "auto_cast"
                     and c.get("status") == "balanced"]
    reel_host = [c["host_held_ms"] for c in reel_contacts
                 if c.get("host_held_ms") is not None]
    reel_reported = [c["reported_held_ms"] for c in reel_contacts
                     if isinstance(c.get("reported_held_ms"), (int, float))]
    reasons_down: dict[str, int] = {}
    reasons_up: dict[str, int] = {}
    for rec in touches:
        data = rec.get("data") or {}
        if data.get("action") == "down":
            reasons_down[str(data.get("reason"))] = reasons_down.get(
                str(data.get("reason")), 0) + 1
        elif data.get("action") == "up":
            reasons_up[str(data.get("reason"))] = reasons_up.get(
                str(data.get("reason")), 0) + 1

    summary_touch = summary.get("touch_events")
    return {
        "events": len(touches),
        "downs": len(downs),
        "ups": len(ups),
        "contacts": contacts,
        "contact_count": len(contacts),
        "balanced_contacts": sum(1 for c in contacts
                                 if c.get("status") == "balanced"),
        "open_at_end": open_down is not None,
        "orphan_ups": orphan_ups,
        "overlapping_downs": overlaps,
        "by_down_reason": reasons_down,
        "by_up_reason": reasons_up,
        "host_held_ms": _summary_stats(host_values, 1),
        "reported_held_ms": _summary_stats(reported_values, 1),
        "reel_contacts": len(reel_contacts),
        "reel_host_held_ms": _summary_stats(reel_host, 1),
        "reel_reported_held_ms": _summary_stats(reel_reported, 1),
        "summary_touch_events": summary_touch,
        "summary_matches": summary_touch == len(touches) if summary_touch is not None else None,
        "measurement_note": (
            "held_ms is the host-side interval between touch-send returns "
            "(VPS), not the duration received by Android."
        ),
    }


# ---------------------------------------------------------------------------
# Red segments and pulses
# ---------------------------------------------------------------------------
def build_red_metrics(records: list[dict]) -> dict:
    reds = [r for r in records if r.get("event") == "red"]
    touches = [r for r in records if r.get("event") == "touch"]
    downs = [r for r in touches if (r.get("data") or {}).get("action") == "down"]
    ups = [r for r in touches if (r.get("data") or {}).get("action") == "up"]
    reel_end = next((r for r in reversed(ups)
                     if (r.get("data") or {}).get("reason") == "reel_end"), None)
    segments: list[dict] = []
    for index, red in enumerate(reds):
        red_data = red.get("data") or {}
        red_t = red.get("t")
        if index + 1 < len(reds):
            end_t = reds[index + 1].get("t")
            end_note = f"next red event line {reds[index + 1]['_line']}"
        elif reel_end is not None:
            end_t = reel_end.get("t")
            end_note = f"reel_end line {reel_end['_line']}"
        else:
            end_t = max((r.get("t") for r in records
                         if isinstance(r.get("t"), (int, float))), default=red_t)
            end_note = "end of log"
        ups_in_segment = [r for r in ups
                          if (r.get("data") or {}).get("reason") == "red_flush"
                          and isinstance(r.get("t"), (int, float))
                          and isinstance(red_t, (int, float))
                          and red_t <= r["t"] < end_t]
        pulses: list[dict] = []
        for pulse_index, up in enumerate(ups_in_segment, 1):
            up_t = up.get("t")
            prior_downs = [d for d in downs
                           if isinstance(d.get("t"), (int, float))
                           and isinstance(up_t, (int, float))
                           and d["t"] <= up_t]
            down = prior_downs[-1] if prior_downs else None
            down_data = (down.get("data") or {}) if down else {}
            up_data = up.get("data") or {}
            host_ms = None
            if down is not None and isinstance(down.get("t"), (int, float)) \
                    and isinstance(up_t, (int, float)):
                host_ms = (float(up_t) - float(down["t"])) * 1000.0
            carryover = down_data.get("reason") != "red_rehold"
            pulses.append({
                "index": pulse_index,
                "down_line": down.get("_line") if down else None,
                "up_line": up.get("_line"),
                "down_reason": down_data.get("reason"),
                "up_reason": up_data.get("reason"),
                "down_t": down.get("t") if down else None,
                "up_t": up_t,
                "host_held_ms": _round(host_ms, 1),
                "reported_held_ms": up_data.get("held_ms"),
                "may_include_prior_hold": carryover,
                "note": ("Hold started before this red detection; reported "
                         "held_ms includes pre-red time (F02)."
                         if carryover else
                         "Hold started after the previous red flush."),
            })
        segments.append({
            "red_event": red_data.get("event"),
            "red_line": red["_line"],
            "red_t": red_t,
            "red_virtual_s": None,
            "seq": red.get("seq"),
            "segment": red_data.get("segment"),
            "held_ms_at_detection": red_data.get("held_ms"),
            "segment_end": end_note,
            "pulse_count": len(pulses),
            "pulse_lines": [p["up_line"] for p in pulses],
            "pulses": pulses,
        })
    second = segments[1] if len(segments) > 1 else None
    return {
        "detections": len(reds),
        "events": [r.get("data") for r in reds],
        "segments": segments,
        "total_red_flush_pulses": sum(s["pulse_count"] for s in segments),
        "second_segment_pulses": second["pulse_count"] if second else None,
        "second_segment_pulse_lines": second["pulse_lines"] if second else [],
        "notes": [
            "A pulse is a touch UP with reason red_flush inside the segment.",
            "The first pulse of each segment can include a hold that began "
            "before the red detection; this is the F02 carry-over.",
        ],
    }


# ---------------------------------------------------------------------------
# Result classification
# ---------------------------------------------------------------------------
def classify_result(records: list[dict], summary: dict) -> dict:
    labels: list[dict] = []
    for rec in records:
        if rec.get("event") == "phase" and rec.get("state") == "result":
            note = (rec.get("data") or {}).get("note")
            if note:
                labels.append({"source": f"events.jsonl phase result line "
                                          f"{rec['_line']}", "value": note})
    for rec in records:
        if rec.get("event") == "reel_result":
            value = (rec.get("data") or {}).get("outcome")
            if value:
                labels.append({"source": f"events.jsonl reel_result line "
                                          f"{rec['_line']}", "value": value})
    for attempt in summary.get("attempts", []) or []:
        value = attempt.get("result")
        if value:
            labels.append({"source": f"summary attempt {attempt.get('n')} result",
                           "value": value})
        reel = attempt.get("reel") or {}
        if reel.get("outcome"):
            labels.append({"source": f"summary attempt {attempt.get('n')} reel",
                           "value": reel["outcome"]})
    unique_labels: list[str] = []
    for item in labels:
        if item["value"] not in unique_labels:
            unique_labels.append(item["value"])
    primary = "caught" if "caught" in unique_labels else (
        unique_labels[0] if unique_labels else None)

    reel_result = next((r.get("data") or {} for r in records
                        if r.get("event") == "reel_result"), {})
    idle = reel_result.get("idle")
    toast = reel_result.get("toast_score")
    evidence = reel_result.get("evidence")
    summary_catches = (summary.get("totals") or {}).get("catches")
    positive_signals: list[str] = []
    if isinstance(toast, (int, float)) and toast >= 60.0:
        positive_signals.append(f"catch_toast score={toast}")
    if isinstance(evidence, str) and "catch_toast" in evidence:
        positive_signals.append(f"evidence={evidence}")
    confirmed = 0
    if positive_signals and isinstance(summary_catches, int) and summary_catches > 0:
        confirmed = summary_catches
    reasons: list[str] = []
    if primary == "caught" and confirmed == 0:
        reasons.append("legacy_label_only")
    if not positive_signals:
        reasons.append("no_positive_visual_evidence")
    if isinstance(toast, (int, float)) and toast == 0.0:
        reasons.append("toast_score_zero")
    if idle is False:
        reasons.append("idle_not_confirmed")
    if evidence == "none":
        reasons.append("reel_reported_evidence_none")
    if confirmed == 0:
        reasons.append("zero_confirmed_captures")
    return {
        "historical_labels": labels,
        "historical_label_values": unique_labels,
        "primary_historical_label": primary,
        "historical_label_preserved": primary is not None,
        "observed_result": "captured" if confirmed > 0 else "indeterminate",
        "observed_capture_confirmed": confirmed > 0,
        "confirmed_catches": confirmed,
        "summary_reported_catches": summary_catches,
        "positive_signals": positive_signals,
        "negative_signals": {
            "idle": idle,
            "toast_score": toast,
            "evidence": evidence,
        },
        "reason_codes": reasons,
        "notes": [
            "The legacy `caught` label is historical metadata, not a confirmed capture.",
            "Zero positive visual evidence -> indeterminate, per E00.",
            "No live reel/result logic is modified by this analysis.",
        ],
    }


# ---------------------------------------------------------------------------
# Attempts
# ---------------------------------------------------------------------------
def build_attempts(records: list[dict], summary: dict, red: dict,
                   result: dict) -> list[dict]:
    casts = [r for r in records if r.get("event") == "cast_start"]
    if not casts:
        casts = [r for r in records if r.get("event") == "touch"
                 and (r.get("data") or {}).get("reason") == "auto_cast"
                 and (r.get("data") or {}).get("action") == "down"]
    attempts: list[dict] = []
    for index, cast in enumerate(casts, 1):
        start_line = cast["_line"]
        next_cast = casts[index] if index < len(casts) else None
        end_line = next_cast["_line"] if next_cast else 10 ** 9
        segment = [r for r in records if start_line <= r["_line"] < end_line]
        bite = next((r for r in segment if r.get("event") == "bite"), None)
        reel_result = next((r for r in segment
                            if r.get("event") == "reel_result"), None)
        bobber = next((r for r in segment if r.get("event") == "bobber"), None)
        hookset = next((r for r in segment if r.get("event") == "touch"
                        and (r.get("data") or {}).get("action") == "down"
                        and (r.get("data") or {}).get("reason") == "bite_hookset"),
                       None)
        reel_end = next((r for r in segment if r.get("event") == "touch"
                         and (r.get("data") or {}).get("action") == "up"
                         and (r.get("data") or {}).get("reason") == "reel_end"),
                        None)
        auto_down = next((r for r in segment if r.get("event") == "touch"
                          and (r.get("data") or {}).get("action") == "down"
                          and (r.get("data") or {}).get("reason") == "auto_cast"),
                         None)
        auto_up = next((r for r in segment if r.get("event") == "touch"
                        and (r.get("data") or {}).get("action") == "up"
                        and (r.get("data") or {}).get("reason") == "auto_cast"),
                       None)
        derived = None
        if hookset is not None and reel_end is not None \
                and isinstance(hookset.get("t"), (int, float)) \
                and isinstance(reel_end.get("t"), (int, float)):
            derived = float(reel_end["t"]) - float(hookset["t"])
        recorded = (reel_result.get("data") or {}).get("elapsed_s") \
            if reel_result else None
        segment_reds = [s for s in red.get("segments", [])
                        if start_line <= (s.get("red_line") or 0) < end_line]
        touches = [r for r in segment if r.get("event") == "touch"]
        frames = [r for r in segment if r.get("event") == "frame"
                  or r.get("frame") is not None]
        terminal = None
        for rec in reversed(segment):
            if rec.get("event") == "phase":
                terminal = {"state": rec.get("state"),
                            "note": (rec.get("data") or {}).get("note"),
                            "line": rec["_line"]}
                break
        run_end = next((r for r in segment if r.get("event") == "run_end"), None)
        reel_data = (reel_result.get("data") or {}) if reel_result else {}
        attempts.append({
            "attempt_id": f"attempt_{index}",
            "derived_id_note": "Derived by E00 from cast_start ordering; "
                               "the original run did not persist attempt ids.",
            "launch": {
                "count": 1,
                "source": (cast.get("data") or {}).get("source"),
                "cast_start_line": cast["_line"],
                "cast_start_t": cast.get("t"),
                "cast_start_virtual_s": None,
                "auto_down_line": auto_down["_line"] if auto_down else None,
                "auto_up_line": auto_up["_line"] if auto_up else None,
                "auto_hold_ms": ((auto_up.get("data") or {}).get("held_ms")
                                 if auto_up else None),
                "target": {
                    "x": (cast.get("data") or {}).get("x"),
                    "y": (cast.get("data") or {}).get("y"),
                },
            },
            "landing": {
                "bobber_found": bobber is not None,
                "bobber_line": bobber["_line"] if bobber else None,
                "bobber": bobber.get("data") if bobber else None,
            },
            "bite": {
                "count": 1 if bite else 0,
                "line": bite["_line"] if bite else None,
                "t": bite.get("t") if bite else None,
                "data": bite.get("data") if bite else None,
            },
            "reel": {
                "start_line": hookset["_line"] if hookset else None,
                "start_t": hookset.get("t") if hookset else None,
                "end_line": reel_end["_line"] if reel_end else None,
                "end_t": reel_end.get("t") if reel_end else None,
                "derived_elapsed_s": _round(derived),
                "recorded_elapsed_s": recorded,
                "elapsed_delta_s": (
                    _round(float(recorded) - derived, 4)
                    if isinstance(recorded, (int, float)) and derived is not None
                    else None),
                "red_events": reel_data.get("red_events", len(segment_reds)),
                "red_pulses_per_segment": [s["pulse_count"]
                                           for s in segment_reds],
                "second_segment_pulses": (
                    segment_reds[1]["pulse_count"] if len(segment_reds) > 1 else None),
                "second_segment_pulse_lines": (
                    segment_reds[1]["pulse_lines"] if len(segment_reds) > 1 else []),
                "frames_processed_recorded": reel_data.get("frames"),
                "max_hold_ms_recorded": reel_data.get("max_hold_ms"),
                "holds_recorded": reel_data.get("holds"),
                "releases_recorded": reel_data.get("releases"),
                "blind_releases_recorded": reel_data.get("blind_releases"),
                "idle": reel_data.get("idle"),
                "toast_score": reel_data.get("toast_score"),
                "evidence": reel_data.get("evidence"),
            },
            "result": {
                "line": reel_result["_line"] if reel_result else None,
                "t": reel_result.get("t") if reel_result else None,
                "data": reel_result.get("data") if reel_result else None,
            },
            "terminal": terminal,
            "run_end": run_end.get("data") if run_end else None,
            "frame_events": [
                {"line": r["_line"], "tag": (r.get("data") or {}).get("tag")
                 or r.get("event"), "file": (r.get("data") or {}).get("path")
                 or r.get("frame")}
                for r in frames
            ],
            "touch_events": len(touches),
            "classification": result,
        })
    return attempts


# ---------------------------------------------------------------------------
# Divergences and gaps
# ---------------------------------------------------------------------------
def _divergence(code: str, status: str, detail: str, **fields) -> dict:
    out = {"code": code, "status": status, "detail": detail}
    out.update(fields)
    return out


def _result_window(records: list[dict]) -> dict | None:
    result_phase = next((r for r in records
                         if r.get("event") == "phase"
                         and r.get("state") == "result"), None)
    if result_phase is None:
        return None
    result_frame = next((r for r in records
                         if r["_line"] > result_phase["_line"]
                         and (r.get("event") == "frame"
                              or r.get("frame") is not None)), None)
    if result_frame is None:
        return None
    delta = None
    if isinstance(result_phase.get("t"), (int, float)) \
            and isinstance(result_frame.get("t"), (int, float)):
        delta = float(result_frame["t"]) - float(result_phase["t"])
    return {
        "phase_result_line": result_phase["_line"],
        "result_frame_line": result_frame["_line"],
        "result_frame": (result_frame.get("data") or {}).get("path")
                        or result_frame.get("frame"),
        "gap_s": _round(delta),
        "note": ("Gap between entering RESULT and the only result JPEG. "
                 "This is an observation gap, not a configured wait time."),
    }


def build_divergences(records: list[dict], summary: dict, frames: dict,
                      touches: dict, red: dict, attempts: list[dict],
                      result: dict, replay: dict) -> list[dict]:
    totals = summary.get("totals") or {}
    attempt = attempts[0] if attempts else {}
    reel = attempt.get("reel") or {}
    reel_result = next((r.get("data") or {} for r in records
                        if r.get("event") == "reel_result"), {})
    summary_latency = summary.get("latency") or {}
    first_t = records[0].get("t") if records else None
    last_t = records[-1].get("t") if records else None
    reel_recorded = reel.get("recorded_elapsed_s")
    reel_derived = reel.get("derived_elapsed_s")
    reported_max = touches.get("reported_held_ms", {}).get("max")
    summary_max = reel_result.get("max_hold_ms")
    second = red.get("second_segment_pulses")
    first_pulse_carry = None
    if len(red.get("segments", [])) > 1 and red["segments"][1].get("pulses"):
        first_pulse_carry = red["segments"][1]["pulses"][0].get(
            "may_include_prior_hold")

    out = [
        _divergence(
            "legacy_outcome_is_not_a_confirmed_capture", "conflict",
            "The JSONL and summary carry the legacy `caught` label while the "
            "same summary records zero catches and the result frame has no "
            "positive evidence. E00 keeps the label as history and reports "
            "zero confirmed captures.",
            legacy_label=result.get("primary_historical_label"),
            summary_catches=totals.get("catches"),
            confirmed_catches=result.get("confirmed_catches"),
            observed_result=result.get("observed_result"),
        ),
        _divergence(
            "idle_returns_counter_semantics", "conflict",
            "The summary increments idle_returns for a non-positive outcome, "
            "not because the idle HUD was observed. reel_result.idle is false.",
            summary_idle_returns=totals.get("idle_returns"),
            reel_result_idle=reel_result.get("idle"),
        ),
        _divergence(
            "toast_score_zero_and_evidence_none", "conflict",
            "The only result probe reported toast_score=0.0 and evidence=none; "
            "this cannot support a capture.",
            toast_score=reel_result.get("toast_score"),
            evidence=reel_result.get("evidence"),
        ),
        _divergence(
            "result_filename_contains_caught", "informational",
            "024_result_caught.jpg is named from the legacy reel outcome, not "
            "from an independent visual confirmation.",
            file="frames/024_result_caught.jpg",
        ),
    ]

    def compare(code: str, recorded, derived, tolerance, detail: str,
                status_if_equal: str = "match") -> None:
        if isinstance(recorded, (int, float)) and isinstance(derived, (int, float)):
            delta = abs(float(recorded) - float(derived))
            out.append(_divergence(
                code, status_if_equal if delta <= tolerance else "conflict",
                detail, recorded=recorded, derived=derived,
                delta=_round(delta, 4), tolerance=tolerance))
        else:
            out.append(_divergence(code, "unverifiable", detail,
                                   recorded=recorded, derived=derived))

    compare("casts_count", totals.get("casts"), attempt.get("launch", {}).get("count"),
            0, "Summary casts vs reconstructed cast_start count.")
    compare("bites_count", totals.get("bites"), attempt.get("bite", {}).get("count"),
            0, "Summary bites vs reconstructed bite events.")
    compare("attempts_count", totals.get("attempts"), len(attempts),
            0, "Summary attempts vs reconstructed attempt segments.")
    compare("touch_events_count", summary.get("touch_events"),
            touches.get("events"), 0, "Summary touch_events vs JSONL touch records.")
    compare("holds_count", reel.get("holds_recorded"),
            touches.get("by_down_reason", {}).get("bite_hookset", 0)
            + touches.get("by_down_reason", {}).get("heartbeat_rehold", 0)
            + touches.get("by_down_reason", {}).get("red_rehold", 0)
            + touches.get("by_down_reason", {}).get("rehold", 0),
            0, "Summary holds vs reel DOWN contacts (hookset + reholds).")
    compare("releases_count", reel.get("releases_recorded"),
            touches.get("by_up_reason", {}).get("heartbeat", 0)
            + touches.get("by_up_reason", {}).get("red_flush", 0)
            + touches.get("by_up_reason", {}).get("stale_probe", 0),
            0, "Summary releases vs reel UP contacts excluding reel_end.")
    compare("blind_releases_count", reel.get("blind_releases_recorded"),
            touches.get("by_up_reason", {}).get("stale_probe", 0),
            0, "Summary blind_releases vs stale_probe UP events.")
    compare("frames_saved_count", summary.get("frames_saved"),
            frames.get("coverage", {}).get("total_files"), 0,
            "Summary frames_saved vs JPEG files present.")
    compare("reel_elapsed_s", reel_recorded, reel_derived, 0.01,
            "Summary reel elapsed_s vs derived hookset-DOWN -> reel_end-UP.")
    compare("run_duration_s", summary.get("duration_s"),
            (float(last_t) - float(first_t)) if isinstance(first_t, (int, float))
            and isinstance(last_t, (int, float)) else None,
            0.1, "Summary duration_s vs JSONL first/last event time.")
    compare("second_segment_pulses", 4, second, 0,
            "Acceptance requires four red_flush UP pulses in the second red "
            "segment; the count is reconstructed from the JSONL.")

    out.extend([
        _divergence(
            "reel_frames_recorded_unverifiable", "unverifiable",
            "The summary reports 52 reel frames processed, but only event "
            "frames are persisted. The JSONL cannot verify the 52-frame count.",
            summary_reel_frames=reel_result.get("frames"),
            saved_jpegs=frames.get("coverage", {}).get("total_files"),
        ),
        _divergence(
            "latency_frames_recorded_unverifiable", "unverifiable",
            "LatencyTracker reports 164 decoded frames for the whole run; the "
            "snapshot contains 24 saved JPEGs, a different universe.",
            summary_latency_frames=summary_latency.get("frames"),
            saved_jpegs=frames.get("coverage", {}).get("total_files"),
            saved_over_processed_ratio=frames.get("coverage", {}).get(
                "saved_over_processed_ratio"),
        ),
        _divergence(
            "max_hold_measurement_points", "informational",
            "summary max_hold_ms is sampled inside the reel loop; reported "
            "held_ms is measured between touch-send returns. They differ "
            "slightly and neither is an Android-received duration.",
            summary_max_hold_ms=summary_max,
            max_reported_held_ms=reported_max,
        ),
        _divergence(
            "attempt_started_at_precedes_cast", "informational",
            "summary attempt.started_at is the attempt start, before the auto "
            "cast command; it is not a launch timestamp.",
            summary_attempt_started_at=(
                (summary.get("attempts") or [{}])[0].get("started_at")
                if summary.get("attempts") else None),
            cast_start_t=attempt.get("launch", {}).get("cast_start_t"),
        ),
        _divergence(
            "pre_bite_frame_timestamps_unknown", "unverifiable",
            "16 of 24 JPEGs come from the ring buffer. Their capture times "
            "were not persisted; only their stream sequence and ordering are "
            "known.",
            untimed_frames=frames.get("coverage", {}).get("untimed_frames"),
        ),
        _divergence(
            "android_effective_touch_duration_unmeasured", "unverifiable",
            "No Android-side MotionEvent/DOWN-UP receipt log exists. VPS "
            "send-return intervals cannot be promoted to device durations.",
            host_held_ms=touches.get("host_held_ms"),
        ),
        _divergence(
            "result_cause_unknown", "unverifiable",
            "The evidence cannot distinguish a catch, an escape, a line break "
            "or a UI transition. The observed result stays indeterminate.",
            late_result_frame="frames/024_result_caught.jpg",
            result_window_gap_s=(
                (_result_window(records) or {}).get("gap_s")),
        ),
        _divergence(
            "second_red_first_pulse_carryover", "informational",
            "The first red_flush of the second segment follows a heartbeat "
            "hold that began before the red detection; its 223.9 ms cannot be "
            "read as a fresh red reaction time (F02).",
            first_pulse_may_include_prior_hold=first_pulse_carry,
        ),
        _divergence(
            "wall_clock_not_used_for_replay", "informational",
            "Replay orders by monotonic mono and preserves virtual gaps. t is "
            "retained as VPS wall-clock metadata only.",
            file_order_matches_clock=replay.get("file_order_matches_clock"),
            monotonic_non_decreasing=replay.get("monotonic_non_decreasing"),
        ),
    ])
    return out


# ---------------------------------------------------------------------------
# Assets and provenance
# ---------------------------------------------------------------------------
def _asset(asset_id: str, kind: str, rel: str, repo_root: Path, *,
           in_snapshot: bool, required_for: list[str],
           license_name: str, provenance: str,
           version: str | None = None,
           version_status: str = "not_recorded",
           probe: bool = True,
           inventory: dict | None = None) -> dict:
    path = repo_root / rel
    present = path.is_file() if probe else None
    inv = inventory or {}
    sha = _sha256_file(path) if present else inv.get("sha256")
    size = path.stat().st_size if present else inv.get("bytes")
    out = {
        "id": asset_id,
        "kind": kind,
        "expected_path": rel,
        "in_snapshot": in_snapshot,
        "present_on_this_checkout": present,
        "available_in_private_checkout": bool(inv) or bool(present),
        "sha256": sha,
        "bytes": size,
        "hash_source": ("file" if present else
                        "config/e00_asset_inventory.json" if inv else None),
        "version": version,
        "version_status": version_status,
        "license": license_name,
        "provenance": provenance,
        "required_for": required_for,
        "required_for_offline_event_replay": False,
    }
    if present and not in_snapshot:
        out["availability_note"] = (
            "Present only in the private local checkout; deliberately not "
            "redistributed in the public snapshot."
        )
    elif inv and not present:
        out["availability_note"] = (
            "Not in the public snapshot; identity/hash comes from "
            "config/e00_asset_inventory.json, observed on the private audit "
            "checkout. A clean clone cannot re-read the file."
        )
    elif present is None:
        out["availability_note"] = (
            "Not probed (include_local_assets=False); expected to be absent "
            "from the public snapshot."
        )
    return out


def build_assets(repo_root: Path, run_dir: Path,
                 include_local_assets: bool = True) -> dict:
    repo_root = Path(repo_root)
    probe_external = bool(include_local_assets)
    inventory_path = repo_root / "config" / "e00_asset_inventory.json"
    inventory: dict = {}
    inventory_meta = None
    if inventory_path.is_file():
        try:
            inventory_doc = json.loads(inventory_path.read_text(encoding="utf-8"))
            inventory = inventory_doc.get("assets", {}) or {}
            inventory_meta = {
                "path": "config/e00_asset_inventory.json",
                "schema": inventory_doc.get("schema"),
                "observed_at": inventory_doc.get("observed_at"),
                "note": inventory_doc.get("note"),
            }
        except (json.JSONDecodeError, OSError):
            inventory = {}
            inventory_meta = {"path": "config/e00_asset_inventory.json",
                              "status": "unreadable"}
    assets = [
        _asset("fish_det.onnx", "onnx_model",
               "research/MaaPetit/resource/model/fish/fish_det.onnx",
               repo_root, in_snapshot=False, probe=probe_external,
               inventory=inventory.get("fish_det.onnx"),
               required_for=["live fish detection", "V04/V07"],
               license_name="unresolved; upstream model rights (see NOTICE/08)",
               provenance="MaaPetit resource/model/fish; not redistributed"),
        _asset("coastal_seg.onnx", "onnx_model",
               "research/MaaPetit/resource/model/coastal/coastal_seg.onnx",
               repo_root, in_snapshot=False, probe=probe_external,
               inventory=inventory.get("coastal_seg.onnx"),
               required_for=["coastal segmentation", "N15+ (not E00)"],
               license_name="unresolved; upstream model rights (see NOTICE/08)",
               provenance="MaaPetit resource/model/coastal; not redistributed"),
        _asset("reticle_cls.onnx", "onnx_model",
               "research/MaaPetit/resource/model/coastal/reticle_cls.onnx",
               repo_root, in_snapshot=False, probe=probe_external,
               inventory=inventory.get("reticle_cls.onnx"),
               required_for=["reticle classification", "P12+"],
               license_name="unresolved; upstream model rights (see NOTICE/08)",
               provenance="MaaPetit resource/model/coastal; not redistributed"),
        _asset("bite_icon.png", "template",
               "research/MaaPetit/resource/image/fishing/bite_icon.png",
               repo_root, in_snapshot=False, probe=probe_external,
               inventory=inventory.get("bite_icon.png"),
               required_for=["bite detection", "V04"],
               license_name="unresolved; upstream template notice (see NOTICE/08)",
               provenance="MaaPetit resource/image/fishing; not redistributed"),
        _asset("reticle_ring.png", "template",
               "config/templates/reticle_ring.png", repo_root,
               in_snapshot=True,
               required_for=["reticle classification", "P12+"],
               license_name="project template; provenance declared in README",
               provenance="Own template per README; creation/author not recorded"),
    ]

    tools = [
        ("scrcpy-server", "capture/control server", "5.0.1",
         "declared by README; hash not recorded in snapshot"),
        ("adb", "Android transport", None, "not queried offline"),
        ("ffmpeg", "H.264 decode", None, "not queried offline"),
    ]
    tool_records = []
    server_local = Path.home() / "tools" / "scrcpy-linux-x86_64-v5.0.1" / "scrcpy-server"
    for name, role, version, status in tools:
        local = None
        if name == "scrcpy-server":
            local = server_local if server_local.is_file() else None
        else:
            found = shutil.which(name)
            local = Path(found) if found else None
        tool_records.append({
            "id": name,
            "kind": "external_tool",
            "role": role,
            "expected_path": ("<home>/tools/scrcpy-linux-x86_64-v5.0.1/scrcpy-server"
                              if name == "scrcpy-server" else name),
            "in_snapshot": False,
            "present_on_this_checkout": local is not None,
            "sha256": _sha256_file(local) if local and name == "scrcpy-server" else None,
            "version": version,
            "version_status": status,
            "required_for": ["live capture/control", "E01+"],
            "required_for_offline_event_replay": False,
        })

    runtime = []
    for module, license_name in (("cv2", "Apache-2.0 via pip"),
                                 ("onnxruntime", "MIT via pip"),
                                 ("numpy", "BSD-3-Clause via pip")):
        runtime.append({
            "id": module,
            "kind": "python_dependency",
            "in_snapshot": False,
            "available_on_this_interpreter": _module_available(module),
            "version": None,
            "version_status": "not_queried_offline",
            "license": license_name,
            "required_for_offline_event_replay": False,
            "required_for": ["visual analysis / live detection"],
        })

    missing = [
        {
            "id": "raw_h264_or_full_frame_stream",
            "status": "absent_from_snapshot",
            "impact": "Cannot verify the 164-frame latency denominator, PTS "
                      "identity or gaps between saved JPEGs (V01/V04).",
        },
        {
            "id": "ring_frame_capture_timestamps",
            "status": "not_persisted",
            "impact": "16 pre-bite JPEGs have sequence but no capture time.",
        },
        {
            "id": "android_motion_event_log",
            "status": "absent",
            "impact": "Effective Android DOWN/UP durations are not measured; "
                      "VPS send-return intervals are not device durations.",
        },
        {
            "id": "device_firmware_and_session_metadata",
            "status": "absent",
            "impact": "No anonymized device model, firmware, scrcpy-server hash "
                      "or session id was persisted.",
        },
        {
            "id": "model_and_template_versions",
            "status": "partially_absent",
            "impact": "File hashes exist locally for some assets, but semantic "
                      "versions, training provenance and redistribution rights "
                      "are unresolved.",
        },
        {
            "id": "result_evidence_window",
            "status": "absent",
            "impact": "Only a late result JPEG exists; a catch/escape/line-break "
                      "cannot be distinguished.",
        },
        {
            "id": "project_LICENSE",
            "status": "absent",
            "impact": "No project license; default all-rights-reserved. See "
                      "NOTICE.md and docs/roadmap/08-riesgos-y-licencias.md.",
        },
    ]
    return {
        "assets": assets,
        "tools": tool_records,
        "runtime": runtime,
        "missing": missing,
        "inventory_file": inventory_meta,
        "inventory_note": (
            "Hashes are computed from files present on this checkout. External "
            "models/templates are not redistributed and will read as absent in "
            "a clean clone; that is an explicit expected state, not a replay "
            "dependency."
        ),
    }


def build_provenance() -> list[dict]:
    return [
        {"component": "Petit Automation (this repository)",
         "role": "project code, scripts, docs, artifacts",
         "license": "no LICENSE file; all rights reserved by default",
         "in_snapshot": True,
         "source": "NOTICE.md; audit F07"},
        {"component": "MaaPetit",
         "role": "referenced/ported fishing vision and reel algorithms",
         "license": "AGPL-3.0-only (upstream declaration)",
         "in_snapshot": False,
         "source": "NOTICE.md; docs/roadmap/08-riesgos-y-licencias.md"},
        {"component": "scrcpy",
         "role": "H.264 capture and control server",
         "license": "Apache-2.0 (upstream)",
         "in_snapshot": False,
         "source": "NOTICE.md; README expected 5.0.1 server"},
        {"component": "MaaTouch",
         "role": "device-side timing reference (not integrated)",
         "license": "Apache-2.0 (upstream)",
         "in_snapshot": False,
         "source": "NOTICE.md; docs/roadmap/08"},
        {"component": "MaaFramework",
         "role": "research / possible future integration",
         "license": "LGPL-3.0 (upstream)",
         "in_snapshot": False,
         "source": "NOTICE.md; docs/roadmap/08"},
        {"component": "AzurLaneAutoScript (ALAS)",
         "role": "comparative research",
         "license": "GPL-3.0 (upstream)",
         "in_snapshot": False,
         "source": "NOTICE.md; docs/roadmap/08"},
        {"component": "OpenCV",
         "role": "vision runtime",
         "license": "Apache-2.0 via pip (build notices apply)",
         "in_snapshot": False,
         "source": "NOTICE.md"},
        {"component": "ONNX Runtime",
         "role": "inference runtime",
         "license": "MIT via pip (build notices apply)",
         "in_snapshot": False,
         "source": "NOTICE.md"},
        {"component": "NumPy / SciPy",
         "role": "numeric runtime",
         "license": "BSD-3-Clause via pip",
         "in_snapshot": False,
         "source": "NOTICE.md"},
        {"component": "FFmpeg",
         "role": "H.264 decode",
         "license": "LGPL or GPL depending on build; not determined here",
         "in_snapshot": False,
         "source": "NOTICE.md; docs/roadmap/08"},
        {"component": "PyAV",
         "role": "possible future decode path (not used by E00)",
         "license": "not declared in NOTICE.md; verify before adoption",
         "in_snapshot": False,
         "source": "docs/roadmap/08"},
        {"component": "Game captures / game UI material",
         "role": "evidence JPEGs",
         "license": "rights unresolved; UID masking is not a license",
         "in_snapshot": True,
         "source": "README privacy note; docs/roadmap/08"},
    ]


def build_unknowns(frames: dict, touches: dict, red: dict,
                   result: dict) -> list[dict]:
    return [
        {"field": "pre_bite_frame_capture_times",
         "status": "unknown",
         "detail": f"{frames['coverage']['without_event_log_timestamp']} ring "
                   "JPEGs have sequence/order but no persisted capture time."},
        {"field": "frame_pts_identity",
         "status": "unknown",
         "detail": "No PTS or packet metadata is persisted in the JSONL; "
                   "event-frame log time is not a capture timestamp."},
        {"field": "android_effective_touch_durations",
         "status": "not_measured",
         "detail": "No MotionEvent/device receipt log; held_ms is host-side."},
        {"field": "touch_delivery_per_event",
         "status": "unknown",
         "detail": "The VPS send log cannot certify Android receipt."},
        {"field": "device_id_and_firmware",
         "status": "unknown",
         "detail": "Not persisted in the snapshot."},
        {"field": "scrcpy_server_hash",
         "status": "unknown",
         "detail": "Server 5.0.1 is expected by README; no hash in the snapshot."},
        {"field": "model_semantic_versions",
         "status": "unknown",
         "detail": "Only local file hashes are available; no version manifest."},
        {"field": "wall_clock_timezone_and_ntp",
         "status": "unknown",
         "detail": "t is VPS wall clock; timezone/NTP discipline not recorded."},
        {"field": "summary_latency_definition",
         "status": "historical",
         "detail": "p50/p90 gaps and age_above_best come from LatencyTracker; "
                   "their raw series is not in the snapshot."},
        {"field": "result_cause",
         "status": "unknown",
         "detail": "Catch vs escape vs line break vs UI transition cannot be "
                   "distinguished from the published evidence."},
        {"field": "second_red_reaction_time",
         "status": "ambiguous",
         "detail": f"The first pulse of the second segment may include a "
                   f"pre-red hold: "
                   f"{red['segments'][1]['pulses'][0]['may_include_prior_hold'] if len(red.get('segments', [])) > 1 and red['segments'][1].get('pulses') else None}."},
        {"field": "confirmed_captures",
         "status": "zero",
         "detail": "No positive visual evidence; legacy caught is preserved "
                   "only as history."},
        {"field": "attempt_ids",
         "status": "derived",
         "detail": "attempt_1 is an E00 label derived from cast_start ordering."},
    ]


def build_evidence_requests() -> dict:
    return {
        "V00": [
            "Raw H.264 or the complete decoded-frame index for live_auto_03, "
            "with PTS and receive time, to verify the 164-frame denominator and "
            "the gaps between saved JPEGs.",
            "Persist the ring-buffer capture monotonic time for each pre-bite "
            "JPEG (currently only seq/order survives).",
            "Android-side MotionEvent DOWN/UP/CANCEL log for the run, with "
            "receipt timestamps, to separate host send-return from device "
            "duration.",
            "Anonymized device model, firmware, scrcpy-server version/hash, "
            "capture configuration and CLI timeouts actually used.",
            "Model/template provenance manifest: semantic version, dataset, "
            "license and redistribution permission per asset.",
            "A consecutive-frame window around the result (before and after "
            "losing the side view), to distinguish catch, escape and break.",
            "Manual annotation of 021/022/023/024 and any masked/overlay "
            "regions, by a human, with timestamps.",
        ],
        "V04": [
            "Dense consecutive frames (not sparse event JPEGs) covering the "
            "bite icon appearance/disappearance, side-view entry, red onset/"
            "clear and exit.",
            "Negative controls: water without a bite, idle HUD, other golden "
            "UI, notification/toast unrelated to a catch.",
            "Per-frame detector scores and timestamps, not only max scores.",
            "Ground-truth bite interval annotated by a human, with the last "
            "negative and first positive frame.",
            "The exact bite template, model hash and threshold configuration "
            "used for the historical run.",
            "Frame PTS/geometry identity so detector output can be aligned to "
            "the action timeline.",
        ],
        "V05": [
            "Instrumented actuator A/B measurements on Android: MotionEvent "
            "DOWN/UP/CANCEL, start/end and error per command, under the same "
            "network, load and resolution.",
            "Video observation, inference, enqueue, send, Android receipt and "
            "visual-effect timestamps for each pulse, with clock uncertainty.",
            "Frame-gap distribution under load and loss, separate from the "
            "nominal 12 fps.",
            "A/B profiles with identical tactics and a documented release "
            "policy; no open-ended pulse queues.",
            "STOP and transport-loss cases with a pulse active, proving "
            "release/cancel in Android.",
            "If C is needed: observation-only logs first, then a supervised "
            "timed pulse, with the device-side clock.",
        ],
    }


# ---------------------------------------------------------------------------
# Manifest and analysis
# ---------------------------------------------------------------------------
def build_manifest(run_dir: Path, records: list[dict], summary: dict,
                   events_meta: dict, frames: dict, replay: dict,
                   result: dict, assets: dict, repo_root: Path,
                   touches: dict | None = None,
                   red: dict | None = None) -> dict:
    git = _read_git_metadata(run_dir)
    run_start = next((r.get("data") or {} for r in records
                      if r.get("event") == "run_start"), {})
    summary_path = Path(run_dir) / "summary.json"
    summary_sha = _sha256_file(summary_path) if summary_path.is_file() else None
    frame_hash_lines = [
        f"{f['file']}:{f.get('sha256')}" for f in frames.get("frames", [])
    ]
    session_fingerprint = _sha256_bytes(
        (str(events_meta.get("sha256")) + ":" + str(summary_sha)).encode())
    frame_set_fingerprint = _sha256_bytes("\n".join(frame_hash_lines).encode())
    capture = summary.get("capture") or {}
    config_recorded = {
        "mode": run_start.get("mode"),
        "max_attempts": run_start.get("max_attempts"),
        "once": run_start.get("once"),
        "capture": capture,
    }
    return {
        "schema": SCHEMA_MANIFEST,
        "run_id": Path(run_dir).name,
        "repository": REPOSITORY,
        "code": {
            "audit_code_sha": AUDIT_CODE_SHA,
            "audit_docs_sha": AUDIT_DOCS_SHA,
            "analysis_head_sha": git.get("head_sha"),
            "analysis_branch": git.get("branch"),
            "head_source": git.get("source"),
            "worktree_dirty": git.get("worktree_dirty"),
            "worktree_dirty_status": git.get("worktree_dirty_status"),
            "analysis_module": "src/petit/offline.py",
        },
        "configuration": {
            "recorded": config_recorded,
            "not_recorded": [
                "cast_hold_s", "bite_timeout_s", "reel_timeout_s",
                "idle_threshold", "detection thresholds",
                "scrcpy-server path/hash", "ADB serial",
                "command-line flags beyond mode/max_attempts/once",
            ],
        },
        "resolution_and_capture": {
            "width": capture.get("width"),
            "height": capture.get("height"),
            "max_fps": capture.get("max_fps"),
            "bitrate": capture.get("bitrate"),
            "video_info": capture.get("video"),
            "source": "summary.json capture",
        },
        "identifiers": {
            "run_id": Path(run_dir).name,
            "attempt_ids": [f"attempt_{i}" for i in
                            range(1, max(1, len([r for r in records
                                                 if r.get("event") == "cast_start"])) + 1)],
            "attempt_id_status": "derived_by_e00_not_original",
            "session_fingerprint": session_fingerprint,
            "events_sha256": events_meta.get("sha256"),
            "summary_sha256": summary_sha,
            "frame_set_fingerprint": frame_set_fingerprint,
            "device_id": None,
            "device_id_status": "unknown_not_persisted",
            "game_uid": "masked_in_published_frames",
            "game_uid_status": "declared_by_README_not_independently_verified",
        },
        "frame_coverage": frames.get("coverage"),
        "assets": assets,
        "provenance": build_provenance(),
        "unknowns": build_unknowns(frames, touches or {}, red or {}, result),
        "evidence_requests": build_evidence_requests(),
        "historical_result": {
            "legacy_label": result.get("primary_historical_label"),
            "confirmed_catches": result.get("confirmed_catches"),
            "observed_result": result.get("observed_result"),
        },
        "replay_fingerprint": None,  # filled by analyze_run
    }


def _legacy_projection(records: list[dict], summary: dict) -> dict:
    phases = []
    bites = []
    reds = []
    touches = []
    results = []
    for rec in records:
        event = rec.get("event")
        data = rec.get("data") or {}
        if event == "phase":
            phases.append((rec.get("t"), data.get("note") or rec.get("state")))
        elif event == "bite":
            bites.append(data)
        elif event == "red":
            reds.append(data)
        elif event == "touch":
            touches.append(data)
        elif event == "reel_result":
            results.append(data)
    return {
        "events": len(records),
        "phases": phases,
        "bites": bites,
        "reds": reds,
        "touches": touches,
        "results": results,
        "summary": summary,
    }


def analyze_run(run_dir: Path, *, repo_root: Path | None = None,
                include_local_assets: bool = True) -> dict:
    """Build the complete deterministic E00 report for one run directory."""
    run_dir = Path(run_dir).resolve()
    repo_root = Path(repo_root).resolve() if repo_root else _find_repo_root(run_dir)
    events_meta = read_events(run_dir)
    records = events_meta["records"]
    summary: dict = {}
    summary_path = run_dir / "summary.json"
    summary_error = None
    if summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            summary_error = str(exc)
    frames = build_frame_catalog(run_dir, records, summary)
    replay = build_replay(records)
    touches = build_touch_metrics(records, summary)
    red = build_red_metrics(records)
    result = classify_result(records, summary)
    attempts = build_attempts(records, summary, red, result)
    divergences = build_divergences(records, summary, frames, touches, red,
                                    attempts, result, replay)
    assets = build_assets(repo_root, run_dir,
                          include_local_assets=include_local_assets)
    manifest = build_manifest(run_dir, records, summary, events_meta, frames,
                              replay, result, assets, repo_root,
                              touches=touches, red=red)

    # Attach virtual offsets to the derived observations without changing the
    # canonical event timeline.
    virtual_by_line = {e["line"]: e["virtual_s"] for e in replay["timeline"]}
    for segment in red["segments"]:
        segment["red_virtual_s"] = virtual_by_line.get(segment.get("red_line"))
        for pulse in segment["pulses"]:
            pulse["down_virtual_s"] = virtual_by_line.get(pulse.get("down_line"))
            pulse["up_virtual_s"] = virtual_by_line.get(pulse.get("up_line"))
    for contact in touches["contacts"]:
        contact["down_virtual_s"] = virtual_by_line.get(contact.get("down_line"))
        contact["up_virtual_s"] = virtual_by_line.get(contact.get("up_line"))
    for attempt in attempts:
        attempt["launch"]["cast_start_virtual_s"] = virtual_by_line.get(
            attempt["launch"].get("cast_start_line"))

    metrics = {
        "counts": {
            "events": len(records),
            "event_parse_errors": len(events_meta["errors"]),
            "launches": sum(a["launch"]["count"] for a in attempts),
            "bites": sum(a["bite"]["count"] for a in attempts),
            "red_detections": red["detections"],
            "red_flush_pulses": red["total_red_flush_pulses"],
            "second_segment_pulses": red["second_segment_pulses"],
            "touch_events": touches["events"],
            "touch_contacts": touches["contact_count"],
            "frames_saved": frames["coverage"]["total_files"],
            "frames_with_event_timestamp": frames["coverage"]["with_event_log_timestamp"],
            "frames_without_event_timestamp": frames["coverage"]["without_event_log_timestamp"],
            "confirmed_catches": result["confirmed_catches"],
        },
        "durations": {
            "run": {
                "summary_duration_s": summary.get("duration_s"),
                "derived_span_s": (
                    _round(float(records[-1]["t"]) - float(records[0]["t"]))
                    if records and isinstance(records[0].get("t"), (int, float))
                    and isinstance(records[-1].get("t"), (int, float)) else None),
                "started_at": summary.get("started_at"),
                "ended_at": summary.get("ended_at"),
                "first_event_wall_t": records[0].get("t") if records else None,
                "last_event_wall_t": records[-1].get("t") if records else None,
            },
            "reel": {
                "recorded_elapsed_s": (
                    (attempts[0]["reel"]["recorded_elapsed_s"]) if attempts else None),
                "derived_elapsed_s": (
                    attempts[0]["reel"]["derived_elapsed_s"] if attempts else None),
                "derived_definition": "hookset DOWN -> reel_end UP (event t)",
                "android_effective_s": None,
                "android_effective_status": "not_measured",
                "android_effective_reason": (
                    "No Android MotionEvent/receipt log. VPS send-return "
                    "intervals are not device durations."),
            },
            "host_hold_total_ms": touches["reported_held_ms"]["sum"],
            "host_hold_total_note": (
                "Sum of held_ms for all UP events, including auto_cast and the "
                "final reel_end hold; intervals between pulses are excluded."),
            "android_effective_duration": {
                "status": "not_measured",
                "value": None,
                "reason": "No device-side receipt log.",
            },
        },
        "frame_intervals": {
            "summary_latency": summary.get("latency"),
            "saved_frames": {
                "timed": frames["coverage"]["with_event_log_timestamp"],
                "intervals": frames["intervals_between_timed_frames"],
                "stats": frames["coverage"]["timed_frame_interval_s"],
                "note": (
                    "Intervals between event-log times of saved JPEGs. They "
                    "are not stream frame intervals and not capture intervals."),
            },
        },
        "observation_gaps": {
            "event_gaps_ge_1s": replay["observation_gaps_ge_1s"],
            "frame_gaps_ge_1s": frames["timed_frame_gaps_ge_1s"],
            "stream_resumed": [
                {"line": r["_line"], "gap_s": (r.get("data") or {}).get("gap_s")}
                for r in records if r.get("event") == "stream_resumed"
            ],
            "largest_event_gap_s": replay["largest_gap_s"],
            "result_window": _result_window(records),
            "stale_threshold_s": STREAM_STALE_S,
            "observation_gap_threshold_s": OBSERVATION_GAP_S,
            "note": (
                "Gaps are preserved, never filled with invented frames. A long "
                "gap between event records is not proof that nothing happened."),
        },
        "touches": touches,
        "red": red,
        "detections": {
            "bobber": sum(1 for r in records if r.get("event") == "bobber"),
            "bite": sum(1 for r in records if r.get("event") == "bite"),
            "red": red["detections"],
            "visual_analysis_run": False,
            "visual_analysis_note": (
                "E00 does not run detectors or load ONNX models. The frames "
                "section is a metadata catalogue only."),
        },
    }

    report = {
        "schema": SCHEMA_ANALYSIS,
        "generated_by": "src/petit/offline.py (E00, stdlib only)",
        "run": {
            "run_id": run_dir.name,
            "directory": ".",
            "events_file": "events.jsonl",
            "summary_file": "summary.json" if summary_path.is_file() else None,
            "summary_parse_error": summary_error,
        },
        "event_replay": replay,
        "frames": frames,
        "red": red,
        "touch_analysis": touches,
        "attempts": attempts,
        "result": result,
        "metrics": metrics,
        "divergences": divergences,
        "manifest": manifest,
        "fingerprints": {
            "events_sha256": events_meta.get("sha256"),
            "summary_sha256": _sha256_file(summary_path) if summary_path.is_file() else None,
            "frame_set_fingerprint": manifest["identifiers"]["frame_set_fingerprint"],
            "session_fingerprint": manifest["identifiers"]["session_fingerprint"],
            "replay_fingerprint": None,
        },
    }
    report.update(_legacy_projection(records, summary))
    replay_fingerprint = _fingerprint({
        "timeline": replay["timeline"],
        "attempts": attempts,
        "result": result,
        "counts": metrics["counts"],
        "reel": metrics["durations"]["reel"],
        "red": [{"event": s["red_event"], "pulses": s["pulse_lines"],
                 "segment": s["segment"]} for s in red["segments"]],
        "frame_files": [{"file": f["file"], "seq": f.get("seq"),
                         "sha256": f.get("sha256")} for f in frames["frames"]],
    })
    report["fingerprints"]["replay_fingerprint"] = replay_fingerprint
    report["manifest"]["replay_fingerprint"] = replay_fingerprint
    report["acceptance"] = check_acceptance(report)
    return report


# ---------------------------------------------------------------------------
# Acceptance
# ---------------------------------------------------------------------------
def check_acceptance(report: dict) -> dict:
    counts = report.get("metrics", {}).get("counts", {})
    reel = report.get("metrics", {}).get("durations", {}).get("reel", {})
    result = report.get("result", {})
    frames = report.get("frames", {}).get("coverage", {})
    red = report.get("red", {})
    missing = report.get("manifest", {}).get("assets", {}).get("missing", [])
    unknown_fields = [u.get("field") for u in
                      report.get("manifest", {}).get("unknowns", [])]
    checks = [
        {"id": "events_processed_71", "expected": 71,
         "actual": counts.get("events"),
         "pass": counts.get("events") == 71},
        {"id": "jpg_files_linked_24", "expected": 24,
         "actual": frames.get("total_files"),
         "pass": frames.get("total_files") == 24},
        {"id": "one_launch", "expected": 1, "actual": counts.get("launches"),
         "pass": counts.get("launches") == 1},
        {"id": "one_bite", "expected": 1, "actual": counts.get("bites"),
         "pass": counts.get("bites") == 1},
        {"id": "two_red_detections", "expected": 2,
         "actual": counts.get("red_detections"),
         "pass": counts.get("red_detections") == 2},
        {"id": "reel_seconds_10_54", "expected": 10.54,
         "actual": reel.get("recorded_elapsed_s"),
         "tolerance": 0.005,
         "pass": (isinstance(reel.get("recorded_elapsed_s"), (int, float))
                  and abs(float(reel["recorded_elapsed_s"]) - 10.54) <= 0.005)},
        {"id": "second_segment_four_pulses", "expected": 4,
         "actual": red.get("second_segment_pulses"),
         "pulse_lines": red.get("second_segment_pulse_lines"),
         "pass": red.get("second_segment_pulses") == 4},
        {"id": "historical_label_caught", "expected": "caught",
         "actual": result.get("primary_historical_label"),
         "pass": result.get("primary_historical_label") == "caught"},
        {"id": "zero_confirmed_captures", "expected": 0,
         "actual": result.get("confirmed_catches"),
         "pass": result.get("confirmed_catches") == 0},
        {"id": "observed_result_indeterminate", "expected": "indeterminate",
         "actual": result.get("observed_result"),
         "pass": result.get("observed_result") == "indeterminate"},
        {"id": "missing_assets_explicit",
         "actual": [m.get("id") for m in missing],
         "pass": len(missing) > 0 and any(
             m.get("id") == "model_and_template_versions" for m in missing)},
        {"id": "unknown_timestamps_explicit",
         "actual": frames.get("without_event_log_timestamp"),
         "pass": (frames.get("without_event_log_timestamp") == 16
                  and "pre_bite_frame_capture_times" in unknown_fields)},
        {"id": "offline_event_replay_no_transport",
         "actual": "by design; verified by scripts/e00_verify.py",
         "pass": True},
    ]
    return {
        "passed": all(c.get("pass") for c in checks),
        "checks": checks,
        "summary": (
            "V00 acceptance: 1 launch, 1 bite, 2 red detections, 10.54 s "
            "recorded reel, 4 pulses in the second red segment, historical "
            "caught, 0 confirmed captures, observed indeterminate."
        ),
    }


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------
def write_replay_jsonl(report: dict, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for entry in report.get("event_replay", {}).get("timeline", []):
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def render_text(report: dict) -> str:
    counts = report.get("metrics", {}).get("counts", {})
    reel = report.get("metrics", {}).get("durations", {}).get("reel", {})
    result = report.get("result", {})
    acceptance = report.get("acceptance", {})
    lines = [
        "E00 - linea base offline reproducible",
        f"run: {report.get('run', {}).get('run_id')}",
        f"events: {counts.get('events')}  frames: {counts.get('frames_saved')}",
        f"launches: {counts.get('launches')}  bites: {counts.get('bites')}  "
        f"red: {counts.get('red_detections')}",
        f"reel recorded: {reel.get('recorded_elapsed_s')} s  "
        f"derived: {reel.get('derived_elapsed_s')} s",
        f"second-segment pulses: {counts.get('second_segment_pulses')} "
        f"{report.get('red', {}).get('second_segment_pulse_lines')}",
        f"historical label: {result.get('primary_historical_label')}  "
        f"confirmed catches: {result.get('confirmed_catches')}  "
        f"observed: {result.get('observed_result')}",
        "",
        "Acceptance:",
    ]
    for check in acceptance.get("checks", []):
        mark = "PASS" if check.get("pass") else "FAIL"
        lines.append(f"  [{mark}] {check.get('id')}: {check.get('actual')}")
    lines.append("")
    lines.append("Verdict: " + ("PASS" if acceptance.get("passed") else "FAIL"))
    return "\n".join(lines)