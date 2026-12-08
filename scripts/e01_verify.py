#!/usr/bin/env python3
"""E01 / V01 offline verification: PTS identity, geometry and E00 regression.

No tablet, ADB, scrcpy-server or network is used.  H.264 fixtures have known
packet PTS (decode order) and known presentation order/colors.

Run with the project venv (PyAV + NumPy):

    PYTHONPATH=src .venv/bin/python scripts/e01_verify.py

Exit code 0 means every offline V01 check passed.  A physical smoke test is
*not* executed and is reported as pending.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "v01"
sys.path.insert(0, str(ROOT / "src"))

from petit.protocol import (  # noqa: E402
    CODEC_H264,
    CONFIG_FLAG,
    HEADER_SIZE,
    KEY_FRAME_FLAG,
    PTS_MASK,
    SESSION_FLAG,
    ProtocolError,
    build_media_header,
    build_session_header,
    parse_video_header,
)
from petit.scrcpy import ScrcpyClient, VideoInfo  # noqa: E402
from petit.video import (  # noqa: E402
    CaptureUnavailable,
    FakeClock,
    FrameGrabber,
    H264Decoder,
    PTS_AMBIGUOUS,
    PTS_MISSING,
    PTS_VERIFIED,
    STREAM_FORMAT_ERROR,
)


CHECKS: list[dict] = []


def check(check_id: str, passed: bool, detail=None) -> None:
    CHECKS.append({"id": check_id, "pass": bool(passed), "detail": detail})


def wait_until(predicate, *, timeout: float = 6.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def load_fixture(name: str) -> dict:
    manifest = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    stream = (FIXTURES / manifest["stream_file"]).read_bytes()
    config = (FIXTURES / manifest["config_file"]).read_bytes()
    assert hashlib.sha256(stream).hexdigest() == manifest["stream_sha256"]
    assert hashlib.sha256(config).hexdigest() == manifest["config_sha256"]
    manifest["_stream"] = stream
    manifest["_config"] = config
    return manifest


def nal_types(data: bytes) -> set[int]:
    """Return H.264 NAL unit types in an Annex-B buffer."""
    starts = []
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
    return {data[off + sc] & 0x1F for off, sc in starts if off + sc < len(data)}


# ---------------------------------------------------------------------------
# Protocol framing
# ---------------------------------------------------------------------------
def protocol_checks() -> dict:
    check("protocol/session_flag", SESSION_FLAG == 1 << 63, SESSION_FLAG)
    check("protocol/config_flag", CONFIG_FLAG == 1 << 62, CONFIG_FLAG)
    check("protocol/key_flag", KEY_FRAME_FLAG == 1 << 61, KEY_FRAME_FLAG)
    check("protocol/pts_mask", PTS_MASK == (1 << 61) - 1, PTS_MASK)

    session_raw = build_session_header(width=1024, height=640)
    session = parse_video_header(session_raw)
    check("protocol/session_roundtrip",
          session.is_session and (session.width, session.height) == (1024, 640),
          {"raw": session_raw.hex(), "width": session.width, "height": session.height})
    resized = parse_video_header(build_session_header(width=800, height=480,
                                                      client_resized=True))
    check("protocol/client_resized_bit", resized.client_resized is True,
          resized.raw.hex())

    media_raw = build_media_header(pts_us=0, size=4, keyframe=True)
    media = parse_video_header(media_raw)
    check("protocol/pts_zero_is_valid",
          media.is_media and media.pts_us == 0 and media.keyframe is True,
          {"pts": media.pts_us, "key": media.keyframe, "raw": media_raw.hex()})
    config = parse_video_header(build_media_header(pts_us=123, size=5, config=True))
    check("protocol/config_has_no_pts",
          config.config is True and config.pts_us is None, config.raw.hex())
    max_pts = PTS_MASK
    max_media = parse_video_header(build_media_header(pts_us=max_pts, size=1))
    check("protocol/pts_61bit_preserved", max_media.pts_us == max_pts, max_pts)

    zero_ok = False
    try:
        parse_video_header(b"\x00" * 8 + b"\x00\x00\x00\x00")
    except ProtocolError:
        zero_ok = True
    check("protocol/reject_zero_size", zero_ok, "zero-size media packet rejected")

    huge_ok = False
    try:
        parse_video_header(b"\x00" * 8 + (70 * 1024 * 1024).to_bytes(4, "big"))
    except ProtocolError:
        huge_ok = True
    check("protocol/reject_oversize", huge_ok, "70 MiB packet rejected")
    check("protocol/header_size", HEADER_SIZE == 12, HEADER_SIZE)
    return {"session": session.as_dict() if hasattr(session, "as_dict") else session_raw.hex(),
            "media_pts0": media.pts_us, "max_pts": max_pts}


# ---------------------------------------------------------------------------
# Decoder / PTS identity
# ---------------------------------------------------------------------------
def decoder_checks(man: dict) -> dict:
    stream = man["_stream"]
    config = man["_config"]
    clock = FakeClock()
    dec = H264Decoder(man["width"], man["height"], clock=clock)

    cfg_nals = nal_types(config)
    check("decoder/config_contains_sps_pps", {7, 8}.issubset(cfg_nals),
          sorted(cfg_nals))
    no_frames = dec.feed(config, pts_us=None, recv_mono=clock(), config=True)
    check("decoder/config_is_not_a_frame", no_frames == [], len(no_frames))

    frames = []
    first_output_at = None
    for i, p in enumerate(man["packets"]):
        clock.advance(0.010)
        out = dec.feed(
            stream[p["offset"]:p["offset"] + p["size"]],
            pts_us=p["pts_us"],
            recv_mono=clock(),
            keyframe=p["keyframe"],
            packet_seq=i,
        )
        if out and first_output_at is None:
            first_output_at = i
        frames.extend(out)

    before_flush = len(frames)
    flushed = dec.flush()
    frames.extend(flushed)
    stats = dec.stats

    expected_pts = man["presentation_pts_us"]
    got_pts = [f.pts_us for f in frames]
    check("decoder/frame_count", len(frames) == len(expected_pts),
          {"decoded": len(frames), "expected": len(expected_pts)})
    check("decoder/pts_exact_presentation_order", got_pts == expected_pts,
          {"got": got_pts, "expected": expected_pts})
    check("decoder/pts_verified_all",
          all(f.pts_identity == PTS_VERIFIED and f.time_valid for f in frames),
          {"identities": [f.pts_identity for f in frames]})
    check("decoder/time_base_explicit",
          all(f.time_base == (1, 1_000_000) for f in frames),
          sorted({f"{f.time_base[0]}/{f.time_base[1]}" for f in frames}))
    check("decoder/geometry_matches",
          all(f.width == man["width"] and f.height == man["height"]
              and f.geometry_match for f in frames),
          {"size": [man["width"], man["height"]]})

    # Pixel identity: the decoded image at a PTS has the color of the source
    # frame at that PTS.  This is stronger than trusting the metadata alone.
    color_ok = True
    color_details = []
    by_pts = {f.pts_us: f for f in frames}
    for expected in man["expected_frames"]:
        f = by_pts.get(expected["pts_us"])
        if f is None:
            color_ok = False
            color_details.append({"pts_us": expected["pts_us"], "missing": True})
            continue
        got = [int(v) for v in f.img[man["height"] // 2, man["width"] // 2][::-1]]
        delta = max(abs(a - b) for a, b in zip(got, expected["rgb"]))
        color_details.append({"pts_us": expected["pts_us"], "got": got,
                              "expected": expected["rgb"], "delta": delta})
        if delta > 3:
            color_ok = False
    check("decoder/pixels_match_pts", color_ok, color_details[:3])

    feed_pts = man["feed_pts_us"]
    check("decoder/feed_order_is_reordered", feed_pts != expected_pts,
          {"feed": feed_pts, "presentation": expected_pts})
    check("decoder/decoder_delay_observed",
          before_flush == len(expected_pts) - 2 and len(flushed) == 2
          and first_output_at == 2,
          {"before_flush": before_flush, "flushed": len(flushed),
           "first_output_feed_index": first_output_at})
    check("decoder/reorder_instrumented", stats["reorder_events"] > 0,
          stats["reorder_events"])
    check("decoder/config_merged_once", stats["merged_config_packets"] == 1,
          stats["merged_config_packets"])
    check("decoder/keyframes_counted",
          stats["keyframes"] == sum(1 for p in man["packets"] if p["keyframe"]),
          {"decoded": stats["keyframes"],
           "fixture": sum(1 for p in man["packets"] if p["keyframe"])})
    check("decoder/decode_after_receive",
          all(f.packet is not None and f.decode_mono >= f.packet.recv_mono
              for f in frames),
          "monotonic recv<=decode for every frame")
    dec.close()

    # Unknown PTS is declared unknown, not borrowed from a previous packet.
    clock2 = FakeClock()
    dec2 = H264Decoder(man["width"], man["height"], clock=clock2)
    dec2.feed(config, pts_us=None, recv_mono=clock2(), config=True)
    p0 = man["packets"][0]
    out = dec2.feed(stream[p0["offset"]:p0["offset"] + p0["size"]],
                    pts_us=None, recv_mono=clock2(), keyframe=True, packet_seq=0)
    out += dec2.flush()
    check("decoder/missing_pts_declared",
          bool(out) and all(f.pts_us is None and not f.time_valid
                            and f.pts_identity == PTS_MISSING for f in out),
          [{"pts": f.pts_us, "identity": f.pts_identity} for f in out])
    dec2.close()

    # Duplicate PTS is ambiguous, never silently assigned.
    clock3 = FakeClock()
    dec3 = H264Decoder(man["width"], man["height"], clock=clock3)
    dec3.feed(config, pts_us=None, recv_mono=clock3(), config=True)
    dup = []
    for i, p in enumerate(man["packets"][:6]):
        out = dec3.feed(stream[p["offset"]:p["offset"] + p["size"]],
                        pts_us=(0 if i >= 2 else p["pts_us"]),
                        recv_mono=clock3(), keyframe=p["keyframe"], packet_seq=i)
        dup.extend(out)
    check("decoder/duplicate_pts_ambiguous",
          any(f.pts_identity == PTS_AMBIGUOUS and f.pts_us is None for f in dup),
          [{"pts": f.pts_us, "identity": f.pts_identity} for f in dup])
    dec3.close()

    return {
        "frames": len(frames),
        "pre_flush": before_flush,
        "flushed": len(flushed),
        "first_output_feed_index": first_output_at,
        "presentation_pts_us": got_pts,
        "feed_pts_us": feed_pts,
        "stats": stats,
        "config_nals": sorted(cfg_nals),
        "config_bytes": len(config),
        "stream_bytes": len(stream),
        "color_max_delta": max(c["delta"] for c in color_details if "delta" in c),
    }


# ---------------------------------------------------------------------------
# FrameGrabber: session/geometry, EOF, loss, format error, wall clock
# ---------------------------------------------------------------------------
def feed_fixture(grabber: FrameGrabber, man: dict, *,
                 first_packet_seq: int = 1, advance: bool = False) -> None:
    now = time.monotonic()
    grabber.feed(man["_config"], pts_us=None, recv_mono=now, config=True,
                 packet_seq=first_packet_seq)
    for i, p in enumerate(man["packets"]):
        grabber.feed(
            man["_stream"][p["offset"]:p["offset"] + p["size"]],
            pts_us=p["pts_us"],
            recv_mono=time.monotonic(),
            keyframe=p["keyframe"],
            packet_seq=first_packet_seq + i + 1,
        )


def grabber_checks(man: dict, man2: dict) -> dict:
    g = FrameGrabber(man["width"], man["height"])
    feed_fixture(g, man)
    ready = wait_until(lambda: g.snapshot()["decoded"] >= 8, timeout=6.0)
    first = g.latest_frame()
    check("grabber/publishes_frames", ready and first is not None,
          None if first is None else first.as_dict())
    if first is not None:
        check("grabber/frame_contract_fields",
              bool(first.session_id and first.geometry_id and first.epoch_id
                   and first.seq >= 1 and first.time_valid
                   and first.pts_identity == PTS_VERIFIED
                   and first.pts_us is not None and first.width == man["width"]
                   and first.height == man["height"] and first.recv_mono is not None),
              first.as_dict())
        check("grabber/pts_frame_association",
              first.pts_us is not None and first.pts_us % 100_000 == 0,
              {"pts_us": first.pts_us, "seq": first.seq})
        check("grabber/actionable_frame", g.actionable_frame().frame_id == first.frame_id,
              first.frame_id)
        geom0 = first.geometry_id
        seq0 = first.seq
        pts0 = first.pts_us
    else:
        geom0, seq0, pts0 = None, 0, None

    g.reconfigure(man2["width"], man2["height"], reason="V01-resize")
    check("grabber/resize_invalidates_frame",
          g.state == "reconfiguring" and g.latest_frame() is None,
          {"state": g.state, "latest": g.latest_frame()})
    blocked = False
    try:
        g.actionable_frame()
    except CaptureUnavailable:
        blocked = True
    check("grabber/resize_blocks_actions", blocked, "actionable_frame raised")

    feed_fixture(g, man2, first_packet_seq=100)
    ready2 = wait_until(lambda: g.is_ready and g.geometry.width == man2["width"],
                        timeout=6.0)
    second = g.latest_frame()
    check("grabber/resize_rebuilds_geometry",
          ready2 and second is not None and second.width == man2["width"]
          and second.height == man2["height"] and second.geometry_generation == 1,
          None if second is None else second.as_dict())
    if second is not None:
        check("grabber/resize_new_identity",
              second.session_id == first.session_id if first is not None else True,
              {"session": second.session_id})
        check("grabber/old_geometry_not_reused", second.geometry_id != geom0,
              {"old": geom0, "new": second.geometry_id})
        check("grabber/sequence_monotonic_across_resize",
              second.seq > seq0,
              {"seq0": seq0, "seq1": second.seq, "pts0": pts0,
               "pts1": second.pts_us})
        check("grabber/new_pts_verified", second.pts_identity == PTS_VERIFIED
              and second.time_valid, second.pts_identity)

    g.mark_eof("V01-eof")
    check("grabber/eof_invalidates",
          g.state == "eof" and g.latest_frame() is None and not g.is_ready,
          {"state": g.state, "latest": g.latest_frame()})
    eof_blocked = False
    try:
        g.actionable_frame()
    except CaptureUnavailable:
        eof_blocked = True
    check("grabber/eof_blocks_actions", eof_blocked, "actionable_frame raised")
    g.close()

    # Format error.
    g2 = FrameGrabber(man["width"], man["height"])
    g2.feed(b"not an h264 access unit" * 8, pts_us=0,
            recv_mono=time.monotonic(), keyframe=True, packet_seq=0)
    bad = wait_until(lambda: g2.state == STREAM_FORMAT_ERROR, timeout=3.0)
    check("grabber/format_error_invalidates",
          bad and g2.latest_frame() is None and not g2.is_ready,
          {"state": g2.state, "reason": g2.invalid_reason})
    g2.close()

    # Socket loss after a good frame.
    g3 = FrameGrabber(man["width"], man["height"])
    feed_fixture(g3, man)
    good = wait_until(lambda: g3.latest_frame() is not None, timeout=6.0)
    g3.mark_stream_lost("V01-loss")
    check("grabber/stream_loss_invalidates",
          good and g3.state == "lost" and g3.latest_frame() is None,
          {"state": g3.state})
    g3.close()

    # Wall-clock changes must not affect monotonic metadata.
    real_time = time.time
    try:
        time.time = lambda: real_time() + 86400.0  # type: ignore[assignment]
        g4 = FrameGrabber(man["width"], man["height"])
        feed_fixture(g4, man)
        ok = wait_until(lambda: g4.latest_frame() is not None, timeout=6.0)
        pkt = g4.latest_frame()
        check("grabber/wall_clock_isolated",
              ok and pkt is not None and pkt.wall_clock_observed is None
              and abs(pkt.recv_mono - time.monotonic()) < 5.0,
              None if pkt is None else {"recv_mono": pkt.recv_mono,
                                         "wall_observed": pkt.wall_clock_observed})
        g4.close()
    finally:
        time.time = real_time

    client = ScrcpyClient()
    check("grabber/absolute_age_not_claimed",
          client.e2e_latency_s() is None,
          "ScrcpyClient.e2e_latency_s() is None (clock domain unverified)")
    return {
        "first": None if first is None else first.as_dict(),
        "second": None if second is None else second.as_dict(),
    }


# ---------------------------------------------------------------------------
# ScrcpyClient network loop integration with a fake socket
# ---------------------------------------------------------------------------
def client_loop_checks(man: dict) -> dict:
    import threading

    class FakeSocket:
        def __init__(self, data: bytes) -> None:
            self.data = data
            self.pos = 0
            self.release = threading.Event()

        def recv(self, n: int) -> bytes:
            if self.pos >= len(self.data):
                self.release.wait(timeout=5.0)
                return b""
            chunk = self.data[self.pos:self.pos + n]
            self.pos += len(chunk)
            return chunk

    buf = bytearray(CODEC_H264.to_bytes(4, "big"))
    buf += build_session_header(width=man["width"], height=man["height"])
    buf += build_media_header(pts_us=0, size=len(man["_config"]), config=True)
    buf += man["_config"]
    for p in man["packets"]:
        buf += build_media_header(pts_us=p["pts_us"], size=p["size"],
                                  keyframe=p["keyframe"])
        buf += man["_stream"][p["offset"]:p["offset"] + p["size"]]

    client = ScrcpyClient()
    client.session_id = "s-v01-net"
    client.info = VideoInfo(CODEC_H264, man["width"], man["height"])
    client.grabber = FrameGrabber(man["width"], man["height"],
                                  session_id=client.session_id)
    fake = FakeSocket(bytes(buf))
    fake.pos = 4 + 12  # _handshake normally consumes codec id + session header
    client._video_sock = fake  # type: ignore[assignment]
    client._stop.clear()
    thread = threading.Thread(target=client._net_loop, daemon=True)
    thread.start()
    ok = wait_until(lambda: client.grabber.snapshot()["decoded"] >= 8, timeout=6.0)
    pkt = client.grabber.latest_frame()
    check("client/net_loop_decodes_fixture",
          ok and pkt is not None and pkt.width == man["width"]
          and pkt.pts_identity == PTS_VERIFIED,
          None if pkt is None else pkt.as_dict())
    check("client/net_loop_counts_config_keyframes",
          client.config_packets == 1 and client.keyframes == 2
          and client.packets == len(man["packets"]) + 1,
          {"packets": client.packets, "config": client.config_packets,
           "keyframes": client.keyframes})
    check("client/net_loop_geometry",
          client.grabber.geometry.width == man["width"]
          and client.grabber.geometry.height == man["height"]
          and client.grabber.geometry.valid,
          client.grabber.geometry.as_dict())
    client._stop.set()
    fake.release.set()
    thread.join(timeout=3.0)
    client.grabber.close()
    return {"packets": client.packets, "config_packets": client.config_packets,
            "keyframes": client.keyframes,
            "frame": None if pkt is None else pkt.as_dict()}


# ---------------------------------------------------------------------------
# Cleanup isolation
# ---------------------------------------------------------------------------
def cleanup_checks() -> dict:
    source = (ROOT / "src" / "petit" / "scrcpy.py").read_text(encoding="utf-8")
    check("cleanup/no_global_pkill", 'pkill' not in source,
          "no global process-name kill command in scrcpy.py")
    check("cleanup/scoped_pgrep", "pgrep" in source and "scid=" in source,
          "device PID lookup restricted by scid")
    check("cleanup/pid_cmdline_verified", "/proc/" in source and "cmdline" in source,
          "cmdline is checked before kill")
    c1, c2 = ScrcpyClient(), ScrcpyClient()
    check("cleanup/unique_sessions",
          c1.session_id != c2.session_id and c1.scid != c2.scid
          and c1.device_jar != c2.device_jar,
          {"s1": c1.session_id, "s2": c2.session_id,
           "scid1": f"{c1.scid:08x}", "scid2": f"{c2.scid:08x}"})
    return {"session_id": c1.session_id, "scid": f"{c1.scid:08x}",
            "device_jar": c1.device_jar}


# ---------------------------------------------------------------------------
# E00 regression
# ---------------------------------------------------------------------------
def e00_regression() -> dict:
    python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.run(
        [python, str(ROOT / "scripts" / "e00_verify.py")],
        cwd=str(ROOT), capture_output=True, text=True, env=env, timeout=120,
    )
    passed = False
    data = None
    try:
        data = json.loads(proc.stdout)
        passed = bool(data.get("passed")) and proc.returncode == 0
    except json.JSONDecodeError:
        pass
    check("e00/regression", passed,
          {"returncode": proc.returncode,
           "checks": len(data.get("checks", [])) if data else None,
           "stderr": proc.stderr[-300:]})
    return {"returncode": proc.returncode,
            "checks": len(data.get("checks", [])) if data else None,
            "passed": passed}


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="artifacts/e01")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    man = load_fixture("bframes_64x48")
    man2 = load_fixture("bframes_80x60")
    check("fixtures/hashes", True,
          {"64x48": man["stream_sha256"][:16],
           "80x60": man2["stream_sha256"][:16]})

    protocol_metrics = protocol_checks()
    decoder_metrics = decoder_checks(man)
    grabber_metrics = grabber_checks(man, man2)
    client_metrics = client_loop_checks(man)
    cleanup_metrics = cleanup_checks()
    e00_metrics = e00_regression()

    passed = all(c["pass"] for c in CHECKS)
    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        head = None
    try:
        import av
        pyav_version = av.__version__
    except Exception:
        pyav_version = None
    report = {
        "schema": "petit.e01.v01.v1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "scope": "offline V01; no tablet, ADB, scrcpy-server or network",
        "initial_sha": "3e617d62c2830d67d54bcc033f7ddc21236a3b14",
        "branch": "e01/captura-reloj-cuadros",
        "head_at_generation": head,
        "environment": {"python": sys.version.split()[0],
                        "pyav": pyav_version},
        "fixtures": {
            "64x48": {k: man[k] for k in
                     ("name", "width", "height", "fps", "gop", "bframes",
                      "stream_sha256", "config_sha256", "feed_pts_us",
                      "presentation_pts_us", "reordered")},
            "80x60": {k: man2[k] for k in
                      ("name", "width", "height", "fps", "gop", "bframes",
                       "stream_sha256", "config_sha256", "feed_pts_us",
                       "presentation_pts_us", "reordered")},
        },
        "checks": CHECKS,
        "metrics": {
            "protocol": protocol_metrics,
            "decoder": decoder_metrics,
            "grabber": grabber_metrics,
            "client_loop": client_metrics,
            "cleanup": cleanup_metrics,
            "e00": e00_metrics,
        },
        "verdict": "PASS" if passed else "FAIL",
        "physical_validation": {
            "status": "pending",
            "executed": False,
            "reason": "E01 was implemented offline; no tablet/ADB was used.",
            "smoke_test": "docs/e01-captura-reloj-cuadros.md#smoke-test-físico-pendiente",
        },
        "passed": passed,
    }
    (out / "v01_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(json.dumps({
        "schema": report["schema"],
        "verdict": report["verdict"],
        "checks": len(CHECKS),
        "failed": [c["id"] for c in CHECKS if not c["pass"]],
        "report": str(out / "v01_report.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
