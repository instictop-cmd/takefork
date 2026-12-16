from __future__ import annotations

import math
import re

import pytest

from takefork.core.models import FrameCandidate, TimeRange
from takefork.media.errors import (
    CorruptMediaError,
    InvalidMediaRequestError,
    SourceNotFoundError,
)
from takefork.media.sampling import (
    COARSE_CHANGE_THRESHOLD,
    CONCURRENCY,
    DEDUPE_NEIGHBORHOOD_MS,
    PERIODIC_MAX_GAP_MS,
    REFINEMENT_RESERVE_FRACTION,
    TILE_CHANGE_THRESHOLD,
    WINDOW_MAX_FRAMES,
    WINDOW_MAX_MS,
    pack_windows,
    pack_windows_json,
    sample_media,
)
from takefork.media.timebase import frame_pts_ms


def _cands(points):
    return [FrameCandidate(pts_ms=p, retained_reason="periodic") for p in points]


def _span_list(spans):
    return [(span.start_ms, span.end_ms) for span in spans]


def _assert_window_invariants(result, included, duration_ms):
    previous_index = -1
    covered = []
    seen_pts = []
    for window in result.windows:
        assert window.index == previous_index + 1
        previous_index = window.index
        assert 0 <= window.start_ms < window.end_ms
        assert window.end_ms - window.start_ms <= WINDOW_MAX_MS
        assert window.end_ms <= duration_ms
        assert 1 <= len(window.frames) <= WINDOW_MAX_FRAMES
        pts = [frame.pts_ms for frame in window.frames]
        assert pts == sorted(pts)
        assert len(pts) == len(set(pts))
        for frame in window.frames:
            assert window.start_ms <= frame.pts_ms < window.end_ms
            assert any(span.start_ms <= frame.pts_ms < span.end_ms for span in included)
            seen_pts.append(frame.pts_ms)
        covered.append((window.start_ms, window.end_ms))
    # Windows are ordered and non-overlapping.
    for first, second in zip(covered, covered[1:]):
        assert first[1] <= second[0]
    # Planned requests fit the budget after the refinement reserve.
    assert result.planned_requests == len(result.windows)
    assert (
        result.refinement_reserve
        == math.floor(result.hard_cap * REFINEMENT_RESERVE_FRACTION + 1e-9)
        or result.hard_cap == 1
    )
    assert result.planned_requests <= result.hard_cap - result.refinement_reserve
    assert result.planned_requests <= result.hard_cap
    assert result.refinement_estimate == min(result.refinement_reserve, result.planned_requests)
    assert len(seen_pts) == len(set(seen_pts))
    return seen_pts


def test_pack_windows_full_coverage_and_constraints():
    candidates = _cands(range(0, 36000, 1000))
    result = pack_windows(candidates, [TimeRange(start_ms=0, end_ms=36000)], 36000, 60)
    pts = _assert_window_invariants(result, [TimeRange(start_ms=0, end_ms=36000)], 36000)
    assert pts == list(range(0, 36000, 1000))
    assert result.unscanned_spans == []
    assert result.warning is None
    assert result.planned_requests == 6
    assert result.refinement_reserve == 12
    assert result.refinement_estimate == 6
    assert result.hard_cap == 60
    assert result.excluded_spans == []
    for window in result.windows:
        assert window.end_ms - window.start_ms == 6000


def test_pack_windows_budget_reserve_and_prefix():
    candidates = _cands(range(0, 36000, 1000))
    expected_reserve = {1: 0, 2: 0, 3: 0, 4: 0, 5: 1, 10: 2, 60: 12}
    for cap, reserve in expected_reserve.items():
        result = pack_windows(candidates, None, 36000, cap)
        assert result.hard_cap == cap
        assert result.refinement_reserve == reserve
        assert result.planned_requests <= cap - reserve
        full = [TimeRange(start_ms=0, end_ms=36000)]
        pts = _assert_window_invariants(result, full, 36000)
        if cap >= 6:
            assert result.planned_requests == 6
            assert result.unscanned_spans == []
            assert result.warning is None
            assert pts == list(range(0, 36000, 1000))
        else:
            expected_windows = cap if cap <= 4 else cap - reserve
            assert result.planned_requests == expected_windows
            assert result.warning is not None
            assert "unscanned" in result.warning.lower()
            assert "budget" in result.warning.lower()
            # Contiguous coverage prefix from zero.
            assert result.windows[0].start_ms == 0
            covered_end = result.windows[-1].end_ms
            assert _span_list(result.unscanned_spans) == [(covered_end, 36000)]
            assert result.excluded_spans == []


def test_pack_windows_dense_split_and_downsample():
    dense = _cands(range(0, 6000, 100))
    full = [TimeRange(start_ms=0, end_ms=6000)]

    split = pack_windows(dense, full, 6000, 60)
    assert split.planned_requests == 10  # 60 frames / 6 per window
    assert split.unscanned_spans == []
    assert split.warning is None
    pts = _assert_window_invariants(split, full, 6000)
    assert pts == list(range(0, 6000, 100))

    tight = pack_windows(dense, full, 6000, 10)  # main budget 8 < 10
    assert tight.planned_requests == 1
    window = tight.windows[0]
    assert (window.start_ms, window.end_ms) == (0, 6000)
    assert len(window.frames) == 6
    assert window.frames[0].pts_ms == 0
    assert window.frames[-1].pts_ms == 5900
    assert tight.unscanned_spans == []

    exact = pack_windows(dense, full, 6000, 12)  # reserve 2, main budget 10
    assert exact.planned_requests == 10
    exact_pts = _assert_window_invariants(exact, full, 6000)
    assert exact_pts == list(range(0, 6000, 100))


def test_pack_windows_multiple_spans_filters_candidates_and_custom_limits():
    candidates = _cands([0, 1000, 2000, 5000, 6000, 10000, 11000, 12000, 14000, 17000, 99999])
    included = [TimeRange(start_ms=0, end_ms=5000), TimeRange(start_ms=10000, end_ms=17000)]
    result = pack_windows(candidates, included, 17000, 60, max_window_ms=4000, max_window_frames=2)
    pts = _assert_window_invariants(result, included, 17000)
    # Excluded points (-100, 5000, 6000, 17000, 99999) must not appear.
    assert set(pts) == {0, 1000, 2000, 10000, 11000, 12000, 14000}
    assert 5000 not in pts and 6000 not in pts and 17000 not in pts and 99999 not in pts
    assert _span_list(result.included_spans) == [(0, 5000), (10000, 17000)]
    assert _span_list(result.excluded_spans) == [(5000, 10000)]
    # 4000-5000 had no candidates inside the first span, so it is unscanned.
    assert _span_list(result.unscanned_spans) == [(4000, 5000)]
    for window in result.windows:
        assert window.end_ms - window.start_ms <= 4000
        assert len(window.frames) <= 2
    # Duplicate points keep the first occurrence.
    dup = pack_windows(
        [
            FrameCandidate(pts_ms=0, retained_reason="first"),
            FrameCandidate(pts_ms=0, retained_reason="second"),
            FrameCandidate(pts_ms=1000, retained_reason="periodic"),
        ],
        None,
        2000,
        60,
    )
    kept = [frame for window in dup.windows for frame in window.frames if frame.pts_ms == 0]
    assert len(kept) == 1 and kept[0].retained_reason == "first"


def test_pack_windows_no_candidates_and_validation():
    empty = pack_windows([], None, 5000, 60)
    assert empty.windows == []
    assert _span_list(empty.unscanned_spans) == [(0, 5000)]
    assert empty.warning is not None
    assert empty.planned_requests == 0
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 0, 60)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 5000, 0)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 5000, 60, max_window_ms=6001)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 5000, 60, max_window_frames=7)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 5000, 60, max_window_frames=0)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 5000, 60, reserve_fraction=1.0)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], None, 5000, 60, concurrency=0)
    with pytest.raises(InvalidMediaRequestError):
        pack_windows([], [TimeRange(start_ms=6000, end_ms=7000)], 5000, 60)
    data = pack_windows_json(_cands([0, 1000]), None, 5000, 60)
    assert data["planned_requests"] == len(data["windows"])
    assert CONCURRENCY == 2


def test_pack_windows_prefix_with_multiple_spans():
    candidates = _cands(range(0, 20000, 500))
    included = [TimeRange(start_ms=0, end_ms=8000), TimeRange(start_ms=12000, end_ms=20000)]
    result = pack_windows(candidates, included, 20000, 2)
    # reserve 0, main 2: covers first 12 s of the first span only.
    assert result.planned_requests == 2
    assert [(w.start_ms, w.end_ms) for w in result.windows] == [
        (0, 6000),
        (6000, 8000),
    ]
    assert _span_list(result.unscanned_spans) == [(12000, 20000)]
    assert result.warning is not None


def test_sample_static_periodic_coverage(media_fixtures):
    result = sample_media(media_fixtures.static, 8000, None, 60)
    assert result.duration_ms == 8000
    assert result.sampler_version
    assert result.included_spans == [TimeRange(start_ms=0, end_ms=8000)]
    assert result.excluded_spans == []
    assert result.candidates
    assert result.total_candidate_frames == len(result.candidates)
    assert result.hard_cap == 60
    assert result.refinement_reserve == 12
    assert result.planned_requests <= 48
    assert result.unscanned_spans == []
    assert result.warning is None
    actual = set(frame_pts_ms(media_fixtures.static))
    pts = [c.pts_ms for c in result.candidates]
    assert pts == sorted(pts)
    assert set(pts) <= actual
    assert result.candidates[0].retained_reason == "initial"
    assert result.candidates[0].pts_ms == 0
    reasons = {c.retained_reason for c in result.candidates}
    assert reasons <= {"initial", "periodic", "span_end"}
    assert "periodic" in reasons
    # Periodic coverage at least every 2 s inside the included span.
    assert max(b - a for a, b in zip(pts, pts[1:])) <= PERIODIC_MAX_GAP_MS
    assert 8000 - pts[-1] <= PERIODIC_MAX_GAP_MS
    assert len(result.candidates) <= 10
    _assert_window_invariants(result, result.included_spans, 8000)


def test_sample_cursor_only_dedupes_with_phash(media_fixtures):
    result = sample_media(media_fixtures.cursor, 8000, None, 60)
    reasons = [c.retained_reason for c in result.candidates]
    assert "change" not in reasons
    assert set(reasons) <= {"initial", "periodic", "span_end"}
    assert len(result.candidates) <= 10
    pts = [c.pts_ms for c in result.candidates]
    assert max(b - a for a, b in zip(pts, pts[1:])) <= PERIODIC_MAX_GAP_MS
    for candidate in result.candidates:
        assert candidate.phash is not None
        assert re.fullmatch(r"[0-9a-f]{16}", candidate.phash)
        assert candidate.frame_hash and re.fullmatch(r"[0-9a-f]{64}", candidate.frame_hash)
        assert candidate.tile_change is not None and candidate.coarse_change is not None
        assert candidate.tile_change >= 0 and candidate.coarse_change >= 0
    # The cursor does trip tile-level change detection, proving dedupe handled it
    # rather than the change threshold simply being unreachable.
    assert any((c.tile_change or 0) >= TILE_CHANGE_THRESHOLD for c in result.candidates)


def test_sample_change_both_sides_and_identical_retry(media_fixtures):
    result = sample_media(media_fixtures.retry, 12000, None, 60)
    actual = set(frame_pts_ms(media_fixtures.retry))
    assert all(c.pts_ms in actual for c in result.candidates)
    points = [c.pts_ms for c in result.candidates]
    assert points == sorted(points)
    assert len(points) == len(set(points))
    assert max(b - a for a, b in zip(points, points[1:])) <= PERIODIC_MAX_GAP_MS
    changes = [c for c in result.candidates if c.retained_reason == "change"]
    assert len(changes) >= 2
    first_change = next(c for c in changes if 3900 <= c.pts_ms <= 4800)
    second_change = next(c for c in changes if 6900 <= c.pts_ms <= 7800)
    assert second_change.pts_ms - first_change.pts_ms > DEDUPE_NEIGHBORHOOD_MS
    assert first_change.phash != second_change.phash
    # Both sides of each meaningful change are retained.
    for change in (first_change, second_change):
        assert max(change.coarse_change or 0.0, change.tile_change or 0.0) >= min(
            COARSE_CHANGE_THRESHOLD, TILE_CHANGE_THRESHOLD
        )
        previous = [c for c in result.candidates if c.pts_ms < change.pts_ms][-1]
        assert change.pts_ms - previous.pts_ms <= 500
        assert previous.retained_reason in ("pre_change", "periodic", "initial")
        assert change.pts_ms - previous.pts_ms <= 350 or previous.retained_reason == "pre_change"
    # The identical screen returning later still has retained observations.
    later = [c for c in result.candidates if c.pts_ms >= 7000]
    assert len(later) >= 2
    assert any(c.phash == result.candidates[0].phash for c in later)
    assert result.unscanned_spans == []
    _assert_window_invariants(result, result.included_spans, 12000)


def test_sample_excluded_spans_never_sampled(media_fixtures):
    included = [TimeRange(start_ms=200, end_ms=1800), TimeRange(start_ms=2600, end_ms=3800)]
    result = sample_media(media_fixtures.counter, 4000, included, 60)
    assert result.included_spans == included
    assert result.excluded_spans == [
        TimeRange(start_ms=0, end_ms=200),
        TimeRange(start_ms=1800, end_ms=2600),
        TimeRange(start_ms=3800, end_ms=4000),
    ]
    for candidate in result.candidates:
        assert 200 <= candidate.pts_ms < 1800 or 2600 <= candidate.pts_ms < 3800
    for window in result.windows:
        assert (200 <= window.start_ms < 1800) or (2600 <= window.start_ms < 3800)
        for frame in window.frames:
            assert 200 <= frame.pts_ms < 1800 or 2600 <= frame.pts_ms < 3800
    assert result.unscanned_spans == []
    assert result.warning is None
    assert result.planned_requests <= 48
    # Both included spans are covered by windows.
    covered = [(w.start_ms, w.end_ms) for w in result.windows]
    assert (200, 1800) in covered
    assert (2600, 3800) in covered


def test_sample_budget_exhaustion_returns_prefix_and_warning(media_fixtures):
    result = sample_media(media_fixtures.static, 8000, None, 1)
    assert result.hard_cap == 1
    assert result.refinement_reserve == 0
    assert result.planned_requests == 1
    assert result.warning is not None
    assert "unscanned" in result.warning.lower()
    assert len(result.windows) == 1
    assert (result.windows[0].start_ms, result.windows[0].end_ms) == (0, 6000)
    assert _span_list(result.unscanned_spans) == [(6000, 8000)]

    two = sample_media(media_fixtures.static, 8000, None, 2)
    assert two.refinement_reserve == 0
    assert two.planned_requests == 2
    assert two.unscanned_spans == []
    assert two.warning is None


def test_sample_vfr_uses_actual_native_pts(media_fixtures):
    timeline = frame_pts_ms(media_fixtures.vfr)
    assert timeline[:12] == [0, 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000, 1200]
    result = sample_media(media_fixtures.vfr, 3300, None, 60)
    actual = set(timeline)
    assert result.candidates
    for candidate in result.candidates:
        assert candidate.pts_ms in actual
    assert result.candidates[0].pts_ms == 0
    # Sampling is restricted to native frame timestamps, not a synthetic 250 ms grid.
    assert [c.pts_ms for c in result.candidates][:5] == [0, 300, 600, 900, 1200]
    _assert_window_invariants(result, result.included_spans, 3300)


def test_sample_rotated_portrait_and_unicode_paths(media_fixtures):
    rotated = sample_media(media_fixtures.rotated, 1000, None, 60)
    assert rotated.candidates
    assert rotated.windows
    assert all(0 <= c.pts_ms < 1000 for c in rotated.candidates)
    _assert_window_invariants(rotated, rotated.included_spans, 1000)
    unicode_result = sample_media(media_fixtures.unicode, 4000, None, 60)
    assert unicode_result.candidates
    _assert_window_invariants(unicode_result, unicode_result.included_spans, 4000)


def test_sample_validation_and_corrupt_input(media_fixtures, tmp_path):
    with pytest.raises(InvalidMediaRequestError):
        sample_media(media_fixtures.counter, 0, None, 60)
    with pytest.raises(InvalidMediaRequestError):
        sample_media(media_fixtures.counter, 4000, None, 0)
    with pytest.raises(InvalidMediaRequestError):
        sample_media(media_fixtures.counter, 4000, None, 60, concurrency=0)
    with pytest.raises(CorruptMediaError):
        sample_media(media_fixtures.corrupt, 4000, None, 60)
    with pytest.raises(InvalidMediaRequestError):
        sample_media(media_fixtures.counter, 4000, [TimeRange(start_ms=5000, end_ms=6000)], 60)
    with pytest.raises(SourceNotFoundError):
        sample_media(tmp_path / "missing.mp4", 4000, None, 60)


def test_default_concurrency_and_sampler_version(media_fixtures):
    from takefork.core.models import DEFAULT_SAMPLER_VERSION

    result = sample_media(media_fixtures.static, 8000, None, 60)
    assert result.sampler_version == DEFAULT_SAMPLER_VERSION
