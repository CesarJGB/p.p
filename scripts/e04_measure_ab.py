#!/usr/bin/env python3
"""E04 / V03 — physical A/B measurement in the neutral Android receiver.

This script is the only place that opens the tablet for E04.  It:

1. starts the scrcpy capture once (1024x640, 12 fps, 900 kbps — the measured
   game profile) and leaves it running for both backends;
2. restarts the instrumented neutral app so each backend starts from a clean
   event log;
3. sends equal finite pulses through backend A (scrcpy remote) and backend B
   (local ``petit.e04.E04Touch`` helper), recording host-side calls and the
   Android ``MotionEvent`` timestamps from the app;
4. records the video consumer stream so video delay, frame gaps and duplicated
   frames can be reported separately;
5. optionally runs STOP / connection-loss scenarios and a diagnostics-flood
   pass.

No result is invented here.  Android durations come from
``MotionEvent.getEventTime()`` in the receiver; host calls are kept in a
separate clock domain and are never presented as Android receipt.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from petit.actuator import (ContactState, GeometryRef, LocalAndroidActuator,  # noqa: E402
                            ScrcpyActuator)
from petit.scrcpy import ScrcpyClient  # noqa: E402

PKG = "petit.e04.neutral"
ACTIVITY = f"{PKG}/.MainActivity"
REMOTE_LOG = f"/data/user/0/{PKG}/files/e04_events.jsonl"


def adb(serial: str, *args: str, timeout: float = 30.0,
        check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          check=check)


def start_neutral(serial: str) -> None:
    adb(serial, "shell", "am", "force-stop", PKG, check=False)
    time.sleep(0.2)
    out = adb(serial, "shell", "am", "start", "-W", "-n", ACTIVITY)
    if "Status: ok" not in out.stdout:
        raise RuntimeError(f"neutral app did not start: {out.stdout} {out.stderr}")
    time.sleep(0.7)
    focus = adb(serial, "shell", "dumpsys", "window").stdout
    if f"mCurrentFocus=Window" not in focus or PKG not in focus:
        raise RuntimeError("neutral app is not the focused window")


def read_events(serial: str) -> list[dict]:
    out = adb(serial, "shell", "run-as", PKG, "cat", REMOTE_LOG, check=False)
    events = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def sleep_until(deadline_mono: float) -> None:
    while True:
        remaining = deadline_mono - time.monotonic()
        if remaining <= 0:
            return
        if remaining > 0.002:
            time.sleep(remaining - 0.001)


@dataclass
class PulseHost:
    index: int
    backend: str
    requested_ms: int
    x: int
    y: int
    begin_call_mono: float = 0.0
    begin_return_mono: float = 0.0
    up_send_mono: float = 0.0
    up_return_mono: float = 0.0
    down_status: str = ""
    down_delivery: str = ""
    up_status: str = ""
    up_delivery: str = ""
    helper_down_ms: int | None = None
    helper_up_ms: int | None = None
    host_begin_ms: float = 0.0
    host_up_call_ms: float = 0.0
    note: str = ""

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class VideoSampler:
    """Consume the scrcpy stream while pulses run; never blocks the actuator."""

    def __init__(self, client: ScrcpyClient) -> None:
        self.client = client
        self.stop = threading.Event()
        self.frames: list[dict] = []
        self._thread = threading.Thread(target=self._run, name="e04-video",
                                        daemon=True)
        self._last_hash: str | None = None

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        last_seq = -1
        while not self.stop.is_set():
            pkt = self.client.frame_packet()
            if pkt is None:
                time.sleep(0.004)
                continue
            if pkt.seq == last_seq:
                time.sleep(0.002)
                continue
            last_seq = pkt.seq
            small = cv2.resize(pkt.img, (64, 40), interpolation=cv2.INTER_AREA)
            b, g, r = small[:, :, 0], small[:, :, 1], small[:, :, 2]
            green = float(((g.astype(np.int16) - r.astype(np.int16) > 40)
                           & (g.astype(np.int16) - b.astype(np.int16) > 60)
                           & (g > 120)).mean())
            digest = hashlib.blake2b(small.tobytes(), digest_size=8).hexdigest()
            self.frames.append({
                "host_mono": pkt.consume_mono,
                "seq": pkt.seq,
                "green_fraction": round(green, 4),
                "hash": digest,
                "duplicate": digest == self._last_hash,
                "pts_us": pkt.pts_us,
            })
            self._last_hash = digest

    def close(self) -> None:
        self.stop.set()
        self._thread.join(timeout=2.0)


class DiagnosticLoad:
    """Deliberate host-side writer load, to see if it moves a pulse deadline."""

    def __init__(self, path: Path, *, lines_per_s: int = 3000) -> None:
        self.path = path
        self.lines_per_s = lines_per_s
        self.stop = threading.Event()
        self.written = 0
        self._thread = threading.Thread(target=self._run, name="e04-diag-load",
                                        daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        payload = json.dumps({"event": "diagnostic_flood",
                              "padding": "x" * 1500}) + "\n"
        with open(self.path, "w", encoding="utf-8") as fh:
            while not self.stop.is_set():
                t0 = time.monotonic()
                for _ in range(max(1, self.lines_per_s // 100)):
                    fh.write(payload)
                    self.written += 1
                fh.flush()
                time.sleep(max(0.0, 0.01 - (time.monotonic() - t0)))

    def close(self) -> None:
        self.stop.set()
        self._thread.join(timeout=2.0)


def run_pulses(serial: str, client: ScrcpyClient, backend: str, *,
               count: int, durations: list[int], gap_s: float,
               jar: Path, max_pulse_ms: int,
               video: VideoSampler | None = None,
               diag_load: DiagnosticLoad | None = None) -> list[PulseHost]:
    geom = client.grabber.geometry
    geometry = GeometryRef(geom.width, geom.height, geom.geometry_id,
                           client.session_id)
    if backend == "a":
        actuator = ScrcpyActuator(client, max_pulse_ms=max_pulse_ms)
    else:
        actuator = LocalAndroidActuator(serial, jar=jar,
                                        max_pulse_ms=max_pulse_ms,
                                        ack_timeout_s=1.0)
    actuator.update_geometry(geometry)
    actuator.open()
    trace: list[PulseHost] = []
    try:
        for i in range(count):
            requested = durations[i % len(durations)]
            x = 120 + (i % 20) * 40
            y = 120 + (i // 20) * 40
            rec = PulseHost(index=i, backend=backend,
                            requested_ms=requested, x=x, y=y)
            rec.begin_call_mono = time.monotonic()
            down = actuator.begin_hold(
                x, y, duration_ms=requested,
                action_id=f"{backend}-{i:03d}",
                deadline_mono=time.monotonic() + requested / 1000.0 + 0.5,
                reason="v03_ab")
            rec.begin_return_mono = time.monotonic()
            rec.down_status = down.status.value
            rec.down_delivery = down.delivery
            rec.helper_down_ms = down.android_down_ms
            rec.host_begin_ms = (rec.begin_return_mono
                                 - rec.begin_call_mono) * 1000.0
            if not down.ok:
                rec.note = f"down_not_accepted:{down.detail}"
                trace.append(rec)
                time.sleep(gap_s)
                continue
            if backend == "a":
                # Host-side UP at the absolute deadline, exactly as backend A
                # must operate.  Busy-wait the last millisecond.
                sleep_until(rec.begin_return_mono + requested / 1000.0)
                rec.up_send_mono = time.monotonic()
                up = actuator.end_hold(f"{backend}-{i:03d}", reason="v03_deadline",
                                       deadline_mono=time.monotonic() + 1.0)
            else:
                # The helper already scheduled the local UP.  Wait past the
                # deadline only to collect its explicit result; this wait is
                # not what ends the pulse.
                sleep_until(rec.begin_return_mono + requested / 1000.0 + 0.03)
                rec.up_send_mono = time.monotonic()
                up = actuator.end_hold(f"{backend}-{i:03d}", reason="v03_collect",
                                       deadline_mono=time.monotonic() + 1.0)
            rec.up_return_mono = time.monotonic()
            rec.up_status = up.status.value
            rec.up_delivery = up.delivery
            rec.helper_up_ms = up.android_up_ms
            rec.host_up_call_ms = ((rec.up_return_mono - rec.up_send_mono)
                                   * 1000.0)
            trace.append(rec)
            time.sleep(gap_s)
    finally:
        actuator.close()
    return trace


def pair_events(events: list[dict]) -> list[dict]:
    contacts: dict[int, dict] = {}
    for ev in events:
        if ev.get("event") not in ("down", "up", "cancel"):
            continue
        seq = int(ev.get("seq", -1))
        rec = contacts.setdefault(seq, {"seq": seq})
        if ev["event"] == "down":
            rec["down"] = ev
        elif ev["event"] in ("up", "cancel"):
            rec.setdefault("ups", []).append(ev)
    return [contacts[k] for k in sorted(contacts)]


def _percentiles(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p90": None, "p95": None, "max": None,
                "mean": None, "stdev": None}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "n": int(arr.size),
        "p50": round(float(np.percentile(arr, 50)), 3),
        "p90": round(float(np.percentile(arr, 90)), 3),
        "p95": round(float(np.percentile(arr, 95)), 3),
        "max": round(float(arr.max()), 3),
        "mean": round(float(arr.mean()), 3),
        "stdev": round(float(arr.std(ddof=1)), 3) if arr.size > 1 else 0.0,
    }


def analyze_backend(backend: str, trace: list[PulseHost],
                    events: list[dict],
                    video: list[dict]) -> dict:
    contacts = pair_events(events)
    durations: list[float] = []
    errors: list[float] = []
    overshoots: list[float] = []
    delivery_ms: list[float] = []
    callback_ms: list[float] = []
    relative_start: list[float] = []
    rows: list[dict] = []
    n = min(len(trace), len(contacts))
    for i in range(n):
        host = trace[i]
        contact = contacts[i]
        down = contact.get("down")
        up = (contact.get("ups") or [None])[-1]
        row = host.as_dict()
        row.update({"seq": contact.get("seq"),
                    "android_down_event_ms": None if down is None else down.get("event_time_ms"),
                    "android_up_event_ms": None if up is None else up.get("event_time_ms"),
                    "android_cancel": bool(up and up.get("event") == "cancel")})
        if down and up:
            dur = float(up["event_time_ms"] - down["event_time_ms"])
            row["android_duration_ms"] = round(dur, 3)
            row["error_ms"] = round(dur - host.requested_ms, 3)
            row["overshoot_ms"] = round(max(0.0, dur - host.requested_ms), 3)
            durations.append(dur)
            errors.append(dur - host.requested_ms)
            overshoots.append(max(0.0, dur - host.requested_ms))
            callback_ms.append(float(up["uptime_ms"] - up["event_time_ms"]))
            if host.helper_down_ms is not None:
                # Both values are Android uptime milliseconds: no host clock
                # is mixed in.  This is helper injection -> app receipt.
                delivery_ms.append(float(down["event_time_ms"]
                                         - host.helper_down_ms))
            else:
                # A: only a host-clock baseline is possible.  Keep it clearly
                # labelled as relative (minimum removed), never as Android
                # receipt latency.
                raw = (down["event_time_ms"] / 1.0
                       - host.begin_return_mono * 1000.0)
                relative_start.append(raw)
        rows.append(row)
    if relative_start:
        baseline = min(relative_start)
        for row, raw in zip(rows, relative_start):
            row["relative_start_ms"] = round(raw - baseline, 3)
    # Video metrics over the whole capture window.
    gaps = []
    prev = None
    for frame in video:
        if prev is not None:
            gaps.append((frame["host_mono"] - prev["host_mono"]) * 1000.0)
        prev = frame
    down_latency = []
    up_latency = []
    for row in rows:
        if row.get("android_duration_ms") is None:
            continue
        t_down = row["begin_call_mono"]
        green = next((f for f in video
                      if f["host_mono"] >= t_down
                      and f["green_fraction"] > 0.25), None)
        if green is not None:
            down_latency.append((green["host_mono"] - t_down) * 1000.0)
        t_up = row["begin_call_mono"] + row["requested_ms"] / 1000.0
        black = next((f for f in video
                      if f["host_mono"] >= t_up
                      and f["green_fraction"] < 0.05), None)
        if black is not None:
            up_latency.append((black["host_mono"] - t_up) * 1000.0)
    video_summary = {
        "frames": len(video),
        "duplicates": sum(1 for f in video if f.get("duplicate")),
        "duplicate_fraction": (round(sum(1 for f in video if f.get("duplicate"))
                                     / len(video), 4) if video else None),
        "gaps_ms": _percentiles(gaps),
        "freezes_over_500ms": sum(1 for g in gaps if g > 500.0),
        "response_down_ms": _percentiles(down_latency),
        "response_up_ms": _percentiles(up_latency),
        "response_note": "host call/deadline to first changed decoded frame; "
                         "includes scrcpy encode, network, decode and frame interval",
    }
    return {
        "backend": backend,
        "requested_pulses": len(trace),
        "paired_contacts": n,
        "unmatched": max(0, len(trace) - len(contacts)),
        "contacts_without_up": sum(
            1 for c in contacts
            if c.get("down") and not (c.get("ups") or [])),
        "duration_ms": _percentiles(durations),
        "error_ms": _percentiles(errors),
        "abs_error_ms": _percentiles([abs(e) for e in errors]),
        "overshoot_ms": _percentiles(overshoots),
        "android_callback_ms": _percentiles(callback_ms),
        "host_begin_ms": _percentiles([r.host_begin_ms for r in trace]),
        "host_up_call_ms": _percentiles([r.host_up_call_ms for r in trace]),
        "helper_to_app_down_ms": _percentiles(delivery_ms),
        "relative_start_ms": _percentiles([
            r["relative_start_ms"] for r in rows if "relative_start_ms" in r]),
        "video": video_summary,
        "rows": rows,
    }


def stop_scenarios(serial: str, client: ScrcpyClient, *, jar: Path,
                   max_pulse_ms: int) -> dict:
    """STOP / cancel and local EOF release, measured in the app log."""
    geom = client.grabber.geometry
    geometry = GeometryRef(geom.width, geom.height, geom.geometry_id,
                           client.session_id)
    out: dict = {}
    start_neutral(serial)
    # B: CANCEL (explicit STOP) during a long pulse.
    b = LocalAndroidActuator(serial, jar=jar, max_pulse_ms=max_pulse_ms,
                             ack_timeout_s=1.0)
    b.update_geometry(geometry)
    b.open()
    down = b.begin_hold(300, 300, duration_ms=1500, action_id="stop-b",
                        deadline_mono=time.monotonic() + 3.0, reason="stop_test")
    time.sleep(0.15)
    cancel_sent = time.monotonic()
    up = b.end_hold("stop-b", reason="stop_test")
    cancel_ms = (time.monotonic() - cancel_sent) * 1000.0
    time.sleep(0.3)
    b.close()
    events = pair_events(read_events(serial))
    contact = events[-1] if events else {}
    out["b_stop"] = {
        "down_status": down.status.value,
        "up_status": up.status.value,
        "up_reason": up.reason,
        "host_cancel_call_ms": round(cancel_ms, 3),
        "android_duration_ms": _android_duration(contact),
        "contact_left": _contact_left(contact),
    }
    # B: EOF / transport loss while a pulse is active.  Close stdin only; do
    # not send STOP.  The helper must release locally or at its hard deadline.
    start_neutral(serial)
    b = LocalAndroidActuator(serial, jar=jar, max_pulse_ms=max_pulse_ms,
                             ack_timeout_s=1.0)
    b.update_geometry(geometry)
    b.open()
    down = b.begin_hold(320, 310, duration_ms=1200, action_id="eof-b",
                        deadline_mono=time.monotonic() + 3.0, reason="eof_test")
    time.sleep(0.15)
    kill_mono = time.monotonic()
    proc = b._proc
    if proc is not None and proc.stdin is not None:
        proc.stdin.close()       # simulate the VPS losing the adb stream
    time.sleep(1.0)
    events = pair_events(read_events(serial))
    contact = events[-1] if events else {}
    out["b_eof"] = {
        "down_status": down.status.value,
        "host_kill_mono": kill_mono,
        "android_duration_ms": _android_duration(contact),
        "contact_left": _contact_left(contact),
    }
    try:
        b.close()
    except Exception:
        pass
    # A: host UP during a long pulse.
    start_neutral(serial)
    a = ScrcpyActuator(client, max_pulse_ms=max_pulse_ms)
    a.update_geometry(geometry)
    a.open()
    down = a.begin_hold(340, 320, duration_ms=1500, action_id="stop-a",
                        deadline_mono=time.monotonic() + 3.0,
                        reason="stop_test")
    time.sleep(0.15)
    up = a.end_hold("stop-a", reason="stop_test")
    time.sleep(0.4)
    a.close()
    events = pair_events(read_events(serial))
    contact = events[-1] if events else {}
    out["a_stop"] = {
        "down_status": down.status.value,
        "up_status": up.status.value,
        "android_duration_ms": _android_duration(contact),
        "contact_left": _contact_left(contact),
    }
    return out


def _android_duration(contact: dict) -> float | None:
    down = contact.get("down")
    up = (contact.get("ups") or [None])[-1]
    if not down or not up:
        return None
    return round(float(up["event_time_ms"] - down["event_time_ms"]), 3)


def _contact_left(contact: dict) -> bool:
    down = contact.get("down")
    up = (contact.get("ups") or [None])[-1]
    return bool(down and (up is None or up.get("event") not in ("up", "cancel")))


def transport_loss_a(serial: str, client: ScrcpyClient, *,
                     max_pulse_ms: int, wait_s: float = 1.2) -> dict:
    """Deliberate backend-A control-socket loss while a pulse is down.

    This is a destructive diagnostic for the neutral app only.  It documents
    whether the scrcpy path releases the contact when the VPS link disappears;
    it does not claim to fix it.
    """
    start_neutral(serial)
    geom = client.grabber.geometry
    geometry = GeometryRef(geom.width, geom.height, geom.geometry_id,
                           client.session_id)
    a = ScrcpyActuator(client, max_pulse_ms=max_pulse_ms)
    a.update_geometry(geometry)
    a.open()
    down = a.begin_hold(360, 330, duration_ms=600, action_id="loss-a",
                        deadline_mono=time.monotonic() + 2.0,
                        reason="transport_loss")
    time.sleep(0.12)
    sock = getattr(client, "_control_sock", None)
    close_mono = time.monotonic()
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass
    time.sleep(wait_s)
    events = pair_events(read_events(serial))
    contact = events[-1] if events else {}
    # Probe whether a fresh injection is even accepted after the loss, then
    # recover the device with a system tap if the pointer is stuck.  This is
    # measurement-of-failure, not a workaround presented as backend A safety.
    probe1 = None
    try:
        b = LocalAndroidActuator(serial, jar=ROOT / "artifacts/e04/build/e04touch.jar",
                                 max_pulse_ms=1000, ack_timeout_s=1.0)
        b.update_geometry(geometry)
        b.open()
        probe1 = b.begin_hold(380, 340, duration_ms=80, action_id="loss-probe",
                              deadline_mono=time.monotonic() + 2.0,
                              reason="loss_probe")
        if probe1.ok:
            b.end_hold("loss-probe", reason="loss_probe")
        b.close()
    except Exception as exc:
        probe1 = None
        probe_error = str(exc)
    else:
        probe_error = ""
    adb(serial, "shell", "input", "tap", "500", "500", check=False)
    time.sleep(0.4)
    probe2 = None
    try:
        b = LocalAndroidActuator(serial, jar=ROOT / "artifacts/e04/build/e04touch.jar",
                                 max_pulse_ms=1000, ack_timeout_s=1.0)
        b.update_geometry(geometry)
        b.open()
        probe2 = b.begin_hold(380, 340, duration_ms=80, action_id="loss-probe2",
                              deadline_mono=time.monotonic() + 2.0,
                              reason="loss_probe2")
        if probe2.ok:
            b.end_hold("loss-probe2", reason="loss_probe2")
        b.close()
    except Exception as exc:
        probe2 = None
        probe2_error = str(exc)
    else:
        probe2_error = ""
    adb(serial, "shell", "am", "force-stop", PKG, check=False)
    time.sleep(0.3)
    return {
        "down_status": down.status.value,
        "control_socket_closed": sock is not None,
        "host_close_mono": close_mono,
        "android_duration_ms": _android_duration(contact),
        "contact_left_after_wait": _contact_left(contact),
        "up_present": bool((contact.get("ups") or [])),
        "probe_after_loss": None if probe1 is None else probe1.status.value,
        "probe_error": probe_error,
        "recovery_tap": "adb shell input tap 500 500",
        "probe_after_recovery": None if probe2 is None else probe2.status.value,
        "probe2_error": probe2_error,
        "recovery": "force-stop neutral app after measurement",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--count", type=int, default=20)
    ap.add_argument("--durations", default="80,140,200,300,450")
    ap.add_argument("--gap", type=float, default=0.35)
    ap.add_argument("--backends", default="a,b")
    ap.add_argument("--jar", default=str(ROOT / "artifacts/e04/build/e04touch.jar"))
    ap.add_argument("--max-pulse-ms", type=int, default=2000)
    ap.add_argument("--diag-load", action="store_true")
    ap.add_argument("--settle", type=float, default=0.8,
                    help="seconds to wait before reading the Android log")
    ap.add_argument("--tests", action="store_true",
                    help="run STOP/cancel and B EOF scenarios")
    ap.add_argument("--transport-loss", action="store_true",
                    help="destructive backend-A control-socket loss test")
    args = ap.parse_args()
    if not args.serial:
        print("ERROR: --serial or ANDROID_SERIAL required", file=sys.stderr)
        return 2
    durations = [int(x) for x in args.durations.split(",") if x.strip()]
    out_dir = Path(args.out or (ROOT / "artifacts/e04/physical" /
                                f"ab_{time.strftime('%Y%m%d_%H%M%S')}"))
    out_dir.mkdir(parents=True, exist_ok=True)
    (ROOT / "artifacts/e04/STOP").unlink(missing_ok=True)

    client = ScrcpyClient(serial=args.serial, max_size=1024, max_fps=12,
                          bitrate=900_000).start()
    report: dict = {
        "schema": "petit.e04.v03.ab.v1",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "serial": args.serial,
        "device": adb(args.serial, "shell", "getprop", "ro.product.model").stdout.strip(),
        "android_release": adb(args.serial, "shell", "getprop",
                               "ro.build.version.release").stdout.strip(),
        "android_sdk": adb(args.serial, "shell", "getprop",
                           "ro.build.version.sdk").stdout.strip(),
        "scrcpy": {"width": client.info.width, "height": client.info.height,
                   "max_fps": client.max_fps, "bitrate": client.bitrate},
        "durations_requested_ms": durations,
        "count_per_backend": args.count,
        "backends": {},
        "notes": [
            "Android durations are from MotionEvent.getEventTime() in the receiver.",
            "Host timestamps and Android uptime are separate clock domains.",
            "A relative_start_ms removes the minimum host/Android offset; it is not an absolute latency.",
            "helper_to_app_down_ms is available for B only, in the Android clock domain.",
            "sendall/transport_sent and helper_accepted are not receiver confirmation.",
        ],
    }
    try:
        time.sleep(0.6)
        sampler = VideoSampler(client)
        sampler.start()
        for backend in [b.strip() for b in args.backends.split(",") if b.strip()]:
            start_neutral(args.serial)
            load = None
            if args.diag_load:
                load = DiagnosticLoad(
                    Path(tempfile.gettempdir()) /
                    f"e04_diag_load_{backend}_{os.getpid()}.jsonl")
                load.start()
            video_start = len(sampler.frames)
            trace = run_pulses(args.serial, client, backend,
                               count=args.count, durations=durations,
                               gap_s=args.gap, jar=Path(args.jar),
                               max_pulse_ms=args.max_pulse_ms,
                               video=sampler, diag_load=load)
            time.sleep(args.settle)
            events = read_events(args.serial)
            # Wait for the sampler to see the final frames.
            time.sleep(0.3)
            report["backends"][backend] = analyze_backend(
                backend, trace, events, list(sampler.frames[video_start:]))
            report["backends"][backend]["host_trace"] = [r.as_dict() for r in trace]
            report["backends"][backend]["android_events"] = events
            if load is not None:
                load.close()
                report["backends"][backend]["diagnostic_load"] = {
                    "lines": load.written,
                    "file": "temporary; not retained as evidence",
                }
                try:
                    load.path.unlink(missing_ok=True)
                except OSError:
                    pass
                report["backends"][backend]["duration_ms_with_load"] = (
                    report["backends"][backend]["duration_ms"])
        sampler.close()
        if args.tests:
            report["stop_scenarios"] = stop_scenarios(
                args.serial, client, jar=Path(args.jar),
                max_pulse_ms=args.max_pulse_ms)
        if args.transport_loss:
            report["transport_loss_a"] = transport_loss_a(
                args.serial, client, max_pulse_ms=args.max_pulse_ms)
    finally:
        try:
            client.close()
        except Exception:
            pass
        # Leave the tablet on the neutral app, with no pending contact.
        try:
            adb(args.serial, "shell", "am", "force-stop", PKG, check=False)
        except Exception:
            pass
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    (out_dir / "ab_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    # Keep the raw event log and host trace as separate original evidence.
    for backend, payload in report["backends"].items():
        (out_dir / f"android_events_{backend}.jsonl").write_text(
            "\n".join(json.dumps(e, sort_keys=True)
                      for e in payload.get("android_events", [])) + "\n",
            encoding="utf-8")
        (out_dir / f"host_trace_{backend}.jsonl").write_text(
            "\n".join(json.dumps(e, sort_keys=True)
                      for e in payload.get("host_trace", [])) + "\n",
            encoding="utf-8")
        payload.pop("android_events", None)
        payload.pop("host_trace", None)
    (out_dir / "ab_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(json.dumps({k: {kk: vv for kk, vv in v.items()
                          if kk in ("paired_contacts", "duration_ms",
                                    "abs_error_ms", "overshoot_ms", "video")}
                      for k, v in report["backends"].items()},
                     indent=2))
    print(f"\nreport: {out_dir / 'ab_report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())