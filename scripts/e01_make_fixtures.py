#!/usr/bin/env python3
"""Generate the offline V01 H.264 fixtures.

The fixtures are tiny (a few KiB), committed under tests/fixtures/v01, and have
an explicit packet index: decode order PTS, keyframe flags, config (SPS/PPS)
and expected presentation colors.  Regenerating requires ffmpeg with libx264
and the project venv (PyAV):

    .venv/bin/python scripts/e01_make_fixtures.py --write

The generator strips SPS/PPS from the first keyframe and stores them in a
separate config packet, mirroring scrcpy's `packet_merger` path (config packet
followed by a media packet).  That makes the decoder test exercise the real
merge path, not only in-band SPS/PPS.

The resulting bytes are deterministic for a given ffmpeg/x264 build; the JSON
records SHA-256 so a different build is detected instead of silently changing
the evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import av

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "v01"


def split_nals(data: bytes) -> list[tuple[int, int, int]]:
    """Return (start_offset, end_offset, nal_type) for an Annex-B buffer."""
    starts: list[tuple[int, int]] = []
    i = 0
    while i < len(data) - 3:
        if data[i:i + 4] == b"\x00\x00\x00\x01":
            starts.append((i, 4))
            i += 4
        elif data[i:i + 3] == b"\x00\x00\x01":
            starts.append((i, 3))
            i += 3
        else:
            i += 1
    out = []
    for idx, (off, sc) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else len(data)
        typ = data[off + sc] & 0x1F if off + sc < len(data) else -1
        out.append((off, end, typ))
    return out


def make(name: str, width: int, height: int, fps: int,
         colors: list[tuple[int, int, int]], gop: int) -> None:
    raw = b"".join(bytes(c) * (width * height) for c in colors)
    with tempfile.TemporaryDirectory() as td:
        mp4 = Path(td) / f"{name}.mp4"
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
            "-r", str(fps), "-i", "-", "-an", "-c:v", "libx264",
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-preset", "medium",
            "-bf", "2", "-g", str(gop), "-keyint_min", str(gop),
            "-sc_threshold", "0", "-x264-params", "repeat-headers=1:bframes=2",
            "-movflags", "+faststart", str(mp4),
        ]
        subprocess.run(cmd, input=raw, check=True)
        _extract(name, width, height, fps, gop, mp4)


def _extract(name: str, width: int, height: int, fps: int, gop: int,
             mp4: Path) -> None:
    container = av.open(str(mp4))
    stream = container.streams.video[0]
    bsf = av.BitStreamFilterContext("h264_mp4toannexb", stream)
    packets: list[dict] = []
    for packet in container.demux(stream):
        if packet.size == 0:
            continue
        for out in bsf.filter(packet):
            tb = out.time_base
            pts_us = (int(out.pts * 1_000_000 * tb.numerator / tb.denominator)
                      if out.pts is not None else None)
            dts_us = (int(out.dts * 1_000_000 * tb.numerator / tb.denominator)
                      if out.dts is not None else None)
            packets.append({
                "data": bytes(out),
                "pts_us": pts_us,
                "dts_us": dts_us,
                "keyframe": bool(out.is_keyframe),
            })
    container.close()
    if not packets or not packets[0]["keyframe"]:
        raise RuntimeError(f"{name}: first packet is not a keyframe")

    # Move SPS/PPS to a config packet and remove them from the first keyframe.
    first = packets[0]["data"]
    keep: list[bytes] = []
    config_parts: list[bytes] = []
    for off, end, typ in split_nals(first):
        chunk = first[off:end]
        if typ in (7, 8):
            config_parts.append(chunk)
        else:
            keep.append(chunk)
    if not config_parts:
        raise RuntimeError(f"{name}: no SPS/PPS found")
    packets[0]["data"] = b"".join(keep)
    config = b"".join(config_parts)

    body = bytearray()
    index = []
    for p in packets:
        off = len(body)
        body += p["data"]
        index.append({
            "offset": off,
            "size": len(p["data"]),
            "pts_us": p["pts_us"],
            "dts_us": p["dts_us"],
            "keyframe": p["keyframe"],
        })

    # Expected decoded color per presentation PTS, from the container decode.
    container = av.open(str(mp4))
    stream = container.streams.video[0]
    ctx = stream.codec_context
    frames = []
    for packet in container.demux(stream):
        if packet.size == 0:
            continue
        for frame in ctx.decode(packet):
            frames.append(_frame_record(frame, width, height, stream.time_base))
    for frame in ctx.decode(None):
        frames.append(_frame_record(frame, width, height, stream.time_base))
    container.close()
    frames.sort(key=lambda f: f["pts_us"])

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.config").write_bytes(config)
    (OUT / f"{name}.h264").write_bytes(bytes(body))
    manifest = {
        "schema": "petit.v01.fixture.v1",
        "name": name,
        "width": width,
        "height": height,
        "fps": fps,
        "codec": "h264",
        "profile": "high",
        "time_base_us": 1,
        "gop": gop,
        "bframes": 2,
        "config_file": f"{name}.config",
        "stream_file": f"{name}.h264",
        "config_sha256": hashlib.sha256(config).hexdigest(),
        "stream_sha256": hashlib.sha256(bytes(body)).hexdigest(),
        "packets": index,
        "expected_frames": frames,
        "feed_pts_us": [p["pts_us"] for p in packets],
        "presentation_pts_us": [f["pts_us"] for f in frames],
        "reordered": [p["pts_us"] for p in packets] != [f["pts_us"] for f in frames],
        "source_command": (
            "ffmpeg rawvideo rgb24 -> libx264 high, bf=2, "
            f"gop={gop}, repeat-headers=1"
        ),
    }
    (OUT / f"{name}.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"{name}: {len(packets)} packets, {len(frames)} frames, "
          f"{len(config)} config bytes, {len(body)} stream bytes, "
          f"reordered={manifest['reordered']}")


def _frame_record(frame, width: int, height: int, tb) -> dict:
    arr = frame.to_ndarray(format="rgb24")
    pts_us = int(frame.pts * 1_000_000 * tb.numerator / tb.denominator)
    return {"pts_us": pts_us,
            "rgb": [int(x) for x in arr[height // 2, width // 2]]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true",
                    help="overwrite tests/fixtures/v01")
    args = ap.parse_args()
    if not args.write:
        print("refusing to overwrite fixtures without --write")
        return 2
    make("bframes_64x48", 64, 48, 10,
         [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0),
          (255, 0, 255), (0, 255, 255), (255, 255, 255), (64, 64, 64),
          (255, 128, 0), (128, 0, 255)], 5)
    make("bframes_80x60", 80, 60, 10,
         [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0),
          (255, 0, 255), (0, 255, 255)], 3)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
