"""Minimal scrcpy client: H.264 video capture + touch control over ADB.

Why not `scrcpy` itself? scrcpy is a GUI-oriented program. We only need the
device-side streamer (`scrcpy-server`) plus its two sockets:

  * video socket  -> H.264 elementary stream (decoded locally by ffmpeg)
  * control socket -> low-latency touch/key injection (~1 RTT, no per-tap
    `adb shell input` process spawn)

Wire protocol (scrcpy 5.0.1, verified against upstream sources
`app/src/demuxer.c`, `app/src/control_msg.c`, `server/.../Streamer.java`):

  video: [codec_id u32be] [session packet: 12B] [packet: 12B header + payload]...
     session packet = 1<<63 | width u32be | height u32be ... (header[4:8],[8:12])
     media packet   = pts_flags u64be (bit63 session, bit62 config, bit61 key)
                      size u32be, then `size` bytes of H.264 (annex-b)

  control: 1 byte type + payload, big endian
     touch event (32B) = type 2 | action u8 | pointer_id u64 | x i32 | y i32
                         | screen_w u16 | screen_h u16 | pressure u16fp
                         | action_button u32 | buttons u32

No GUI toolkit, no X server, no v4l2 loopback required.
"""
from __future__ import annotations

import collections
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SCRCPY_RELEASE = Path.home() / "tools" / "scrcpy-linux-x86_64-v5.0.1"
SERVER_JAR = SCRCPY_RELEASE / "scrcpy-server"
SC_VERSION = "5.0.1"
DEVICE_JAR = "/data/local/tmp/scrcpy-server.jar"

# --- control message types (enum order in app/src/control_msg.h) -----------
MSG_KEYCODE = 0
MSG_TEXT = 1
MSG_TOUCH = 2
MSG_SCROLL = 3
MSG_BACK_OR_SCREEN_ON = 4

ACTION_DOWN = 0
ACTION_UP = 1
ACTION_MOVE = 2

# --- android keycodes ------------------------------------------------------
KEY_BACK = 4
KEY_HOME = 3
KEY_APP_SWITCH = 187


@dataclass
class VideoInfo:
    codec_id: int
    width: int
    height: int

    @property
    def codec(self) -> str:
        return {0x68323634: "h264", 0x68323635: "h265", 0x00000001: "av1"}.get(
            self.codec_id, f"unknown(0x{self.codec_id:08x})"
        )


class AdbError(RuntimeError):
    pass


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
    """Seconds since boot, using the device's monotonic clock (CLOCK_MONOTONIC)."""
    out = adb("shell", "cat", "/proc/uptime", serial=serial).stdout.decode().split()
    return float(out[0])


class FrameGrabber:
    """Decodes the H.264 stream in a subprocess and keeps only the newest frame.

    `latest()` never returns a frame older than what the network already
    delivered: the decoder thread overwrites a single slot, so the consumer
    always sees the most recent image. No accumulation of delay.
    """

    def __init__(self, width: int, height: int, *, threads: int = 2,
                 ffmpeg_bin: str = "ffmpeg") -> None:
        self.width = width
        self.height = height
        self.frame_bytes = width * height * 3
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._seq = 0
        self._pts_us = 0
        self._arrived_at = 0.0
        self._stop = threading.Event()
        self._stderr: collections.deque[str] = collections.deque(maxlen=40)
        self.decoded_frames = 0
        self._last_pts_seen = 0

        # NOTE: `-fflags nobuffer` makes the raw h264 demuxer emit *nothing* on a
        # pipe (measured: 0 bytes out), so it is deliberately not used here.
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error",
            "-probesize", "64", "-analyzeduration", "0",
            "-flags", "low_delay",
            "-f", "h264", "-i", "pipe:0",
            "-an", "-f", "rawvideo", "-pix_fmt", "bgr24", "-vsync", "0",
            "-threads", str(threads),
            "pipe:1",
        ]
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                       name="ffmpeg-decode")
        self._reader.start()
        self._err_thread = threading.Thread(target=self._drain_stderr, daemon=True,
                                            name="ffmpeg-err")
        self._err_thread.start()

    def _drain_stderr(self) -> None:
        assert self._proc.stderr is not None
        for line in iter(self._proc.stderr.readline, b""):
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                self._stderr.append(text)

    def _read_loop(self) -> None:
        assert self._proc.stdout is not None
        buf = bytearray(self.frame_bytes)
        view = memoryview(buf)
        got = 0
        while not self._stop.is_set():
            try:
                n = self._proc.stdout.readinto(view[got:])
            except (ValueError, OSError):
                break
            if not n:
                break
            got += n
            if got >= self.frame_bytes:
                frame = np.frombuffer(buf, dtype=np.uint8).reshape(
                    self.height, self.width, 3
                ).copy()
                with self._lock:
                    self._frame = frame
                    self._seq += 1
                    self._pts_us = self._last_pts_seen
                    self._arrived_at = time.time()
                    self.decoded_frames += 1
                got = 0
        self._stop.set()

    def feed(self, data: bytes) -> None:
        stdin = self._proc.stdin
        if stdin is None:
            return
        try:
            stdin.write(data)
            stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            self._stop.set()

    def note_pts(self, pts_us: int) -> None:
        self._last_pts_seen = pts_us

    def latest(self, *, max_age_s: float | None = None) -> tuple[np.ndarray | None, int]:
        with self._lock:
            frame = self._frame
            seq = self._seq
            if frame is not None and max_age_s is not None:
                if time.time() - self._arrived_at > max_age_s:
                    return None, seq
        return frame, seq

    def latest_packet(self) -> tuple[np.ndarray | None, int, int, float]:
        """Atomic (frame, seq, pts_us, arrived_at) so age and frame match.

        `arrived_at` is the host wall clock when the decoder finished this exact
        frame; `pts_us` is the device-side capture timestamp carried in the
        scrcpy packet.  Using both avoids pairing a frame with the arrival time
        of a newer/older one.
        """
        with self._lock:
            return self._frame, self._seq, self._pts_us, self._arrived_at

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "seq": self._seq,
                "decoded": self.decoded_frames,
                "pts_us": self._pts_us,
                "arrived_at": self._arrived_at,
                "stderr": list(self._stderr),
            }

    def close(self) -> None:
        self._stop.set()
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=5)
        except Exception:
            self._proc.kill()


class ScrcpyClient:
    """Capture + control session with the device, entirely headless."""

    def __init__(
        self,
        serial: str | None = None,
        *,
        max_size: int = 1280,
        max_fps: int = 12,
        bitrate: int = 1_500_000,
        scid: int = 0x0AB1E,
        log_level: str = "info",
    ) -> None:
        self.serial = serial
        self.max_size = max_size
        self.max_fps = max_fps
        self.bitrate = bitrate
        self.scid = scid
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
        self.packets = 0
        self.config_packets = 0
        self.keyframes = 0
        self.bytes_rx = 0
        self.started_at = 0.0
        self.clock_offset_s = 0.0  # host_time - device_uptime
        self._packet_log: collections.deque[tuple[float, int]] = collections.deque(maxlen=600)
        self._server_stderr: list[str] = []

    # ---------------------------------------------------------------- setup
    def kill_stale_servers(self, *, wait_s: float = 6.0) -> None:
        """Kill device-side servers and wait until the abstract socket is free.

        `pkill` returns before the JVM has actually exited, and the abstract
        socket name stays bound until then. Starting a new server without
        waiting yields "Address already in use" and a closed video socket.
        """
        adb("shell", "pkill -f com.genymobile.scrcpy.Server", serial=self.serial,
            check=False, timeout=20)
        deadline = time.time() + wait_s
        while time.time() < deadline:
            proc = adb("shell", "pgrep -f com.genymobile.scrcpy.Server",
                       serial=self.serial, check=False, timeout=20)
            if proc.returncode != 0 or not proc.stdout.strip():
                return
            time.sleep(0.2)

    def _pick_port(self) -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def start(self, *, wait_first_frame_s: float = 15.0) -> "ScrcpyClient":
        if not SERVER_JAR.is_file():
            raise AdbError(f"missing scrcpy-server: {SERVER_JAR}")
        adb("push", str(SERVER_JAR), DEVICE_JAR, serial=self.serial)
        # A killed local adb client leaves the device-side server running and
        # holding the abstract socket; clear any stale instance first.
        self.kill_stale_servers()

        self._port = self._pick_port()
        abstract = f"scrcpy_{self.scid:08x}"
        adb("forward", f"tcp:{self._port}", f"localabstract:{abstract}", serial=self.serial)

        params = [
            "CLASSPATH=" + DEVICE_JAR,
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
                # A failed handshake makes the server exit; relaunch and retry.
                self._stop_server()
                if attempt == 2:
                    raise AdbError(f"could not attach to scrcpy-server: {exc}") from exc
                time.sleep(0.6)
        assert info is not None
        self.info = info
        width, height = info.width, info.height

        self.grabber = FrameGrabber(width, height)
        self.started_at = time.time()
        # clock sync for true end-to-end latency measurement
        t0 = time.time()
        uptime = device_uptime_s(self.serial)
        self.clock_offset_s = t0 - uptime

        self._video_sock.settimeout(None)
        self._net_thread = threading.Thread(target=self._net_loop, daemon=True,
                                           name="scrcpy-video")
        self._net_thread.start()

        deadline = time.time() + wait_first_frame_s
        while time.time() < deadline:
            frame, _ = self.grabber.latest()
            if frame is not None:
                return self
            if self._server_proc.poll() is not None:
                err = (self._server_proc.stderr.read() or b"").decode("utf-8", "replace")
                raise AdbError(f"scrcpy-server exited: {err[-600:]}")
            time.sleep(0.05)
        raise AdbError("no first frame within timeout")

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
        self.kill_stale_servers(wait_s=4.0)

    def _handshake(self, timeout: float = 25.0) -> VideoInfo:
        """Open the video+control sockets and read the stream header.

        `adb forward` accepts the local TCP connection even before the device
        side is listening, so a connect() can succeed on a socket that is
        immediately closed. Retry the whole pair until real bytes arrive.

        The server accepts every socket (video, then control) before it starts
        streaming, so both connections must be open before reading the header.
        """
        deadline = time.time() + timeout
        last_error = "unknown"
        attempt = 0
        while time.time() < deadline:
            attempt += 1
            video = control = None
            try:
                video = self._connect_retry(timeout=5.0)
                video.settimeout(6.0)
                control = self._connect_retry(timeout=5.0)
                control.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                codec, sess = self._recv_from(video, 4), self._recv_from(video, 12)
                codec_id = struct.unpack(">I", codec)[0]
                # session packet: 4B flag (0x80000000) + 4B width + 4B height
                flag, width, height = struct.unpack(">III", sess)
                if (codec_id != 0x68323634 or flag != 0x80000000
                        or not (0 < width <= 8192) or not (0 < height <= 8192)):
                    raise AdbError(
                        f"bad header codec=0x{codec_id:08x} flag=0x{flag:08x} {width}x{height}")
                self._video_sock = video
                self._control_sock = control
                return VideoInfo(codec_id, width, height)
            except (OSError, AdbError) as exc:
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
        deadline = time.time() + timeout
        last: Exception | None = None
        while time.time() < deadline:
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

    def _recv_exact(self, n: int) -> bytes:
        assert self._video_sock is not None
        out = bytearray()
        while len(out) < n:
            chunk = self._video_sock.recv(n - len(out))
            if not chunk:
                raise AdbError("video socket closed during handshake")
            out += chunk
        return bytes(out)

    # ---------------------------------------------------------------- stream
    def _net_loop(self) -> None:
        sock = self._video_sock
        grabber = self.grabber
        assert sock is not None and grabber is not None
        try:
            while not self._stop.is_set():
                header = self._recv_n(sock, 12)
                if header is None:
                    break
                pts_flags = struct.unpack(">Q", header[:8])[0]
                size = struct.unpack(">I", header[8:12])[0]
                if pts_flags & (1 << 63):  # session packet (resize)
                    self.info = VideoInfo(self.info.codec_id if self.info else 0x68323634,
                                          struct.unpack(">I", header[4:8])[0],
                                          struct.unpack(">I", header[8:12])[0])
                    continue
                data = self._recv_n(sock, size) if size else b""
                if data is None:
                    break
                self.bytes_rx += size
                self.packets += 1
                if pts_flags & (1 << 62):  # codec config (SPS/PPS)
                    self.config_packets += 1
                    grabber.feed(data)
                    continue
                if pts_flags & (1 << 61):
                    self.keyframes += 1
                pts = pts_flags & ((1 << 61) - 1)
                grabber.note_pts(pts)
                self._packet_log.append((time.time(), size))
                grabber.feed(data)
        except OSError:
            pass
        finally:
            self._stop.set()

    @staticmethod
    def _recv_n(sock: socket.socket, n: int) -> bytes | None:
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
            raise AdbError("control socket not connected")
        with self._control_lock:
            sock.sendall(payload)

    def _touch(self, action: int, x: float, y: float, *, pointer_id: int = 0,
               pressure: float = 1.0) -> None:
        assert self.info is not None
        sx = int(max(0, min(self.info.width - 1, round(x))))
        sy = int(max(0, min(self.info.height - 1, round(y))))
        payload = struct.pack(
            ">BBQiiHHHII",
            MSG_TOUCH, action, pointer_id, sx, sy,
            self.info.width, self.info.height,
            int(round(max(0.0, min(1.0, pressure)) * 65535)),
            0, 0,
        )
        self._send_control(payload)

    def tap(self, x: float, y: float, *, hold_s: float = 0.06) -> None:
        self._touch(ACTION_DOWN, x, y)
        if hold_s > 0:
            time.sleep(hold_s)
        self._touch(ACTION_UP, x, y, pressure=0.0)

    def swipe(self, x1: float, y1: float, x2: float, y2: float, *,
              duration_s: float = 0.30, steps: int = 12) -> None:
        """Linear drag from A to B, keeping one pointer down the whole time."""
        steps = max(2, steps)
        self._touch(ACTION_DOWN, x1, y1)
        t0 = time.perf_counter()
        for i in range(1, steps + 1):
            target = t0 + duration_s * i / steps
            now = time.perf_counter()
            if target > now:
                time.sleep(target - now)
            f = i / steps
            self._touch(ACTION_MOVE, x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)
        self._touch(ACTION_UP, x2, y2, pressure=0.0)

    def hold_start(self, x: float, y: float) -> None:
        self._touch(ACTION_DOWN, x, y)

    def hold_move(self, x: float, y: float) -> None:
        self._touch(ACTION_MOVE, x, y)

    def hold_end(self, x: float, y: float) -> None:
        self._touch(ACTION_UP, x, y, pressure=0.0)

    def key(self, keycode: int, *, action: int = ACTION_DOWN) -> None:
        self._send_control(struct.pack(">BBIII", MSG_KEYCODE, action, keycode, 0, 0))

    def key_tap(self, keycode: int) -> None:
        self.key(keycode, action=ACTION_DOWN)
        self.key(keycode, action=ACTION_UP)

    def back(self) -> None:
        self._send_control(struct.pack(">BB", MSG_BACK_OR_SCREEN_ON, ACTION_DOWN))
        self._send_control(struct.pack(">BB", MSG_BACK_OR_SCREEN_ON, ACTION_UP))

    # ---------------------------------------------------------------- misc
    def frame(self, *, max_age_s: float | None = None) -> np.ndarray | None:
        assert self.grabber is not None
        return self.grabber.latest(max_age_s=max_age_s)[0]

    def packet(self) -> tuple[np.ndarray | None, int, int, float]:
        """Newest frame plus its sequence, device PTS (µs) and host arrival time."""
        assert self.grabber is not None
        return self.grabber.latest_packet()

    def wait_frame(self, *, timeout: float = 3.0, after_seq: int = 0) -> tuple[np.ndarray | None, int]:
        assert self.grabber is not None
        deadline = time.time() + timeout
        while time.time() < deadline:
            frame, seq = self.grabber.latest()
            if frame is not None and seq > after_seq:
                return frame, seq
            time.sleep(0.005)
        return None, after_seq

    def e2e_latency_s(self) -> float | None:
        """Age of the newest decoded frame, from device capture time to now."""
        if self.grabber is None:
            return None
        snap = self.grabber.snapshot()
        pts = snap["pts_us"]
        if not pts:
            return None
        device_now = time.time() - self.clock_offset_s
        return device_now - (pts / 1_000_000.0)

    def stats(self) -> dict:
        elapsed = max(1e-6, time.time() - self.started_at)
        grab = self.grabber.snapshot() if self.grabber else {}
        return {
            "elapsed_s": round(elapsed, 2),
            "packets": self.packets,
            "keyframes": self.keyframes,
            "config_packets": self.config_packets,
            "bytes_rx": self.bytes_rx,
            "kbps": round(self.bytes_rx * 8 / 1000 / elapsed, 1),
            "decoded_frames": grab.get("decoded", 0),
            "decode_fps": round(grab.get("decoded", 0) / elapsed, 2),
            "e2e_latency_s": (round(self.e2e_latency_s(), 3)
                              if self.e2e_latency_s() is not None else None),
            "video": (f"{self.info.width}x{self.info.height} {self.info.codec}"
                      if self.info else None),
        }

    def close(self) -> None:
        self._stop.set()
        for sock in (self._video_sock, self._control_sock):
            try:
                if sock:
                    sock.close()
            except OSError:
                pass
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