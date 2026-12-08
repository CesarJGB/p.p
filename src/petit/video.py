"""Frame identity, H.264 decoding and capture instrumentations (E01).

Design rules
------------
* The video time base is explicit and comes from scrcpy: **microseconds**
  (``1/1_000_000``).  A packet's PTS is the MediaCodec presentation timestamp
  carried by scrcpy; it is copied to the ``AVPacket`` and the decoder returns
  it on the corresponding ``VideoFrame``.  If the decoder cannot prove that
  mapping, the frame is published with ``pts_us=None`` and
  ``time_valid=False``.  No PTS is guessed from arrival order or from a
  "last PTS seen" slot.
* Every decoded frame carries a per-session sequence, session id, geometry id
  and generation.  A new :class:`FrameGrabber` is a new session and starts a
  new temporal epoch.  A resize creates a new geometry generation and
  invalidates the previous one; no frame from the old geometry is usable.
* Receipt, decode and consumption timestamps are monotonic.  Wall-clock time
  is never used for intervals or deadlines.  PTS is a device clock and is only
  used for *relative* stream arithmetic inside one epoch, never to claim an
  absolute age against the VPS clock.
* All received packets are decoded in order.  Only the publication slot is
  latest-only; the H.264 reference frames are retained by libavcodec, not
  discarded at the network layer.
"""
from __future__ import annotations

import collections
import dataclasses
import fractions
import queue
import threading
import time
import uuid
import warnings
from dataclasses import dataclass, field, replace
from typing import Callable

import numpy as np

from .protocol import (
    PTS_TIME_BASE,
    PTS_TIME_BASE_DEN,
    PTS_TIME_BASE_NUM,
)

try:  # PyAV is optional at import time; the offline E00 path never needs it.
    import av  # type: ignore
except Exception:  # pragma: no cover - exercised only in environments without PyAV
    av = None  # type: ignore


# ---------------------------------------------------------------------------
# Identity and validity values
# ---------------------------------------------------------------------------
PTS_VERIFIED = "verified"       # decoder returned exactly the packet PTS
PTS_MISSING = "missing"         # packet had no PTS / decoder returned none
PTS_AMBIGUOUS = "ambiguous"     # more than one packet claims this PTS
PTS_UNMAPPED = "unmapped"       # decoder PTS does not match any pending packet

STREAM_STARTING = "starting"
STREAM_LIVE = "live"
STREAM_RECONFIGURING = "reconfiguring"
STREAM_EOF = "eof"
STREAM_LOST = "lost"
STREAM_FORMAT_ERROR = "format_error"
STREAM_CLOSED = "closed"

_TERMINAL_STATES = frozenset({STREAM_EOF, STREAM_LOST, STREAM_FORMAT_ERROR,
                              STREAM_CLOSED})


class CaptureError(RuntimeError):
    """Base error for an unusable capture stream."""


class DecodeError(CaptureError):
    """The H.264 decoder rejected data or produced an invalid frame."""


class CaptureUnavailable(CaptureError):
    """An action was requested against an expired session/geometry."""

    def __init__(self, reason: str, *, session_id: str | None = None,
                 geometry_id: str | None = None, state: str | None = None) -> None:
        self.reason = str(reason)
        self.session_id = session_id
        self.geometry_id = geometry_id
        self.state = state
        super().__init__(
            f"capture unavailable: {self.reason} "
            f"(session={session_id}, geometry={geometry_id}, state={state})"
        )


# ---------------------------------------------------------------------------
# Clock helpers
# ---------------------------------------------------------------------------
def monotonic() -> float:
    """Single source of monotonic time for this module."""
    return time.monotonic()


class Clock:
    """Injectable monotonic clock (tests use a deterministic fake)."""

    def __init__(self, fn: Callable[[], float] = monotonic) -> None:
        self._fn = fn

    def __call__(self) -> float:
        return float(self._fn())

    def advance(self, seconds: float) -> float:  # test helper
        return self() + float(seconds)


class FakeClock:
    """Small deterministic monotonic clock used by V01 offline checks."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


# ---------------------------------------------------------------------------
# Geometry and session epoch
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Geometry:
    session_id: str
    geometry_id: str
    generation: int
    width: int
    height: int
    valid: bool
    reason: str | None = None

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclass
class SessionEpoch:
    """Temporal origin of one session.

    ``first_pts_us`` is the first media PTS received in the session.  Relative
    PTS values are only defined against that origin and only inside this
    epoch.  The epoch is discarded with the session; ids are never reused.
    """

    session_id: str
    epoch_id: str
    first_pts_us: int | None = None
    first_recv_mono: float | None = None
    first_decode_mono: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def note_packet(self, pts_us: int | None, recv_mono: float | None) -> None:
        if pts_us is None:
            return
        with self._lock:
            if self.first_pts_us is None:
                self.first_pts_us = int(pts_us)
            if self.first_recv_mono is None and recv_mono is not None:
                self.first_recv_mono = float(recv_mono)

    def note_decode(self, decode_mono: float) -> None:
        with self._lock:
            if self.first_decode_mono is None:
                self.first_decode_mono = float(decode_mono)

    def relative_pts_us(self, pts_us: int | None) -> int | None:
        if pts_us is None:
            return None
        with self._lock:
            if self.first_pts_us is None:
                self.first_pts_us = int(pts_us)
                return 0
            return int(pts_us) - int(self.first_pts_us)

    def as_dict(self) -> dict:
        with self._lock:
            return {
                "session_id": self.session_id,
                "epoch_id": self.epoch_id,
                "first_pts_us": self.first_pts_us,
                "first_recv_mono": self.first_recv_mono,
                "first_decode_mono": self.first_decode_mono,
            }


# ---------------------------------------------------------------------------
# Public frame contract
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FramePacket:
    """Immutable metadata + pixels for one published frame.

    ``pts_us`` is the original scrcpy/MediaCodec PTS in microseconds only when
    ``pts_identity == PTS_VERIFIED``.  Otherwise it is ``None`` and
    ``time_valid`` is false; consumers must not infer a timestamp.

    ``recv_mono`` is the monotonic host time when the complete packet payload
    was received.  ``decode_mono`` is when libavcodec returned the frame.
    ``publish_mono`` is when this module stored it in the latest-only slot.
    ``consume_mono`` is set on each read by a consumer.  ``mono`` and
    ``arrived_at`` are compatibility aliases for old code; they now mean
    ``decode_mono`` and never a wall-clock value.
    """

    img: np.ndarray
    seq: int
    pts_us: int | None
    recv_mono: float | None
    decode_mono: float
    publish_mono: float
    consume_mono: float | None
    width: int
    height: int
    session_id: str
    geometry_id: str
    geometry_generation: int
    epoch_id: str
    session_epoch: int
    packet_seq: int | None
    decode_index: int
    pts_time_base_num: int = PTS_TIME_BASE_NUM
    pts_time_base_den: int = PTS_TIME_BASE_DEN
    pts_source: str = "scrcpy_mediacodec"
    pts_identity: str = PTS_MISSING
    decoder_pts_us: int | None = None
    pts_rel_us: int | None = None
    time_valid: bool = False
    geometry_valid: bool = True
    actionable: bool = False
    invalid_reason: str | None = None
    stream_state: str = STREAM_LIVE
    wall_clock_observed: float | None = None  # diagnostic only, never an interval

    @property
    def mono(self) -> float:
        """Compatibility: monotonic decode time (was a wall-clock value)."""
        return self.decode_mono

    @property
    def arrived_at(self) -> float:
        """Compatibility: monotonic decode time (was a wall-clock value)."""
        return self.decode_mono

    @property
    def time_base(self) -> tuple[int, int]:
        return (self.pts_time_base_num, self.pts_time_base_den)

    @property
    def frame_id(self) -> str:
        return f"{self.geometry_id}:{self.seq}"

    @property
    def age_since_decode_mono(self) -> float | None:
        if self.consume_mono is None:
            return None
        return max(0.0, self.consume_mono - self.decode_mono)

    @property
    def recv_to_decode_s(self) -> float | None:
        if self.recv_mono is None:
            return None
        return max(0.0, self.decode_mono - self.recv_mono)

    def consumed(self, mono_value: float) -> "FramePacket":
        return replace(self, consume_mono=float(mono_value))

    def as_dict(self) -> dict:
        """JSON-safe metadata (pixels are summarized, not embedded)."""
        return {
            "frame_id": self.frame_id,
            "seq": self.seq,
            "session_id": self.session_id,
            "geometry_id": self.geometry_id,
            "geometry_generation": self.geometry_generation,
            "epoch_id": self.epoch_id,
            "session_epoch": self.session_epoch,
            "packet_seq": self.packet_seq,
            "decode_index": self.decode_index,
            "pts_us": self.pts_us,
            "pts_time_base": [self.pts_time_base_num, self.pts_time_base_den],
            "pts_source": self.pts_source,
            "pts_identity": self.pts_identity,
            "decoder_pts_us": self.decoder_pts_us,
            "pts_rel_us": self.pts_rel_us,
            "recv_mono": self.recv_mono,
            "decode_mono": self.decode_mono,
            "publish_mono": self.publish_mono,
            "consume_mono": self.consume_mono,
            "recv_to_decode_ms": (None if self.recv_to_decode_s is None
                                  else round(self.recv_to_decode_s * 1000.0, 3)),
            "decode_to_consume_ms": (None if self.age_since_decode_mono is None
                                     else round(self.age_since_decode_mono * 1000.0, 3)),
            "width": self.width,
            "height": self.height,
            "time_valid": self.time_valid,
            "geometry_valid": self.geometry_valid,
            "actionable": self.actionable,
            "invalid_reason": self.invalid_reason,
            "stream_state": self.stream_state,
        }


@dataclass(frozen=True)
class PacketMeta:
    packet_seq: int
    pts_us: int | None
    recv_mono: float
    size: int
    keyframe: bool
    config: bool
    decode_order: int


@dataclass(frozen=True)
class DecodedFrame:
    img: np.ndarray
    pts_us: int | None
    decoder_pts_us: int | None
    time_base: tuple[int, int]
    width: int
    height: int
    decode_mono: float
    packet: PacketMeta | None
    pts_identity: str
    geometry_match: bool
    decode_index: int
    format_error: str | None = None

    @property
    def time_valid(self) -> bool:
        return self.pts_identity == PTS_VERIFIED and self.pts_us is not None

    @property
    def recv_mono(self) -> float | None:
        return None if self.packet is None else self.packet.recv_mono


# ---------------------------------------------------------------------------
# H.264 decoder with explicit PTS
# ---------------------------------------------------------------------------
class H264Decoder:
    """Thin libavcodec wrapper that preserves packet PTS exactly.

    The decoder is fed one scrcpy access unit per call.  Packet PTS/DTS are set
    to the original MediaCodec value (microseconds) and the time base is
    explicit.  A decoder output frame is associated only when its PTS equals a
    still-pending packet PTS.  This is the same association libavcodec itself
    performs for the official scrcpy client.
    """

    def __init__(self, width: int, height: int, *, threads: int = 2,
                 clock: Callable[[], float] = monotonic,
                 low_delay: bool = True) -> None:
        if av is None:  # pragma: no cover
            raise DecodeError(
                "PyAV is required for H.264 decoding; install av==19.0.2 "
                "(see requirements.txt)"
            )
        self.width = int(width)
        self.height = int(height)
        self.threads = int(threads)
        self.clock = clock
        self._ctx = av.CodecContext.create("h264", "r")
        if low_delay:
            try:
                self._ctx.flags |= av.codec.context.Flags.low_delay
            except Exception:
                warnings.warn("PyAV build has no low_delay flag", RuntimeWarning)
        try:
            self._ctx.thread_count = max(1, int(threads))
        except Exception:
            pass

        self._config: bytes | None = None
        self._pending: dict[int, collections.deque[PacketMeta]] = {}
        self._duplicate_pts: set[int] = set()
        self._packet_seq = 0
        self._decode_index = 0
        self._last_pts: int | None = None
        self._last_output_decode_order: int | None = None
        self._config_packets = 0
        self._keyframes = 0
        self._merged_config_packets = 0
        self._format_errors = 0
        self._packets = 0
        self._decoded = 0
        self._pts_verified = 0
        self._pts_missing = 0
        self._pts_ambiguous = 0
        self._pts_unmapped = 0
        self._geometry_mismatches = 0
        self._reorder_events = 0

    # -- metadata ----------------------------------------------------------
    @property
    def stats(self) -> dict:
        return {
            "packets": self._packets,
            "decoded": self._decoded,
            "config_packets": self._config_packets,
            "merged_config_packets": self._merged_config_packets,
            "keyframes": self._keyframes,
            "format_errors": self._format_errors,
            "pts_verified": self._pts_verified,
            "pts_missing": self._pts_missing,
            "pts_ambiguous": self._pts_ambiguous,
            "pts_unmapped": self._pts_unmapped,
            "geometry_mismatches": self._geometry_mismatches,
            "reorder_events": self._reorder_events,
            "time_base": list(PTS_TIME_BASE),
        }

    # -- feeding -----------------------------------------------------------
    def feed(self, data: bytes, *, pts_us: int | None, recv_mono: float,
             keyframe: bool = False, config: bool = False,
             packet_seq: int | None = None) -> list[DecodedFrame]:
        """Feed one complete scrcpy packet; return decoded frames, if any.

        Config packets are retained (one-shot merge, exactly like scrcpy's
        ``packet_merger``) and are never assigned a PTS.  Media packets are
        decoded in receive order.
        """
        if config:
            self._config_packets += 1
            self._config = bytes(data)
            # A config packet is not a frame and must not produce one.
            return []

        if packet_seq is None:
            packet_seq = self._packet_seq
        self._packet_seq = max(self._packet_seq, int(packet_seq) + 1)
        self._packets += 1
        if keyframe:
            self._keyframes += 1

        payload = bytes(data)
        if self._config:
            payload = self._config + payload
            self._config = None
            self._merged_config_packets += 1

        meta = PacketMeta(
            packet_seq=int(packet_seq),
            pts_us=None if pts_us is None else int(pts_us),
            recv_mono=float(recv_mono),
            size=len(data),
            keyframe=bool(keyframe),
            config=False,
            decode_order=self._packets - 1,
        )
        if meta.pts_us is not None:
            queue_for_pts = self._pending.setdefault(meta.pts_us, collections.deque())
            if queue_for_pts:
                # More than one packet claims the same PTS.  The mapping is not
                # unique; both frames will be declared ambiguous.
                self._duplicate_pts.add(meta.pts_us)
            queue_for_pts.append(meta)

        pkt = av.Packet(payload)
        if meta.pts_us is not None:
            pkt.pts = meta.pts_us
            # Official scrcpy sets dts = pts (demuxer.c).  Do the same; the
            # decoder still reorders B-frames by POC when the stream has them.
            pkt.dts = meta.pts_us
        pkt.time_base = fractions.Fraction(PTS_TIME_BASE_NUM, PTS_TIME_BASE_DEN)
        if keyframe:
            pkt.is_keyframe = True

        try:
            decoded = self._ctx.decode(pkt)
        except Exception as exc:
            self._format_errors += 1
            raise DecodeError(f"H.264 decoder rejected packet: {exc}") from exc

        return self._convert(decoded)

    def flush(self) -> list[DecodedFrame]:
        """Drain delayed frames at end of stream (for diagnostics/evidence)."""
        try:
            decoded = self._ctx.decode(None)
        except Exception as exc:
            self._format_errors += 1
            raise DecodeError(f"H.264 flush failed: {exc}") from exc
        return self._convert(decoded)

    def close(self) -> None:
        ctx = getattr(self, "_ctx", None)
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
            self._ctx = None  # type: ignore[assignment]
        self._pending.clear()

    # -- conversion / identity --------------------------------------------
    def _convert(self, frames) -> list[DecodedFrame]:
        out: list[DecodedFrame] = []
        for frame in frames or []:
            decode_mono = float(self.clock())
            decoder_pts_us, tb = self._frame_pts(frame)
            meta, identity = self._match(decoder_pts_us)
            try:
                img = frame.to_ndarray(format="bgr24")
            except Exception as exc:
                self._format_errors += 1
                raise DecodeError(f"could not convert decoded frame to BGR: {exc}") from exc
            width = int(frame.width or img.shape[1])
            height = int(frame.height or img.shape[0])
            geometry_match = (width == self.width and height == self.height)
            if not geometry_match:
                self._geometry_mismatches += 1

            # The frame is only published with the original PTS when the
            # decoder returned exactly that value for a unique pending packet.
            if identity == PTS_VERIFIED:
                self._pts_verified += 1
                pts_us = decoder_pts_us
            elif identity == PTS_AMBIGUOUS:
                self._pts_ambiguous += 1
                pts_us = None
            elif identity == PTS_MISSING:
                self._pts_missing += 1
                pts_us = None
            else:
                self._pts_unmapped += 1
                pts_us = None

            if meta is not None and meta.pts_us is not None:
                if self._last_pts is not None and meta.pts_us < self._last_pts:
                    self._reorder_events += 1
                if (self._last_output_decode_order is not None
                        and meta.decode_order < self._last_output_decode_order):
                    self._reorder_events += 1
                self._last_pts = meta.pts_us
                self._last_output_decode_order = meta.decode_order

            out.append(DecodedFrame(
                img=img,
                pts_us=pts_us,
                decoder_pts_us=decoder_pts_us,
                time_base=tb,
                width=width,
                height=height,
                decode_mono=decode_mono,
                packet=meta,
                pts_identity=identity,
                geometry_match=geometry_match,
                decode_index=self._decode_index,
            ))
            self._decode_index += 1
            self._decoded += 1
        return out

    def _frame_pts(self, frame) -> tuple[int | None, tuple[int, int]]:
        raw = frame.pts
        if raw is None:
            return None, PTS_TIME_BASE
        tb = frame.time_base
        if tb is None:
            tb = fractions.Fraction(PTS_TIME_BASE_NUM, PTS_TIME_BASE_DEN)
        num = int(getattr(tb, "numerator", PTS_TIME_BASE_NUM))
        den = int(getattr(tb, "denominator", PTS_TIME_BASE_DEN))
        if num <= 0 or den <= 0:
            return None, PTS_TIME_BASE
        # Exact integer rescale to microseconds; no rounding heuristic.
        scaled = int(raw) * PTS_TIME_BASE_DEN * num
        if scaled % den:
            # A non-integral microsecond value cannot be called the original
            # scrcpy PTS.  Declare it unknown instead of rounding.
            return None, (num, den)
        return scaled // den, (num, den)

    def _match(self, decoder_pts_us: int | None) -> tuple[PacketMeta | None, str]:
        if decoder_pts_us is None:
            return None, PTS_MISSING
        pending = self._pending.get(decoder_pts_us)
        if not pending:
            return None, PTS_UNMAPPED
        meta = pending.popleft()
        if not pending:
            del self._pending[decoder_pts_us]
        if decoder_pts_us in self._duplicate_pts:
            return meta, PTS_AMBIGUOUS
        return meta, PTS_VERIFIED


# ---------------------------------------------------------------------------
# Instrumentation
# ---------------------------------------------------------------------------
class FrameMetrics:
    """Separate receive, decode and consumption intervals.

    All intervals are monotonic.  PTS gaps are relative stream arithmetic, not
    wall time.  Absolute age against the device clock is deliberately not
    reported, because the Android and VPS clocks are not synchronized.
    """

    def __init__(self, window: int = 240, *, gap_threshold_s: float = 0.5) -> None:
        self.window = int(window)
        self.gap_threshold_s = float(gap_threshold_s)
        self.recv_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.decode_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.consume_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.pts_gaps_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.recv_to_decode_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.decode_to_consume_ms: collections.deque[float] = collections.deque(maxlen=window)
        self.stream_gaps: collections.deque[dict] = collections.deque(maxlen=32)
        self._last_recv: float | None = None
        self._last_decode: float | None = None
        self._last_consume: float | None = None
        self._last_pts: int | None = None
        self.packets = 0
        self.decoded = 0
        self.published = 0
        self.consumed = 0
        self.recv_gap_count = 0
        self.stream_gap_count = 0
        self.pts_verified = 0
        self.pts_missing = 0
        self.pts_ambiguous = 0
        self.pts_unmapped = 0
        self.consume_unknown = 0

    def note_packet(self, *, recv_mono: float, pts_us: int | None) -> None:
        self.packets += 1
        if self._last_recv is not None:
            gap = max(0.0, recv_mono - self._last_recv)
            self.recv_gaps_ms.append(gap * 1000.0)
            self.recv_gap_count += 1
            if gap > self.gap_threshold_s:
                self.stream_gap_count += 1
                self.stream_gaps.append({
                    "at_recv_mono": round(recv_mono, 6),
                    "gap_ms": round(gap * 1000.0, 3),
                })
        self._last_recv = recv_mono
        if pts_us is not None:
            if self._last_pts is not None and pts_us >= self._last_pts:
                self.pts_gaps_ms.append((pts_us - self._last_pts) / 1000.0)
            self._last_pts = pts_us

    def note_frame(self, packet: FramePacket) -> None:
        self.decoded += 1
        self.published += 1
        if self._last_decode is not None:
            self.decode_gaps_ms.append(
                max(0.0, packet.decode_mono - self._last_decode) * 1000.0)
        self._last_decode = packet.decode_mono
        if packet.recv_mono is not None:
            self.recv_to_decode_ms.append(
                max(0.0, packet.decode_mono - packet.recv_mono) * 1000.0)
        if packet.pts_identity == PTS_VERIFIED:
            self.pts_verified += 1
        elif packet.pts_identity == PTS_AMBIGUOUS:
            self.pts_ambiguous += 1
        elif packet.pts_identity == PTS_UNMAPPED:
            self.pts_unmapped += 1
        else:
            self.pts_missing += 1

    def note_consume(self, packet: FramePacket, consume_mono: float) -> None:
        self.consumed += 1
        if self._last_consume is not None:
            self.consume_gaps_ms.append(
                max(0.0, consume_mono - self._last_consume) * 1000.0)
        self._last_consume = consume_mono
        self.decode_to_consume_ms.append(
            max(0.0, consume_mono - packet.decode_mono) * 1000.0)
        if packet.consume_mono is None:
            self.consume_unknown += 1

    @staticmethod
    def _summary(values: collections.deque[float]) -> dict:
        if not values:
            return {"n": 0, "p50": None, "p90": None, "max": None}
        arr = np.asarray(values, dtype=np.float64)
        return {
            "n": int(arr.size),
            "p50": round(float(np.percentile(arr, 50)), 3),
            "p90": round(float(np.percentile(arr, 90)), 3),
            "max": round(float(arr.max()), 3),
        }

    def stats(self) -> dict:
        total = self.pts_verified + self.pts_missing + self.pts_ambiguous + self.pts_unmapped
        return {
            "packets": self.packets,
            "decoded": self.decoded,
            "published": self.published,
            "consumed": self.consumed,
            "recv_gaps_ms": self._summary(self.recv_gaps_ms),
            "decode_gaps_ms": self._summary(self.decode_gaps_ms),
            "consume_gaps_ms": self._summary(self.consume_gaps_ms),
            "pts_gaps_ms": self._summary(self.pts_gaps_ms),
            "recv_to_decode_ms": self._summary(self.recv_to_decode_ms),
            "decode_to_consume_ms": self._summary(self.decode_to_consume_ms),
            "stream_gaps": list(self.stream_gaps),
            "stream_gap_count": self.stream_gap_count,
            "recv_gap_count": self.recv_gap_count,
            "pts_identity": {
                "verified": self.pts_verified,
                "missing": self.pts_missing,
                "ambiguous": self.pts_ambiguous,
                "unmapped": self.pts_unmapped,
                "total": total,
                "fraction_verified": (None if not total
                                      else round(self.pts_verified / total, 4)),
            },
            "pts_resolution_us": 1,
            "temporal_uncertainty": (
                "no frames observed"
                if not total else
                "unknown PTS identity present; relative age must be treated as unknown"
                if self.pts_verified != total else
                "PTS identity verified per frame; relative PTS arithmetic has 1 us "
                "quantization; absolute device age is not measured"
            ),
            "clock_domain": {
                "receive_decode_consume": "host CLOCK_MONOTONIC",
                "pts": "Android MediaCodec microseconds (relative within epoch)",
                "absolute_age": "not measured: no cross-clock synchronization",
            },
        }


# ---------------------------------------------------------------------------
# FrameGrabber
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Feed:
    data: bytes
    pts_us: int | None
    recv_mono: float
    keyframe: bool
    config: bool
    packet_seq: int


@dataclass(frozen=True)
class _Reconfigure:
    geometry: Geometry


class _Stop:
    pass


_STOP = _Stop()


class FrameGrabber:
    """Decode scrcpy H.264 and expose an immutable, latest-only frame.

    Parameters are intentionally close to the old class.  ``threads`` is the
    libavcodec thread count; there is no FFmpeg subprocess and no "last PTS
    seen" slot anymore.
    """

    _session_counter = 0
    _session_counter_lock = threading.Lock()

    def __init__(self, width: int, height: int, *, threads: int = 2,
                 session_id: str | None = None,
                 geometry_id: str | None = None,
                 clock: Callable[[], float] = monotonic,
                 max_queue: int = 120) -> None:
        self.width = int(width)
        self.height = int(height)
        self.threads = int(threads)
        self.clock = clock
        self.session_id = session_id or f"s-{uuid.uuid4().hex[:12]}"
        with FrameGrabber._session_counter_lock:
            FrameGrabber._session_counter += 1
            self.session_epoch = FrameGrabber._session_counter
        self.epoch = SessionEpoch(
            session_id=self.session_id,
            epoch_id=f"{self.session_id}:e{self.session_epoch}",
        )

        self._geometry_generation = 0
        self._geometry = Geometry(
            session_id=self.session_id,
            geometry_id=geometry_id or f"{self.session_id}:g0",
            generation=0,
            width=self.width,
            height=self.height,
            valid=False,
            reason="awaiting_first_frame",
        )
        self._state = STREAM_STARTING
        self._invalid_reason: str | None = None
        self._terminal = False
        self._accepting = True
        self._closing = False
        self._latest: FramePacket | None = None
        self._seq = 0
        self._decoded = 0
        self._published = 0
        self._packets_fed = 0
        self._packets_discarded = 0
        self._backpressure_events = 0
        self._backpressure_s = 0.0
        self._lock = threading.Lock()
        self.metrics = FrameMetrics()

        self._queue: queue.Queue = queue.Queue(maxsize=max(8, int(max_queue)))
        self._thread = threading.Thread(target=self._decode_loop, daemon=True,
                                        name="h264-decode")
        self._thread.start()

    # -- public state ------------------------------------------------------
    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def invalid_reason(self) -> str | None:
        with self._lock:
            return self._invalid_reason

    @property
    def geometry(self) -> Geometry:
        with self._lock:
            return self._geometry

    @property
    def is_ready(self) -> bool:
        with self._lock:
            return (self._state == STREAM_LIVE and self._geometry.valid
                    and self._latest is not None)

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def decoded_frames(self) -> int:
        with self._lock:
            return self._decoded

    # -- ingestion ---------------------------------------------------------
    def feed(self, data: bytes, *, pts_us: int | None, recv_mono: float | None = None,
             keyframe: bool = False, config: bool = False,
             packet_seq: int | None = None) -> bool:
        """Queue one complete packet for decode.  Returns False if discarded."""
        now = self.clock() if recv_mono is None else float(recv_mono)
        with self._lock:
            if self._terminal or not self._accepting or self._closing:
                self._packets_discarded += 1
                return False
            if not self._thread.is_alive():
                self._packets_discarded += 1
                self._state = STREAM_LOST
                self._invalid_reason = "decoder_thread_not_alive"
                self._terminal = True
                return False
            packet_seq = self._packets_fed if packet_seq is None else int(packet_seq)
            self._packets_fed += 1
            if not config:
                self.epoch.note_packet(pts_us, now)
            self.metrics.note_packet(recv_mono=now, pts_us=None if config else pts_us)
        item = _Feed(bytes(data), None if config else pts_us, now,
                     bool(keyframe), bool(config), packet_seq)
        if self._queue.full():
            self._backpressure_events += 1
            started = self.clock()
        try:
            # Blocking put is deliberate backpressure: dropping a media packet
            # would corrupt H.264 reference state.  The network socket buffers
            # while the decoder catches up.
            self._queue.put(item)
        except Exception:
            with self._lock:
                self._packets_discarded += 1
            return False
        if self._queue.full() or self._backpressure_events:
            pass
        return True

    def reconfigure(self, width: int, height: int, *, reason: str = "resize") -> Geometry:
        """Invalidate the current geometry and rebuild the decoder.

        The old frame is cleared immediately.  The new geometry becomes valid
        only when the first decoded frame with the new dimensions arrives.
        """
        with self._lock:
            if self._terminal:
                return self._geometry
            self._geometry_generation += 1
            geom = Geometry(
                session_id=self.session_id,
                geometry_id=f"{self.session_id}:g{self._geometry_generation}",
                generation=self._geometry_generation,
                width=int(width),
                height=int(height),
                valid=False,
                reason=str(reason),
            )
            self.width, self.height = int(width), int(height)
            self._geometry = geom
            self._latest = None
            self._state = STREAM_RECONFIGURING
            self._invalid_reason = str(reason)
        self._queue.put(_Reconfigure(geom))
        return geom

    def invalidate(self, reason: str, *, terminal: bool = True) -> None:
        """Invalidate the current frame and suspend publication.

        ``terminal=True`` is used for EOF, socket loss and format errors: the
        session is no longer usable and control must be suspended by callers.
        """
        reason = str(reason)
        with self._lock:
            self._state = (STREAM_EOF if "eof" in reason
                           else STREAM_FORMAT_ERROR if any(
                               token in reason for token in
                               ("format", "decoder", "invalid", "header"))
                           else STREAM_LOST)
            self._geometry = replace(self._geometry, valid=False, reason=reason)
            self._latest = None
            self._invalid_reason = reason
            self._accepting = False
            if terminal:
                self._terminal = True

    def mark_eof(self, reason: str = "stream_eof") -> None:
        self.invalidate(reason, terminal=True)

    def mark_stream_lost(self, reason: str = "stream_lost") -> None:
        self.invalidate(reason, terminal=True)

    # -- consumers ---------------------------------------------------------
    def latest(self, *, max_age_s: float | None = None) -> tuple[np.ndarray | None, int]:
        pkt = self.latest_frame(max_age_s=max_age_s, consume=False)
        with self._lock:
            seq = self._seq
        return (None if pkt is None else pkt.img), seq

    def latest_frame(self, *, max_age_s: float | None = None,
                     consume: bool = True) -> FramePacket | None:
        now = float(self.clock())
        with self._lock:
            if self._state != STREAM_LIVE or self._latest is None:
                return None
            pkt = self._latest
            if not pkt.geometry_valid or pkt.geometry_id != self._geometry.geometry_id:
                return None
            if max_age_s is not None and now - pkt.decode_mono > float(max_age_s):
                return None
            if consume:
                pkt = pkt.consumed(now)
                self.metrics.note_consume(pkt, now)
            return pkt

    def actionable_frame(self, *, max_age_s: float | None = None) -> FramePacket:
        """Return the current frame only if session and geometry are usable.

        Raises :class:`CaptureUnavailable` otherwise.  This is the gate used
        by touch injection; it never falls back to an older frame.
        """
        now = float(self.clock())
        with self._lock:
            state = self._state
            geom = self._geometry
            pkt = self._latest
            if state != STREAM_LIVE:
                raise CaptureUnavailable(f"stream state is {state}",
                                         session_id=self.session_id,
                                         geometry_id=geom.geometry_id, state=state)
            if pkt is None:
                raise CaptureUnavailable("no published frame",
                                         session_id=self.session_id,
                                         geometry_id=geom.geometry_id, state=state)
            if not geom.valid or pkt.geometry_id != geom.geometry_id:
                raise CaptureUnavailable(
                    f"expired geometry ({geom.reason or 'invalid'})",
                    session_id=self.session_id,
                    geometry_id=geom.geometry_id, state=state)
            if pkt.session_id != self.session_id:
                raise CaptureUnavailable("session mismatch",
                                         session_id=self.session_id,
                                         geometry_id=geom.geometry_id, state=state)
            if not pkt.time_valid:
                raise CaptureUnavailable(
                    f"temporal identity is {pkt.pts_identity}",
                    session_id=self.session_id,
                    geometry_id=geom.geometry_id, state=state)
            if max_age_s is not None and now - pkt.decode_mono > float(max_age_s):
                raise CaptureUnavailable(
                    f"frame older than {max_age_s}s",
                    session_id=self.session_id,
                    geometry_id=geom.geometry_id, state=state)
            return pkt

    def latest_packet(self) -> tuple[np.ndarray | None, int, int, float]:
        """Compatibility tuple; unknown PTS is returned as 0 but must not be used.

        New code should call :meth:`latest_frame` and inspect ``pts_us`` /
        ``pts_identity``.
        """
        pkt = self.latest_frame(consume=False)
        if pkt is None:
            with self._lock:
                return None, self._seq, 0, 0.0
        return pkt.img, pkt.seq, (pkt.pts_us if pkt.pts_us is not None else 0), pkt.decode_mono

    def snapshot(self) -> dict:
        with self._lock:
            pkt = self._latest
            snapshot = {
                "state": self._state,
                "invalid_reason": self._invalid_reason,
                "session_id": self.session_id,
                "session_epoch": self.session_epoch,
                "geometry": self._geometry.as_dict(),
                "geometry_generation": self._geometry_generation,
                "seq": self._seq,
                "decoded": self._decoded,
                "published": self._published,
                "packets_fed": self._packets_fed,
                "packets_discarded": self._packets_discarded,
                "queue_depth": self._queue.qsize(),
                "backpressure_events": self._backpressure_events,
                "latest": None if pkt is None else pkt.as_dict(),
                "epoch": self.epoch.as_dict(),
                "metrics": self.metrics.stats(),
            }
        return snapshot

    # -- decoder thread ----------------------------------------------------
    def _decode_loop(self) -> None:
        decoder: H264Decoder | None = None
        current_geometry: Geometry | None = None
        try:
            current_geometry = self.geometry
            decoder = self._new_decoder(current_geometry)
            while True:
                item = self._queue.get()
                if item is _STOP:
                    break
                if isinstance(item, _Reconfigure):
                    if decoder is not None:
                        decoder.close()
                    current_geometry = item.geometry
                    decoder = self._new_decoder(current_geometry)
                    continue
                assert isinstance(item, _Feed)
                if self._terminal:
                    continue
                try:
                    frames = decoder.feed(
                        item.data,
                        pts_us=item.pts_us,
                        recv_mono=item.recv_mono,
                        keyframe=item.keyframe,
                        config=item.config,
                        packet_seq=item.packet_seq,
                    )
                except DecodeError as exc:
                    self.invalidate(f"decoder_format_error: {exc}", terminal=True)
                    continue
                for frame in frames:
                    self._publish(frame, current_geometry)
            # Only flush for evidence if the stream ended normally.
            if decoder is not None and not self._terminal and self._state == STREAM_LIVE:
                try:
                    for frame in decoder.flush():
                        self._publish(frame, current_geometry)
                except DecodeError as exc:
                    self.invalidate(f"decoder_format_error: {exc}", terminal=True)
        except Exception as exc:  # pragma: no cover - defensive
            self.invalidate(f"decoder_format_error: {exc}", terminal=True)
        finally:
            if decoder is not None:
                decoder.close()
            with self._lock:
                if self._state not in _TERMINAL_STATES:
                    self._state = STREAM_CLOSED

    def _new_decoder(self, geometry: Geometry) -> H264Decoder:
        return H264Decoder(geometry.width, geometry.height, threads=self.threads,
                           clock=self.clock)

    def _publish(self, frame: DecodedFrame, geometry: Geometry | None) -> None:
        if self._terminal:
            return
        if geometry is None:
            return
        with self._lock:
            if self._terminal:
                return
            current = self._geometry
            if current.generation != geometry.generation:
                # A newer resize already invalidated this decoder generation.
                return
            if not frame.geometry_match or frame.width != current.width or frame.height != current.height:
                self._geometry = replace(current, valid=False,
                                         reason=f"size {frame.width}x{frame.height} "
                                                f"!= {current.width}x{current.height}")
                self._state = STREAM_FORMAT_ERROR
                self._invalid_reason = self._geometry.reason
                self._latest = None
                self._terminal = True
                self._accepting = False
                return
            if not current.valid:
                current = replace(current, valid=True, reason=None)
                self._geometry = current
            self._state = STREAM_LIVE
            self._invalid_reason = None
            self._seq += 1
            seq = self._seq
            self._decoded += 1
            self._published += 1
            pts_rel = self.epoch.relative_pts_us(frame.pts_us)
            self.epoch.note_decode(frame.decode_mono)
            packet = frame.packet
            invalid_reason = None
            if not frame.time_valid:
                invalid_reason = f"pts_{frame.pts_identity}"
            pkt = FramePacket(
                img=frame.img,
                seq=seq,
                pts_us=frame.pts_us,
                recv_mono=None if packet is None else packet.recv_mono,
                decode_mono=frame.decode_mono,
                publish_mono=float(self.clock()),
                consume_mono=None,
                width=frame.width,
                height=frame.height,
                session_id=self.session_id,
                geometry_id=current.geometry_id,
                geometry_generation=current.generation,
                epoch_id=self.epoch.epoch_id,
                session_epoch=self.session_epoch,
                packet_seq=None if packet is None else packet.packet_seq,
                decode_index=frame.decode_index,
                pts_time_base_num=frame.time_base[0],
                pts_time_base_den=frame.time_base[1],
                pts_identity=frame.pts_identity,
                decoder_pts_us=frame.decoder_pts_us,
                pts_rel_us=pts_rel,
                time_valid=frame.time_valid,
                geometry_valid=True,
                actionable=frame.time_valid,
                invalid_reason=invalid_reason,
                stream_state=STREAM_LIVE,
            )
            self._latest = pkt
            self.metrics.note_frame(pkt)

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._closing = True
            self._accepting = False
            if self._state not in _TERMINAL_STATES:
                self._state = STREAM_CLOSED
        try:
            self._queue.put(_STOP, timeout=1.0)
        except Exception:
            try:
                self._queue.put_nowait(_STOP)
            except Exception:
                pass
        self._thread.join(timeout=5.0)
        if self._thread.is_alive():  # pragma: no cover
            warnings.warn("decoder thread did not stop within 5s", RuntimeWarning)

    def __enter__(self) -> "FrameGrabber":
        return self

    def __exit__(self, *exc) -> None:
        self.close()