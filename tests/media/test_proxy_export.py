from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from media_helpers import (
    FFPROBE,
    decode_frame_indices,
    decode_raw_gray,
    run_cmd,
)
from takefork.media import (
    render_clip,
    make_review_proxy,
    needs_review_proxy,
    probe_media,
)
from takefork.media import export as export_mod
from takefork.media import proxy as proxy_mod
from takefork.media.errors import (
    CollisionError,
    CorruptMediaError,
    InvalidMediaRequestError,
    RenderError,
    SourceNotFoundError,
)
from takefork.media.export import RenderedClip, _duration_tolerance_ms
from takefork.media.timebase import frame_pts_ms


def _ffprobe_streams(path: Path) -> list[dict]:
    raw = run_cmd(
        [
            FFPROBE,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,pix_fmt,width,height",
            "-of",
            "json",
            str(path),
        ]
    ).stdout
    import json

    return json.loads(raw)["streams"]


def _assert_faststart(path: Path) -> None:
    data = path.read_bytes()
    moov = data.find(b"moov")
    mdat = data.find(b"mdat")
    assert moov != -1 and mdat != -1
    assert moov < mdat, "moov atom must precede mdat for faststart playback"


def _expected_indices(source: Path, start_ms: int, end_ms: int) -> list[int]:
    return [
        index
        for index, pts in enumerate(frame_pts_ms(source))
        if start_ms <= pts < end_ms
    ]


def _assert_silent_h264_mp4(path: Path) -> None:
    streams = _ffprobe_streams(path)
    assert [s["codec_type"] for s in streams] == ["video"]
    assert streams[0]["codec_name"] == "h264"
    assert streams[0]["pix_fmt"] == "yuv420p"
    _assert_faststart(path)


def test_review_proxy_is_silent_browser_ready_and_atomic(media_fixtures, tmp_path):
    source = media_fixtures.audio
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    dest = tmp_path / "nested" / "proxy.mp4"
    result = make_review_proxy(source, dest)
    assert result == dest
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    probe = probe_media(dest)
    assert probe.video_codec == "h264"
    assert probe.container == "mp4"
    assert probe.audio_present is False
    assert probe.audio_codec is None
    assert probe.duration_ms == 1000
    assert (probe.width, probe.height) == (160, 90)
    assert probe.rotation == 0
    assert probe.playback_direct is True
    assert needs_review_proxy(probe) is False
    _assert_silent_h264_mp4(dest)
    assert not list(dest.parent.glob(".takefork-*"))


def test_review_proxy_preserves_rotation_orientation(media_fixtures, tmp_path):
    dest = tmp_path / "proxy_rot.mp4"
    make_review_proxy(media_fixtures.rotated, dest)
    probe = probe_media(dest)
    assert (probe.width, probe.height) == (90, 160)
    assert probe.rotation == 0
    frames = decode_raw_gray(dest)
    assert frames.shape == (10, 160, 90)
    bright = np.argwhere(frames[0] > 128)
    assert bright[:, 1].mean() < 35  # left
    assert bright[:, 0].mean() > 110  # bottom
    _assert_silent_h264_mp4(dest)


def test_review_proxy_odd_dimensions_padded_even(media_fixtures, tmp_path):
    dest = tmp_path / "proxy_odd.mp4"
    make_review_proxy(media_fixtures.odd, dest)
    probe = probe_media(dest)
    assert (probe.width, probe.height) == (122, 92)
    assert probe.width % 2 == 0 and probe.height % 2 == 0
    assert probe.duration_ms == 1000
    _assert_silent_h264_mp4(dest)


def test_review_proxy_preserves_vfr_timing(media_fixtures, tmp_path):
    dest = tmp_path / "proxy_vfr.mp4"
    make_review_proxy(media_fixtures.vfr, dest)
    assert frame_pts_ms(dest) == frame_pts_ms(media_fixtures.vfr)
    probe = probe_media(dest)
    assert probe.duration_ms == 3300
    assert decode_frame_indices(dest) == list(range(20))
    _assert_silent_h264_mp4(dest)


def test_review_proxy_downscales_bounded_and_handles_collisions(media_fixtures, tmp_path):
    dest = tmp_path / "small.mp4"
    make_review_proxy(media_fixtures.counter, dest, probe_media(media_fixtures.counter), max_long_side=64)
    probe = probe_media(dest)
    assert (probe.width, probe.height) == (64, 36)
    original = dest.read_bytes()
    with pytest.raises(CollisionError):
        make_review_proxy(media_fixtures.counter, dest, overwrite=False)
    assert dest.read_bytes() == original
    make_review_proxy(media_fixtures.rotated, dest, overwrite=True)
    assert probe_media(dest).width == 90
    with pytest.raises(SourceNotFoundError):
        make_review_proxy(tmp_path / "missing.mp4", tmp_path / "x.mp4")
    with pytest.raises(CorruptMediaError):
        make_review_proxy(media_fixtures.corrupt, tmp_path / "bad.mp4")
    directory = tmp_path / "dir-target"
    directory.mkdir()
    with pytest.raises(CollisionError):
        make_review_proxy(media_fixtures.counter, directory)


def test_review_proxy_failure_cleans_temp(monkeypatch, media_fixtures, tmp_path):
    dest = tmp_path / "fail.mp4"

    class Failed:
        returncode = 1

    monkeypatch.setattr(proxy_mod, "run_tool", lambda *a, **k: Failed())
    with pytest.raises(RenderError):
        make_review_proxy(media_fixtures.counter, dest, overwrite=True)
    assert not dest.exists()
    assert not list(tmp_path.glob(".takefork-proxy-*"))


def test_render_clip_frame_accurate_and_typed_result(media_fixtures, tmp_path):
    source = media_fixtures.counter
    dest = tmp_path / "nested" / "clip.mp4"
    clip = render_clip(source, 300, 800, dest)
    assert isinstance(clip, RenderedClip)
    assert clip.path == dest
    assert (clip.start_ms, clip.end_ms, clip.duration_ms) == (300, 800, 500)
    assert clip.size_bytes == dest.stat().st_size
    assert clip.sha256 == hashlib.sha256(dest.read_bytes()).hexdigest()
    assert (clip.width, clip.height) == (160, 90)
    assert clip.duration == 500
    assert clip.as_dict()["start_ms"] == 300
    assert decode_frame_indices(dest) == [3, 4, 5, 6, 7]
    assert _expected_indices(source, 300, 800) == [3, 4, 5, 6, 7]
    probe = probe_media(dest)
    assert probe.audio_present is False
    assert probe.video_codec == "h264"
    assert probe.container == "mp4"
    assert probe.width % 2 == 0 and probe.height % 2 == 0
    _assert_silent_h264_mp4(dest)
    assert not list(dest.parent.glob(".takefork-clip-*"))


def test_render_clip_boundaries_use_actual_pts(media_fixtures, tmp_path):
    source = media_fixtures.counter
    for start, end in [(0, 500), (50, 150), (1250, 2780), (2350, 3850), (3900, 4000)]:
        dest = tmp_path / f"clip_{start}_{end}.mp4"
        clip = render_clip(source, start, end, dest, overwrite=True)
        expected = _expected_indices(source, start, end)
        assert decode_frame_indices(dest) == expected, (start, end)
        tolerance = max(100.0, 50.0)
        assert abs(clip.duration_ms - (end - start)) <= tolerance
        # Frame count matches expected even when the requested range is unaligned.
        assert len(decode_raw_gray(dest)) == len(expected)


def test_render_clip_long_keyframe_gap_reencodes_at_boundaries(media_fixtures, tmp_path):
    source = media_fixtures.long_gop
    dest = tmp_path / "long_gop_clip.mp4"
    clip = render_clip(source, 2350, 4650, dest)
    expected = _expected_indices(source, 2350, 4650)
    assert len(expected) > 10
    assert decode_frame_indices(dest) == expected
    assert clip.duration_ms == 2300
    _assert_silent_h264_mp4(dest)


def test_render_clip_vfr_preserves_timing_and_frames(media_fixtures, tmp_path):
    source = media_fixtures.vfr
    dest = tmp_path / "vfr_clip.mp4"
    clip = render_clip(source, 1100, 2550, dest)
    expected_indices = _expected_indices(source, 1100, 2550)
    assert expected_indices == [11, 12, 13, 14, 15, 16]
    assert decode_frame_indices(dest) == expected_indices
    source_pts = frame_pts_ms(source)
    source_in = [source_pts[index] for index in expected_indices]
    output_pts = frame_pts_ms(dest)
    assert output_pts == [pts - source_in[0] for pts in source_in]
    assert output_pts == [0, 300, 500, 800, 1000, 1300]
    from takefork.media.probe import media_details

    tolerance = _duration_tolerance_ms(source, media_details(source), 1100, 2550)
    assert abs(clip.duration_ms - 1450) <= tolerance + 1


def test_render_clip_rotated_portrait_webm_odd_and_unicode(media_fixtures, tmp_path):
    rot_dest = tmp_path / "rot_clip.mp4"
    rot_clip = render_clip(media_fixtures.rotated, 100, 500, rot_dest)
    assert (rot_clip.width, rot_clip.height) == (90, 160)
    frames = decode_raw_gray(rot_dest)
    assert frames.shape == (4, 160, 90)
    bright = np.argwhere(frames[0] > 128)
    assert bright[:, 1].mean() < 35 and bright[:, 0].mean() > 110
    assert probe_media(rot_dest).rotation == 0
    _assert_silent_h264_mp4(rot_dest)

    webm_dest = tmp_path / "webm_clip.mp4"
    webm_clip = render_clip(media_fixtures.webm, 1000, 2500, webm_dest)
    assert decode_frame_indices(webm_dest) == _expected_indices(media_fixtures.webm, 1000, 2500)
    assert webm_clip.duration_ms == 1500
    _assert_silent_h264_mp4(webm_dest)

    odd_dest = tmp_path / "odd_clip.mp4"
    odd_clip = render_clip(media_fixtures.odd, 0, 500, odd_dest)
    assert (odd_clip.width, odd_clip.height) == (122, 92)
    assert odd_clip.width % 2 == 0 and odd_clip.height % 2 == 0
    _assert_silent_h264_mp4(odd_dest)

    unicode_dest = tmp_path / "ünïcode dir" / "clip [1] | ü.mp4"
    unicode_clip = render_clip(media_fixtures.unicode, 100, 400, unicode_dest)
    assert unicode_clip.path == unicode_dest
    assert decode_frame_indices(unicode_dest) == [1, 2, 3]


def test_render_clip_collision_overwrite_and_atomicity(media_fixtures, tmp_path):
    dest = tmp_path / "collision.mp4"
    dest.write_bytes(b"existing")
    with pytest.raises(CollisionError) as exc:
        render_clip(media_fixtures.counter, 0, 300, dest)
    assert exc.value.code == "collision"
    assert dest.read_bytes() == b"existing"
    assert not list(tmp_path.glob(".takefork-clip-*"))
    clip = render_clip(media_fixtures.counter, 0, 300, dest, overwrite=True)
    assert clip.duration_ms == 300
    assert dest.read_bytes() != b"existing"
    directory = tmp_path / "a-directory"
    directory.mkdir()
    with pytest.raises(CollisionError):
        render_clip(media_fixtures.counter, 0, 300, directory, overwrite=True)


def test_render_clip_validation_and_failure_cleanup(monkeypatch, media_fixtures, tmp_path):
    source = media_fixtures.counter
    with pytest.raises(InvalidMediaRequestError):
        render_clip(source, -1, 100, tmp_path / "x.mp4")
    with pytest.raises(InvalidMediaRequestError):
        render_clip(source, 500, 500, tmp_path / "x.mp4")
    with pytest.raises(InvalidMediaRequestError):
        render_clip(source, 500, 400, tmp_path / "x.mp4")
    with pytest.raises(InvalidMediaRequestError):
        render_clip(source, 0, 4001, tmp_path / "x.mp4")
    with pytest.raises(InvalidMediaRequestError):
        render_clip(source, True, 100, tmp_path / "x.mp4")  # type: ignore[arg-type]
    with pytest.raises(SourceNotFoundError):
        render_clip(tmp_path / "missing.mp4", 0, 100, tmp_path / "x.mp4")
    with pytest.raises(CorruptMediaError):
        render_clip(media_fixtures.corrupt, 0, 100, tmp_path / "x.mp4")

    dest = tmp_path / "fail.mp4"

    class Failed:
        returncode = 1
        stdout = b""
        stderr = b""

    monkeypatch.setattr(export_mod, "run_tool", lambda *a, **k: Failed())
    with pytest.raises(RenderError):
        render_clip(source, 0, 300, dest)
    assert not dest.exists()
    assert not list(tmp_path.glob(".takefork-clip-*"))


def test_render_clip_caller_compatibility_shapes(media_fixtures, tmp_path):
    source = media_fixtures.counter
    # Documented positional form.
    a = render_clip(source, 0, 200, tmp_path / "a.mp4")
    assert a.duration_ms == 200
    # CLI backend keyword form (source= alias).
    b = render_clip(source=source, destination=tmp_path / "b.mp4", start_ms=0, end_ms=200)
    assert b.duration_ms == 200
    # Service adapter fallback positional order: (source, destination, start_ms, end_ms).
    c = render_clip(source, tmp_path / "c.mp4", 0, 200)
    assert c.duration_ms == 200
    assert decode_frame_indices(tmp_path / "c.mp4") == [0, 1]
    # Service adapter first call raises TypeError before body; fallback works.
    with pytest.raises(TypeError):
        render_clip(source, tmp_path / "d.mp4", start_ms=0, end_ms=200)
    # Explicit keyword form.
    e = render_clip(original=source, start_ms=0, end_ms=200, destination=tmp_path / "e.mp4")
    assert e.duration_ms == 200


def test_canonical_sample_render_if_available(tmp_path):
    from takefork import paths

    recording = paths.sample_data_dir() / "recording.mp4"
    if not recording.is_file():
        pytest.skip("canonical sample recording is not present")
    before = hashlib.sha256(recording.read_bytes()).hexdigest()
    demo = render_clip(recording, 18000, 32000, tmp_path / "demo.mp4")
    evidence = render_clip(recording, 3000, 13000, tmp_path / "evidence-a.mp4")
    assert abs(demo.duration_ms - 14000) <= 50
    assert abs(evidence.duration_ms - 10000) <= 50
    assert demo.width % 2 == 0 and demo.height % 2 == 0
    _assert_silent_h264_mp4(demo.path)
    _assert_silent_h264_mp4(evidence.path)
    assert hashlib.sha256(recording.read_bytes()).hexdigest() == before
