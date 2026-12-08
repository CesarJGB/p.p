"""scrcpy 5.0.1 video framing, with an explicit and testable parser.

The wire format is the one used by scrcpy-server 5.0.1 (the version pinned by
this project).  It is deliberately duplicated here instead of being inferred
from the network reader:

  video:  u32be codec_id
          then a sequence of 12-byte headers + payloads.

  header[0] bit 7 (u64be bit 63) -> session packet
      header[0:4]  flags (bit 63 = session, bit 0 = client_resized)
      header[4:8]  display width  (u32be)
      header[8:12] display height (u32be)

  else -> media packet
      header[0:8]  pts_flags (u64be)
          bit 63 session (must be 0 here)
          bit 62 codec config (SPS/PPS), no PTS
          bit 61 key frame
          bits 0..60 presentation timestamp in microseconds
      header[8:12] payload size (u32be)

Official references (tag v5.0.1):
  app/src/demuxer.c: SC_PACKET_FLAG_CONFIG, SC_PACKET_FLAG_KEY_FRAME,
      SC_PACKET_PTS_MASK, sc_demuxer_parse_session().
  server/.../device/Streamer.java: PACKET_FLAG_SESSION/CONFIG/KEY_FRAME,
      writeSessionMeta(), writeFrameMeta().

`dts` is intentionally set equal to `pts` by the official client, and the
official recorder rescales from a 1/1_000_000 time base.  The same conventions
are used by :mod:`petit.video`.
"""
from __future__ import annotations

from dataclasses import dataclass

HEADER_SIZE = 12

#: Session packet flag (bit 63 of the first u64be).
SESSION_FLAG = 1 << 63
#: Codec-configuration packet flag (bit 62).
CONFIG_FLAG = 1 << 62
#: Key-frame flag (bit 61).
KEY_FRAME_FLAG = 1 << 61
#: PTS occupies the low 61 bits.
PTS_MASK = KEY_FRAME_FLAG - 1

#: Raw scrcpy PTS time base: microseconds.  Matches `SCRCPY_TIME_BASE` in
#: app/src/recorder.c and app/src/v4l2_sink.c.
PTS_TIME_BASE_NUM = 1
PTS_TIME_BASE_DEN = 1_000_000
PTS_TIME_BASE = (PTS_TIME_BASE_NUM, PTS_TIME_BASE_DEN)

#: H.264 codec id used by scrcpy.
CODEC_H264 = 0x68323634

#: A size that would allocate absurd memory is a protocol/format error.  The
#: official client only rejects zero; this limit is a local safety guard.
MAX_MEDIA_PACKET_BYTES = 64 * 1024 * 1024

#: Control message ids (scrcpy 5.0.1, control_msg.h).
MSG_KEYCODE = 0
MSG_TEXT = 1
MSG_TOUCH = 2
MSG_SCROLL = 3
MSG_BACK_OR_SCREEN_ON = 4

ACTION_DOWN = 0
ACTION_UP = 1
ACTION_MOVE = 2


class ProtocolError(RuntimeError):
    """The byte stream does not match the scrcpy 5.0.1 framing."""


@dataclass(frozen=True)
class VideoHeader:
    """A parsed 12-byte scrcpy video header."""

    kind: str                       # "session" | "media"
    raw: bytes
    session: bool
    client_resized: bool = False
    width: int | None = None
    height: int | None = None
    pts_us: int | None = None       # original MediaCodec PTS, microseconds
    config: bool = False
    keyframe: bool = False
    size: int | None = None         # payload bytes, media only

    @property
    def is_session(self) -> bool:
        return self.kind == "session"

    @property
    def is_media(self) -> bool:
        return self.kind == "media"


def parse_video_header(header: bytes) -> VideoHeader:
    """Parse one 12-byte video header.

    Raises :class:`ProtocolError` on malformed framing.  A PTS of ``0`` is
    valid and is preserved as ``0`` (the historical code treated zero as
    "unknown", which lost the first frame of streams whose clock starts at 0).
    """
    if len(header) != HEADER_SIZE:
        raise ProtocolError(f"video header must be {HEADER_SIZE} bytes, got {len(header)}")

    flags = int.from_bytes(header[0:8], "big")
    if flags & SESSION_FLAG:
        width = int.from_bytes(header[4:8], "big")
        height = int.from_bytes(header[8:12], "big")
        if not (0 < width <= 8192) or not (0 < height <= 8192):
            raise ProtocolError(f"invalid session size {width}x{height}")
        return VideoHeader(
            kind="session",
            raw=bytes(header),
            session=True,
            client_resized=bool(header[3] & 1),
            width=width,
            height=height,
        )

    config = bool(flags & CONFIG_FLAG)
    keyframe = bool(flags & KEY_FRAME_FLAG)
    size = int.from_bytes(header[8:12], "big")
    if size == 0:
        raise ProtocolError("media packet with zero size")
    if size > MAX_MEDIA_PACKET_BYTES:
        raise ProtocolError(f"media packet too large: {size} bytes")
    pts_us = None if config else (flags & PTS_MASK)
    return VideoHeader(
        kind="media",
        raw=bytes(header),
        session=False,
        pts_us=pts_us,
        config=config,
        keyframe=keyframe,
        size=size,
    )


def parse_codec_id(raw: bytes) -> int:
    """Parse the 4-byte codec id that precedes the first video header."""
    if len(raw) != 4:
        raise ProtocolError(f"codec id must be 4 bytes, got {len(raw)}")
    codec = int.from_bytes(raw, "big")
    if codec in (0, 1):
        raise ProtocolError(f"scrcpy disabled the video stream (code {codec})")
    return codec


def build_media_header(*, pts_us: int, size: int, config: bool = False,
                       keyframe: bool = False) -> bytes:
    """Build a media header (used by tests and offline fixtures)."""
    if size <= 0 or size > MAX_MEDIA_PACKET_BYTES:
        raise ProtocolError(f"invalid media size {size}")
    flags = 0
    if config:
        flags |= CONFIG_FLAG
    else:
        if pts_us < 0 or pts_us > PTS_MASK:
            raise ProtocolError(f"PTS out of range: {pts_us}")
        flags |= pts_us
        if keyframe:
            flags |= KEY_FRAME_FLAG
    return flags.to_bytes(8, "big") + size.to_bytes(4, "big")


def build_session_header(*, width: int, height: int,
                         client_resized: bool = False) -> bytes:
    """Build a session/resize header (used by tests and offline fixtures)."""
    if not (0 < width <= 8192) or not (0 < height <= 8192):
        raise ProtocolError(f"invalid session size {width}x{height}")
    # The server writes a 4-byte flags word: 0x80000000 | client_resized.
    flags32 = (SESSION_FLAG >> 32) | (1 if client_resized else 0)
    return flags32.to_bytes(4, "big") + width.to_bytes(4, "big") + height.to_bytes(4, "big")