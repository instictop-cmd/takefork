from __future__ import annotations


import numpy as np
import pytest

from media_helpers import (
    decode_jpeg_gray,
    encode_frames,
    read_frame_index,
)
from takefork.media import extract_frame_jpeg, extract_frame_jpeg_file
from takefork.media.errors import (
    CollisionError,
    CorruptMediaError,
    InvalidMediaRequestError,
)
from takefork.media.frames import extract_frame_jpeg as frames_extract
from takefork.media.timebase import (
    clear_timebase_cache,
    frame_pts_at_or_after,
    frame_pts_at_or_before,
    frame_pts_ms,
    frame_pts_nearest,
    frame_timeline,
    normalize_pts_seconds,
    parse_timebase,
)


def test_timebase_helpers_unit():
    assert parse_timebase("1/30000").numerator == 1
    assert parse_timebase("1/30000").denominator == 30000
    assert parse_timebase("bad") is None
    assert parse_timebase("1/0") is None
    assert normalize_pts_seconds([1.5, 1.6, 1.701]) == [0, 100, 201]
    assert normalize_pts_seconds([2.0, 2.0005, 2.0015]) == [0, 1, 2]
    assert normalize_pts_seconds([10.0, 11.0], origin=10.0) == [0, 1000]


def test_counter_timeline_uses_real_pts(media_fixtures):
    timeline = frame_timeline(media_fixtures.counter)
    assert timeline.frame_count == 40
    assert timeline.pts_ms == list(range(0, 4000, 100))
    assert timeline.duration_ms == 4000
    assert timeline.vfr is False
    assert timeline.time_base is not None
    assert timeline.frames[0].pts_ms == 0
    assert frame_pts_ms(media_fixtures.counter) == list(range(0, 4000, 100))
    assert frame_pts_at_or_before(media_fixtures.counter, 250) == 200
    assert frame_pts_at_or_after(media_fixtures.counter, 250) == 300
    assert frame_pts_nearest(media_fixtures.counter, 250) == 200
    assert frame_pts_nearest(media_fixtures.counter, 251) == 300
    assert frame_pts_nearest(media_fixtures.counter, 99999) == 3900
    assert frame_pts_at_or_after(media_fixtures.counter, -50) == 0
    span = timeline.frame_span_ms(0)
    assert span == (0, 100)


def test_vfr_timeline_preserves_actual_timestamps(media_fixtures):
    timeline = frame_timeline(media_fixtures.vfr)
    expected = [
        0,
        100,
        200,
        300,
        400,
        500,
        600,
        700,
        800,
        900,
        1000,
        1200,
        1500,
        1700,
        2000,
        2200,
        2500,
        2700,
        3000,
        3200,
    ]
    assert timeline.pts_ms == expected
    assert timeline.vfr is True
    assert timeline.duration_ms == 3300
    # Not derived from frame index / nominal FPS.
    assert timeline.pts_ms[11] == 1200
    assert timeline.frames[11].pts_ms != 11 * 100
    assert timeline.nearest_pts_ms(1150) == 1200
    assert timeline.nearest_pts_ms(1100) == 1000


def test_frame_extraction_nearest_semantics(media_fixtures):
    source = media_fixtures.counter
    cases = [
        (0, 0),
        (49, 0),
        (50, 0),  # exact tie goes to the earlier frame
        (51, 1),
        (100, 1),
        (150, 1),
        (149, 1),
        (3999, 39),
        (5000, 39),  # past the end clamps to the last frame
    ]
    for pts_ms, expected_index in cases:
        data = extract_frame_jpeg(source, pts_ms)
        assert data.startswith(b"\xff\xd8")
        image = decode_jpeg_gray(data)
        assert image.shape == (90, 160)
        assert read_frame_index(image) == expected_index, pts_ms
    # The re-exported name in frames is the same function.
    assert frames_extract is extract_frame_jpeg


def test_frame_extraction_vfr_uses_real_timestamps(media_fixtures):
    timeline = frame_timeline(media_fixtures.vfr)
    for target in (0, 100, 950, 1050, 1100, 1150, 1650, 2300, 3300, 4000):
        expected_index = timeline.nearest_index(target)
        image = decode_jpeg_gray(extract_frame_jpeg(media_fixtures.vfr, target))
        assert read_frame_index(image) == expected_index, target


def test_frame_extraction_handles_webm_odd_and_unicode(media_fixtures):
    webm_image = decode_jpeg_gray(extract_frame_jpeg(media_fixtures.webm, 500))
    assert read_frame_index(webm_image) == 5
    odd = decode_jpeg_gray(extract_frame_jpeg(media_fixtures.odd, 0))
    assert odd.shape == (91, 121)
    unicode_image = decode_jpeg_gray(extract_frame_jpeg(media_fixtures.unicode, 1200))
    assert read_frame_index(unicode_image) == 12


def test_frame_extraction_rotation_and_scaling(media_fixtures):
    data = extract_frame_jpeg(media_fixtures.rotated, 0)
    image = decode_jpeg_gray(data)
    # Raw 160x90 with rotation metadata -> display-oriented 90x160 portrait.
    assert image.shape == (160, 90)
    bright = np.argwhere(image > 128)
    assert bright.size > 0
    # Original top-left white marker rotates to the bottom-left in display space.
    assert bright[:, 1].mean() < 35
    assert bright[:, 0].mean() > 110
    scaled = decode_jpeg_gray(extract_frame_jpeg(media_fixtures.rotated, 0, max_width=45))
    assert scaled.shape == (80, 45)
    # Never upscale.
    small = decode_jpeg_gray(extract_frame_jpeg(media_fixtures.counter, 0, max_width=320))
    assert small.shape == (90, 160)
    low_q = extract_frame_jpeg(media_fixtures.retry, 4000, quality=20)
    high_q = extract_frame_jpeg(media_fixtures.retry, 4000, quality=95)
    assert len(low_q) < len(high_q)
    assert low_q != high_q


def test_frame_extraction_delayed_video_timeline(tmp_path):
    """A video stream that starts 1 s after container start still extracts frame-accurately."""
    frames = []
    for index in range(12):
        frame = np.full((90, 160), 30, dtype=np.uint8)
        for bit in range(6):
            if (index >> bit) & 1:
                x0 = 6 + bit * 14
                frame[6:20, x0 : x0 + 10] = 230
        frames.append(frame)
    source = encode_frames(
        tmp_path / "delayed.mp4",
        frames,
        fps=10,
        extra_vf="setpts=PTS+1.0/TB",
    )
    timeline = frame_timeline(source)
    assert timeline.pts_ms[:4] == [0, 100, 200, 300]
    for index, pts in enumerate(timeline.pts_ms):
        image = decode_jpeg_gray(extract_frame_jpeg(source, pts))
        assert read_frame_index(image) == index


def test_frame_file_variant_is_atomic_and_does_not_overwrite(media_fixtures, tmp_path):
    dest = tmp_path / "nested" / "frame.jpg"
    out = extract_frame_jpeg_file(media_fixtures.counter, 300, dest)
    assert out == dest
    assert dest.is_file()
    assert read_frame_index(decode_jpeg_gray(dest.read_bytes())) == 3
    original = dest.read_bytes()
    with pytest.raises(CollisionError):
        extract_frame_jpeg_file(media_fixtures.counter, 700, dest)
    assert dest.read_bytes() == original
    out = extract_frame_jpeg_file(media_fixtures.counter, 700, dest, overwrite=True)
    assert out == dest
    assert read_frame_index(decode_jpeg_gray(dest.read_bytes())) == 7
    assert not list(dest.parent.glob(".takefork-*"))


def test_frame_extraction_validation_and_errors(media_fixtures, tmp_path):
    with pytest.raises(InvalidMediaRequestError):
        extract_frame_jpeg(media_fixtures.counter, -1)
    with pytest.raises(InvalidMediaRequestError):
        extract_frame_jpeg(media_fixtures.counter, True)  # type: ignore[arg-type]
    with pytest.raises(InvalidMediaRequestError):
        extract_frame_jpeg(media_fixtures.counter, "100")  # type: ignore[arg-type]
    with pytest.raises(InvalidMediaRequestError):
        extract_frame_jpeg(media_fixtures.counter, 0, max_width=0)
    with pytest.raises(InvalidMediaRequestError):
        extract_frame_jpeg(media_fixtures.counter, 0, quality=101)
    with pytest.raises(CorruptMediaError):
        extract_frame_jpeg(media_fixtures.corrupt, 0)
    assert frames_extract(media_fixtures.counter, 0)


def test_timebase_cache_clear(media_fixtures):
    clear_timebase_cache()
    first = frame_timeline(media_fixtures.counter)
    second = frame_timeline(media_fixtures.counter)
    assert first is second
