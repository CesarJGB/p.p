"""Minimal scrcpy client: H.264 video capture + touch control over ADB.

Protocol pinned to **scrcpy-server 5.0.1**; framing and flags are parsed by
:mod:`petit.protocol` and contrasted with upstream ``app/src/demuxer.c`` and
``server/.../device/Streamer.java``.  Decoding is done by PyAV with an explicit
microsecond time base (see :mod:`petit.video`).  The old FFmpeg subprocess that
borrowed ``_last_pts_seen`` for whatever frame happened to be ready has been
removed: it could not prove PTS-to-frame identity.

  * video socket  -> H.264 elementary stream, 12-byte header + payload
  * control socket -> low-latency touch/key injection

The client never runs a global process kill.  Its device-side jar and server
PID are scoped by a random, per-session ``scid``; cleanup only targets that
``scid`` and verifies ``/proc/<pid>/cmdline`` before sending a signal.
"""
from __future__ import annotations

import collections
import os
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .protocol import (
    ACTION_DOWN,
    ACTION_MOVE,
    ACTION_UP,
    CODEC_H264,
    MSG_BACK_OR_SCREEN_ON,
    MSG_KEYCODE,
    MSG_TOUCH,
    ProtocolError,
    parse_codec_id,
    parse_video_header,
)
from .video import (
    CaptureUnavailable,
    FrameGrabber,
    FramePacket,
    STREAM_EOF,
    STREAM_FORMAT_ERROR,
    STREAM_LIVE,
    STREAM_LOST,
    STREAM_RECONFIGURING,
    STREAM_STARTING,
)

SCRCPY_RELEASE = Path.home() / "tools" / "scrcpy-linux-x86_64-v5.0.1"
SERVER_JAR = SCRCPY_RELEASE / "scrcpy-server"
SC_VERSION = "5.0.1"
#: Legacy shared path.  New sessions use a per-scid path in /data/local/tmp;
#: the constant is kept so old diagnostics can still refer to the pinned jar.
DEVICE_JAR = "/data/local/tmp/scrcpy-server.jar"

# --- control message types (enum order in app/src/control_msg.h) -----------
MSG_TEXT = 1
MSG_SCROLL = 3

# --- android keycodes ------------------------------------------------------
KEY_BACK = 4
KEY_HOME = 3
KEY_APP_SWITCH = 187

#: Longest time a touch path waits for the first decoded frame before failing.
FIRST_FRAME_TIMEOUT_S = 15.0


@dataclass(frozen=True)
class VideoInfo:
    codec_id: int
    width: int
    height: int

    @property
    def codec(self) -> str:
        return {0x68323634: "h264", 0x68323635: "h265", 0x00000001: "av1"}.get(
            self.codec_id, f"unknown(0x{self.codec_id:08x})"
        )

    def as_dict(self) -> dict:
        return {"codec_id": f"0x{self.codec_id:08x}", "codec": self.codec,
                "width": self.width, "height": self.height}


class AdbError(RuntimeError):
    pass


class VideoStreamError(AdbError):
    """The video stream ended or violated the protocol."""


def adb(*args: str, serial: str | None = None, timeout: float = 60.0,
        check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise AdbError(
            f"adb {' '.join(args)} failed rc={proc.returncode}: "
            f"{proc.stderr.decode('utf-8', 'replace')[:400]}"
        )
    return proc


def device_uptime_s(serial: str | None) -> float:
    """Diagnostic only: seconds since boot on the device clock.

    Never used for frame age or deadlines.  Android's uptime and the VPS
    ``CLOCK_MONOTONIC`` are different epochs; E01 does not mix them.
    """
    out = adb("shell", "cat", "/proc/uptime", serial=serial).stdout.decode().split()
    return float(out[0])


class ScrcpyClient:
    """Capture + control session with the device, entirely headless."""

    def __init__(
        self,
        serial: str | None = None,
        *,
        max_size: int = 1280,
        max_fps: int = 12,
        bitrate: int = 1_500_000,
        scid: int | None = None,
        log_level: str = "info",
    ) -> None:
        self.serial = serial
        self.max_size = max_size
        self.max_fps = max_fps
        self.bitrate = bitrate
        # A random scid is both the scrcpy abstract-socket name and the
        # cooperative device-side session token.  It avoids the historical
        # fixed 0x0AB1E collision between two clients.
        self.scid = (secrets.randbelow(0x7FFFFFFF - 1) + 1
                     if scid is None else int(scid))
        self.session_id = f"s-{uuid4_hex()}"
        self.device_jar = f"/data/local/tmp/petit-scrcpy-{self.scid:08x}.jar"
        self.log_level = log_level
        self.info: VideoInfo | None = None
        self.grabber: FrameGrabber | None = None
        self._video_sock: socket.socket | None = None
        self._control_sock: socket.socket | None = None
        self._server_proc: subprocess.Popen | None = None
        self._net_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._port = 0
        self._control_lock = threading.Lock()
        self._active_hold_geometry = None
        self._stream_state = STREAM_STARTING
        self._stream_invalid_reason: str | None = None
        self.packets = 0
        self.config_packets = 0
        self.keyframes = 0
        self.bytes_rx = 0
        self.resizes = 0
        self.started_at = 0.0
        self._packet_log: collections.deque[tuple[float, int]] = collections.deque(maxlen=600)
        self._server_stderr: list[str] = []
        self._last_packet_mono: float | None = None
        self._started_once = False

    # ---------------------------------------------------------------- setup
    def _scid_pattern(self) -> str:
        # [a]pp_process avoids pgrep matching its own command line.
        return f"[a]pp_process.*com.genymobile.scrcpy.Server.*scid={self.scid:08x}"

    def _session_pids(self) -> list[int]:
        """Return device PIDs that belong to this scid, never to another one."""
        proc = adb("shell", "pgrep", "-f", self._scid_pattern(),
                   serial=self.serial, check=False, timeout=20)
        if proc.returncode not in (0, 1):
            return []
        pids: list[int] = []
        for token in proc.stdout.decode("utf-8", "replace").split():
            try:
                pids.append(int(token))
            except ValueError:
                continue
        return pids

    def kill_session_servers(self, *, wait_s: float = 6.0) -> None:
        """Stop only the device server owned by this session's scid.

        The official server calls ``setsid()``, so killing the local ``adb
        shell`` client is not enough.  A global process-name kill could hit an
        unrelated scrcpy session.  Here each PID is read from ``pgrep``
        restricted to our random scid, its ``/proc/<pid>/cmdline`` is verified,
        and only that PID receives ``kill -TERM``.
        """
        for pid in self._session_pids():
            cmdline = adb("shell", "cat", f"/proc/{pid}/cmdline",
                          serial=self.serial, check=False, timeout=20)
            text = cmdline.stdout.decode("utf-8", "replace")
            if f"scid={self.scid:08x}" not in text:
                continue
            adb("shell", "kill", "-TERM", str(pid), serial=self.serial,
                check=False, timeout=20)
        deadline = time.monotonic() + max(0.0, wait_s)
        while time.monotonic() < deadline:
            if not self._session_pids():
                return
            time.sleep(0.2)

    def _pick_port(self) -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def start(self, *, wait_first_frame_s: float = FIRST_FRAME_TIMEOUT_S) -> "ScrcpyClient":
        if self._started_once:
            # A restarted client is a new temporal epoch; never reuse the old
            # session identity or its relative PTS origin.
            self.session_id = f"s-{uuid4_hex()}"
            self.packets = self.config_packets = self.keyframes = self.bytes_rx = 0
            self.resizes = 0
            self._stop.clear()
        self._started_once = True
        if not SERVER_JAR.is_file():
            raise AdbError(f"missing scrcpy-server: {SERVER_JAR}")
        adb("push", str(SERVER_JAR), self.device_jar, serial=self.serial)
        # A previous crash may have left our own scid bound; do not touch any
        # other scid.
        self.kill_session_servers()

        self._port = self._pick_port()
        abstract = f"scrcpy_{self.scid:08x}"
        adb("forward", f"tcp:{self._port}", f"localabstract:{abstract}", serial=self.serial)

        params = [
            "CLASSPATH=" + self.device_jar,
            "app_process", "/", "com.genymobile.scrcpy.Server", SC_VERSION,
            f"scid={self.scid:08x}",
            f"log_level={self.log_level}",
            "video=true", "audio=false", "control=true",
            "video_codec=h264",
            f"max_size={self.max_size}",
            f"max_fps={self.max_fps}",
            f"video_bit_rate={self.bitrate}",
            "tunnel_forward=true",
            "send_device_meta=false",
            "send_dummy_byte=false",
            "send_frame_meta=true",
            "send_stream_meta=true",
            "cleanup=false",
            "power_on=false",
        ]
        info: VideoInfo | None = None
        for attempt in range(3):
            self._launch_server(params)
            try:
                info = self._handshake(timeout=15)
                break
            except AdbError as exc:
                self._stop_server()
                if attempt == 2:
                    raise AdbError(f"could not attach to scrcpy-server: {exc}") from exc
                time.sleep(0.6)
        assert info is not None
        self.info = info

        self.grabber = FrameGrabber(info.width, info.height,
                                    session_id=self.session_id)
        self.started_at = time.monotonic()
        self._stream_state = STREAM_STARTING
        self._stream_invalid_reason = None

        assert self._video_sock is not None
        self._video_sock.settimeout(None)
        self._net_thread = threading.Thread(target=self._net_loop, daemon=True,
                                           name="scrcpy-video")
        self._net_thread.start()

        deadline = time.monotonic() + max(0.1, wait_first_frame_s)
        while time.monotonic() < deadline:
            if self.grabber.is_ready:
                self._stream_state = STREAM_LIVE
                return self
            if self.grabber.state in (STREAM_EOF, STREAM_LOST, STREAM_FORMAT_ERROR):
                raise VideoStreamError(
                    f"video decoder failed before first frame: "
                    f"{self.grabber.invalid_reason}")
            if self._server_proc is not None and self._server_proc.poll() is not None:
                err = (self._server_proc.stderr.read() or b"").decode("utf-8", "replace")
                raise AdbError(f"scrcpy-server exited: {err[-600:]}")
            time.sleep(0.02)
        raise AdbError(f"no first frame within {wait_first_frame_s}s")

    def _drain_server_stderr(self) -> None:
        proc = self._server_proc
        if proc is None or proc.stderr is None:
            return
        for line in iter(proc.stderr.readline, b""):
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                self._server_stderr.append(text)

    def _launch_server(self, params: list[str]) -> None:
        self._server_stderr = []
        self._server_proc = subprocess.Popen(
            (["adb"] + (["-s", self.serial] if self.serial else []))
            + ["shell"] + params,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        threading.Thread(target=self._drain_server_stderr, daemon=True,
                         name="scrcpy-server-log").start()

    def _stop_server(self) -> None:
        proc = self._server_proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._server_proc = None
        try:
            self.kill_session_servers(wait_s=4.0)
        except Exception:
            pass
        try:
            adb("shell", "rm", "-f", self.device_jar, serial=self.serial,
                check=False, timeout=20)
        except Exception:
            pass

    def _handshake(self, timeout: float = 25.0) -> VideoInfo:
        """Open the video+control sockets and read the stream header.

        `adb forward` accepts the local TCP connection even before the device
        side is listening, so a connect() can succeed on a socket that is
        immediately closed. Retry the whole pair until real bytes arrive.

        The server accepts every socket (video, then control) before it starts
        streaming, so both connections must be open before reading the header.
        """
        deadline = time.monotonic() + timeout
        last_error = "unknown"
        attempt = 0
        while time.monotonic() < deadline:
            attempt += 1
            video = control = None
            try:
                video = self._connect_retry(timeout=5.0)
                video.settimeout(6.0)
                control = self._connect_retry(timeout=5.0)
                control.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                codec_raw = self._recv_from(video, 4)
                codec_id = parse_codec_id(codec_raw)
                if codec_id != CODEC_H264:
                    raise ProtocolError(
                        f"expected H.264 (0x{CODEC_H264:08x}), got 0x{codec_id:08x}")
                header = parse_video_header(self._recv_from(video, 12))
                if not header.is_session:
                    raise ProtocolError("first video header is not a session packet")
                self._video_sock = video
                self._control_sock = control
                return VideoInfo(codec_id, int(header.width), int(header.height))
            except (OSError, AdbError, ProtocolError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                for sock in (video, control):
                    try:
                        if sock:
                            sock.close()
                    except OSError:
                        pass
                if os.environ.get("PETIT_DEBUG"):
                    print(f"[debug] attempt {attempt}: {last_error} "
                          f"server_poll={self._server_proc.poll() if self._server_proc else 'n/a'} "
                          f"stderr={self._server_stderr[-4:]}", file=sys.stderr)
                if self._server_proc is not None and self._server_proc.poll() is not None:
                    raise AdbError(
                        "scrcpy-server exited: " + " | ".join(self._server_stderr[-6:])
                    ) from exc
                time.sleep(0.4)
        raise AdbError(
            f"handshake failed after {attempt} attempts ({last_error}); "
            f"server log: {' | '.join(self._server_stderr[-6:])}"
        )

    def _connect_retry(self, timeout: float = 20.0) -> socket.socket:
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                s = socket.create_connection(("127.0.0.1", self._port), timeout=3.0)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return s
            except OSError as exc:  # server not listening yet
                last = exc
                time.sleep(0.15)
        raise AdbError(f"cannot connect to scrcpy server: {last}")

    @staticmethod
    def _recv_from(sock: socket.socket, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            chunk = sock.recv(n - len(out))
            if not chunk:
                raise AdbError("socket closed before header")
            out += chunk
        return bytes(out)

    # ---------------------------------------------------------------- stream
    def _net_loop(self) -> None:
        sock = self._video_sock
        grabber = self.grabber
        assert sock is not None and grabber is not None
        try:
            while not self._stop.is_set():
                header_raw = self._recv_n(sock, 12)
                if header_raw is None:
                    self._invalidate_stream("video_socket_eof")
                    break
                try:
                    header = parse_video_header(header_raw)
                except ProtocolError as exc:
                    self._invalidate_stream(f"invalid_video_header: {exc}")
                    break
                if header.is_session:
                    self._on_session_header(header)
                    continue
                assert header.size is not None
                data = self._recv_n(sock, header.size)
                if data is None:
                    self._invalidate_stream("video_socket_eof_mid_payload")
                    break
                recv_mono = time.monotonic()
                self.bytes_rx += header.size
                self.packets += 1
                self._last_packet_mono = recv_mono
                if header.config:
                    self.config_packets += 1
                elif header.keyframe:
                    self.keyframes += 1
                self._packet_log.append((recv_mono, header.size))
                if not grabber.feed(
                    data,
                    pts_us=header.pts_us,
                    recv_mono=recv_mono,
                    keyframe=header.keyframe,
                    config=header.config,
                    packet_seq=self.packets,
                ):
                    self._invalidate_stream("decoder_rejected_packet")
                    break
        except OSError as exc:
            self._invalidate_stream(f"video_socket_error: {exc}")
        except Exception as exc:  # pragma: no cover - defensive
            self._invalidate_stream(f"video_loop_error: {exc}")
        finally:
            if not self._stop.is_set() and self._stream_state not in (
                    STREAM_EOF, STREAM_LOST, STREAM_FORMAT_ERROR):
                self._invalidate_stream("video_loop_ended")

    def _on_session_header(self, header) -> None:
        """Handle a scrcpy session/resize packet."""
        if self.info is None:
            return
        new_w, new_h = int(header.width), int(header.height)
        if (new_w, new_h) == (self.info.width, self.info.height):
            # Same size: no geometry generation change, but keep the latest
            # session metadata (e.g. client_resized) visible.
            return
        self.info = VideoInfo(self.info.codec_id, new_w, new_h)
        self.resizes += 1
        self._stream_state = STREAM_RECONFIGURING
        self._stream_invalid_reason = "resize"
        if self.grabber is not None:
            self.grabber.reconfigure(new_w, new_h, reason="resize")

    def _invalidate_stream(self, reason: str) -> None:
        if (self._stream_state in (STREAM_EOF, STREAM_LOST, STREAM_FORMAT_ERROR)
                and self._stream_invalid_reason is not None):
            return
        reason_text = str(reason)
        if "eof" in reason_text or reason_text == "stream_eof":
            state = STREAM_EOF
        elif any(token in reason_text for token in
                 ("format", "invalid", "decoder", "header")):
            state = STREAM_FORMAT_ERROR
        else:
            state = STREAM_LOST
        self._stream_state = state
        self._stream_invalid_reason = reason_text
        if self.grabber is not None:
            self.grabber.invalidate(reason_text, terminal=True)

    def _recv_n(self, sock: socket.socket, n: int) -> bytes | None:
        out = bytearray()
        while len(out) < n:
            try:
                chunk = sock.recv(n - len(out))
            except OSError:
                return None
            if not chunk:
                return None
            out += chunk
        return bytes(out)

    # ---------------------------------------------------------------- input
    def _send_control(self, payload: bytes) -> None:
        sock = self._control_sock
        if sock is None:
            raise CaptureUnavailable("control socket not connected",
                                     session_id=self.session_id)
        with self._control_lock:
            sock.sendall(payload)

    def _require_geometry(self, max_age_s: float | None = None):
        if self.grabber is None:
            raise CaptureUnavailable("capture not started", session_id=self.session_id,
                                     state=self.stream_state)
        return self.grabber.actionable_frame(max_age_s=max_age_s).geometry_id

    def _geometry_for_touch(self):
        """Return the live geometry object, or raise without side effects."""
        if self.grabber is None:
            raise CaptureUnavailable("capture not started", session_id=self.session_id,
                                     state=self.stream_state)
        pkt = self.grabber.actionable_frame()
        return self.grabber.geometry

    def _touch(self, action: int, x: float, y: float, *, pointer_id: int = 0,
               pressure: float = 1.0, geometry=None) -> None:
        geom = geometry if geometry is not None else self._geometry_for_touch()
        sx = int(max(0, min(geom.width - 1, round(x))))
        sy = int(max(0, min(geom.height - 1, round(y))))
        payload = struct.pack(
            ">BBQiiHHHII",
            MSG_TOUCH, action, pointer_id, sx, sy,
            geom.width, geom.height,
            int(round(max(0.0, min(1.0, pressure)) * 65535)),
            0, 0,
        )
        self._send_control(payload)

    def tap(self, x: float, y: float, *, hold_s: float = 0.06) -> None:
        # Capture one geometry for DOWN and UP.  If a resize happens during the
        # hold, the UP still uses the dimensions that created the contact; the
        # next action is blocked by the geometry gate.
        geom = self._geometry_for_touch()
        self._touch(ACTION_DOWN, x, y, geometry=geom)
        if hold_s > 0:
            time.sleep(hold_s)
        self._touch(ACTION_UP, x, y, pressure=0.0, geometry=geom)

    def swipe(self, x1: float, y1: float, x2: float, y2: float, *,
              duration_s: float = 0.30, steps: int = 12) -> None:
        """Linear drag from A to B, keeping one pointer down the whole time."""
        steps = max(2, steps)
        geom = self._geometry_for_touch()
        self._touch(ACTION_DOWN, x1, y1, geometry=geom)
        t0 = time.monotonic()
        for i in range(1, steps + 1):
            target = t0 + duration_s * i / steps
            now = time.monotonic()
            if target > now:
                time.sleep(target - now)
            f = i / steps
            self._touch(ACTION_MOVE, x1 + (x2 - x1) * f, y1 + (y2 - y1) * f,
                        geometry=geom)
        self._touch(ACTION_UP, x2, y2, pressure=0.0, geometry=geom)

    def hold_start(self, x: float, y: float) -> None:
        geom = self._geometry_for_touch()
        self._active_hold_geometry = geom
        self._touch(ACTION_DOWN, x, y, geometry=geom)

    def hold_move(self, x: float, y: float) -> None:
        geom = self._active_hold_geometry or self._geometry_for_touch()
        self._touch(ACTION_MOVE, x, y, geometry=geom)

    def hold_end(self, x: float, y: float) -> None:
        # Release must not depend on the stream still being valid.
        geom = self._active_hold_geometry
        if geom is None:
            try:
                geom = self._geometry_for_touch()
            except CaptureUnavailable:
                if self.info is None:
                    raise
                geom = self.info
        self._touch(ACTION_UP, x, y, pressure=0.0, geometry=geom)
        self._active_hold_geometry = None

    def key(self, keycode: int, *, action: int = ACTION_DOWN) -> None:
        self._send_control(struct.pack(">BBIII", MSG_KEYCODE, action, keycode, 0, 0))

    def key_tap(self, keycode: int) -> None:
        self.key(keycode, action=ACTION_DOWN)
        self.key(keycode, action=ACTION_UP)

    def back(self) -> None:
        self._send_control(struct.pack(">BB", MSG_BACK_OR_SCREEN_ON, ACTION_DOWN))
        self._send_control(struct.pack(">BB", MSG_BACK_OR_SCREEN_ON, ACTION_UP))

    # ---------------------------------------------------------------- misc
    @property
    def stream_state(self) -> str:
        if self.grabber is not None:
            state = self.grabber.state
            if state != STREAM_STARTING:
                return state
        return self._stream_state

    @property
    def capture_ready(self) -> bool:
        if self.grabber is None or self.info is None:
            return False
        geom = self.grabber.geometry
        pkt = self.grabber.latest_frame(consume=False)
        return (self.grabber.is_ready and pkt is not None and pkt.time_valid
                and pkt.geometry_id == geom.geometry_id
                and geom.width == self.info.width
                and geom.height == self.info.height)

    def frame(self, *, max_age_s: float | None = None) -> np.ndarray | None:
        if self.grabber is None:
            return None
        pkt = self.grabber.latest_frame(max_age_s=max_age_s, consume=False)
        return None if pkt is None else pkt.img

    def latest_frame(self, *, max_age_s: float | None = None,
                     consume: bool = True) -> FramePacket | None:
        if self.grabber is None:
            return None
        return self.grabber.latest_frame(max_age_s=max_age_s, consume=consume)

    def frame_packet(self, *, max_age_s: float | None = None) -> FramePacket | None:
        """Rich, immutable frame for E01 consumers (records consumption)."""
        return self.latest_frame(max_age_s=max_age_s, consume=True)

    def wait_frame_packet(self, *, timeout: float = 3.0,
                          after_seq: int = 0) -> FramePacket | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pkt = self.frame_packet()
            if pkt is not None and pkt.seq > after_seq:
                return pkt
            time.sleep(0.005)
        return None

    def packet(self) -> tuple[np.ndarray | None, int, int, float]:
        """Legacy tuple.

        New code must use :meth:`frame_packet`; this tuple retains integer PTS
        as ``0`` when unknown and therefore cannot express temporal identity.
        """
        if self.grabber is None:
            return None, 0, 0, 0.0
        return self.grabber.latest_packet()

    def wait_frame(self, *, timeout: float = 3.0, after_seq: int = 0) -> tuple[np.ndarray | None, int]:
        pkt = self.wait_frame_packet(timeout=timeout, after_seq=after_seq)
        if pkt is None:
            return None, after_seq
        return pkt.img, pkt.seq

    def e2e_latency_s(self) -> float | None:
        """Not measured: the VPS and Android clocks are not synchronized.

        The old implementation subtracted a single ``/proc/uptime`` reading
        plus a raw PTS, which mixed both clocks and claimed a precision it did
        not have.  E01 deliberately returns ``None``; use the monotonic
        ``recv_mono`` / ``decode_mono`` fields for intervals.
        """
        return None

    def stats(self) -> dict:
        elapsed = max(1e-6, time.monotonic() - self.started_at) if self.started_at else 0.0
        grab = self.grabber.snapshot() if self.grabber else {}
        return {
            "session_id": self.session_id,
            "scid": f"{self.scid:08x}",
            "elapsed_s": round(elapsed, 3),
            "stream_state": self.stream_state,
            "capture_ready": self.capture_ready,
            "stream_invalid_reason": self._stream_invalid_reason,
            "resizes": self.resizes,
            "packets": self.packets,
            "config_packets": self.config_packets,
            "keyframes": self.keyframes,
            "bytes_rx": self.bytes_rx,
            "kbps": round(self.bytes_rx * 8 / 1000 / elapsed, 1) if elapsed else 0.0,
            "decoded_frames": grab.get("decoded", 0),
            "decode_fps": round(grab.get("decoded", 0) / elapsed, 2) if elapsed else 0.0,
            "e2e_latency_s": None,
            "e2e_latency_status": "clock_domain_unverified",
            "clock_domain": {
                "intervals": "host CLOCK_MONOTONIC",
                "pts": "Android MediaCodec microseconds (relative per epoch)",
                "absolute": "not measured",
            },
            "video": (f"{self.info.width}x{self.info.height} {self.info.codec}"
                      if self.info else None),
            "geometry": grab.get("geometry"),
            "frames": grab.get("metrics"),
            "last_packet_mono": self._last_packet_mono,
        }

    def close(self) -> None:
        self._stop.set()
        for sock in (self._video_sock, self._control_sock):
            try:
                if sock:
                    sock.close()
            except OSError:
                pass
        self._video_sock = None
        self._control_sock = None
        if self.grabber:
            self.grabber.close()
        try:
            self._stop_server()
        except Exception:
            pass
        if self._port:
            adb("forward", "--remove", f"tcp:{self._port}", serial=self.serial, check=False)

    def __enter__(self) -> "ScrcpyClient":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()


def uuid4_hex() -> str:
    import uuid
    return uuid.uuid4().hex[:12]