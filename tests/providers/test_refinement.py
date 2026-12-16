from __future__ import annotations

import pytest

from takefork.core.models import Observation, Origin, PlannedWindow, TimeRange
from takefork.providers.pipeline import coerce_windows
from takefork.providers.refinement import (
    REFINEMENT_INTERVAL_MS,
    REFINEMENT_RADIUS_MS,
    find_uncertainty_interval,
    generate_refinement_pts,
    merge_refinement_observations,
    plan_refinement_requests,
)


def _obs(
    pts_ms, question_id="error", probability=0.9, *, origin=Origin.LIVE_GEMINI, confidence=0.8
):
    return Observation(
        id=f"{question_id}-{pts_ms}",
        pts_ms=pts_ms,
        question_id=question_id,
        probability=probability,
        confidence=confidence,
        origin=origin,
    )


def test_generate_refinement_pts_4hz_plus_minus_one_second_deduped():
    assert REFINEMENT_RADIUS_MS == 1000 and REFINEMENT_INTERVAL_MS == 250
    pts = generate_refinement_pts([10000])
    assert pts == [9000, 9250, 9500, 9750, 10000, 10250, 10500, 10750, 11000]
    # Duplicate/overlapping candidates dedupe to sorted unique PTS.
    overlapping = generate_refinement_pts([10250, 10000, 10000])
    assert overlapping == sorted(set(overlapping))
    assert 9750 in overlapping and 11250 in overlapping


def test_generate_refinement_pts_clamps_spans_existing_and_negative():
    # Half-open included spans: end 10500 excluded.
    pts = generate_refinement_pts([10000], included_spans=[TimeRange(start_ms=9500, end_ms=10500)])
    assert pts == [9500, 9750, 10000, 10250]
    # Tuple and mapping spans accepted; multiple spans merge filtering.
    pts2 = generate_refinement_pts(
        [10000],
        included_spans=[(9000, 9250), {"start_ms": 10750, "end_ms": 11000}],
    )
    assert pts2 == [9000, 10750]

    assert generate_refinement_pts([10000], existing_pts_ms=[9000, 10000, 11000]) == [
        9250,
        9500,
        9750,
        10250,
        10500,
        10750,
    ]
    # Negative timestamps are dropped, never negative.
    assert all(p >= 0 for p in generate_refinement_pts([100], radius_ms=1000))
    assert generate_refinement_pts([100], radius_ms=100) == [0, 100, 200]


def test_generate_refinement_pts_validation():
    with pytest.raises(ValueError):
        generate_refinement_pts([-1])
    with pytest.raises(ValueError):
        generate_refinement_pts([True])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        generate_refinement_pts([1000], interval_ms=0)
    with pytest.raises(ValueError):
        generate_refinement_pts([1000], radius_ms=-1)
    with pytest.raises(ValueError):
        generate_refinement_pts([1000], included_spans=[(10, 10)])


def test_plan_refinement_requests_packs_windows_budget_and_truncation():
    plan = plan_refinement_requests([10000], reserve_requests=10)
    assert plan.requests == len(plan.windows) == 2
    assert plan.truncated is False
    assert plan.dropped_pts_ms == []
    assert plan.pts_ms == [9000, 9250, 9500, 9750, 10000, 10250, 10500, 10750, 11000]
    assert all(isinstance(w, PlannedWindow) for w in plan.windows)
    assert [w.index for w in plan.windows] == [0, 1]
    assert [len(w.frames) for w in plan.windows] == [6, 3]
    for window in plan.windows:
        assert window.end_ms > window.start_ms
        assert window.end_ms - window.start_ms <= 6000
        assert len(window.frames) <= 6
        assert all(frame.retained_reason == "refinement" for frame in window.frames)
        assert all(frame.frame_hash is None for frame in window.frames)
    # The planned windows are directly consumable by the pipeline.
    coerced = coerce_windows(plan.windows)
    assert [s.index for s in coerced] == [0, 1]
    assert len(coerced[0].frames) == 6

    # Reserve of one request keeps only the first window and reports dropped PTS.
    limited = plan_refinement_requests([10000], reserve_requests=1)
    assert limited.requests == 1 and len(limited.windows) == 1
    assert limited.windows[0].frames[-1].pts_ms == 10250
    assert limited.dropped_pts_ms == [10500, 10750, 11000]
    assert limited.truncated is True

    # max_requests alias and zero reserve.
    alias = plan_refinement_requests([10000], max_requests=1)
    assert alias.requests == 1
    both = plan_refinement_requests([10000], reserve_requests=2, max_requests=1)
    assert both.requests == 1
    none = plan_refinement_requests([10000], reserve_requests=0)
    assert none.requests == 0 and none.windows == [] and none.truncated is True
    assert none.dropped_pts_ms == plan.pts_ms


def test_plan_refinement_requests_respects_window_span_frame_caps_and_spans():
    # 3 points at 500ms spacing with 1000ms max span splits into two windows.
    plan = plan_refinement_requests(
        [1000, 2000],
        reserve_requests=10,
        radius_ms=500,
        interval_ms=500,
        window_max_ms=1000,
        max_frames_per_window=6,
    )
    # Generated: 500,1000,1500 and 1500,2000,2500 -> 500,1000,1500,2000,2500
    assert plan.pts_ms == [500, 1000, 1500, 2000, 2500]
    assert len(plan.windows) == 2  # [500,1000,1500] (span 1000), [2000,2500]
    assert [len(w.frames) for w in plan.windows] == [3, 2]
    for window in plan.windows:
        assert window.end_ms - window.start_ms <= 1000
        assert len(window.frames) <= 6

    # Existing PTS and included span filtering apply before packing.
    filtered = plan_refinement_requests(
        [10000],
        reserve_requests=5,
        included_spans=[TimeRange(start_ms=9500, end_ms=10500)],
        existing_pts_ms=[10000],
        radius_ms=1000,
        interval_ms=250,
        start_index=7,
    )
    assert filtered.pts_ms == [9500, 9750, 10250]
    assert [w.index for w in filtered.windows] == [7]

    with pytest.raises(ValueError):
        plan_refinement_requests([1000])
    with pytest.raises(ValueError):
        plan_refinement_requests([1000], reserve_requests=-1)
    with pytest.raises(ValueError):
        plan_refinement_requests([1000], reserve_requests=1, max_frames_per_window=7)
    with pytest.raises(ValueError):
        plan_refinement_requests([1000], reserve_requests=1, window_max_ms=0)
    with pytest.raises(ValueError):
        plan_refinement_requests([1000], reserve_requests=1, start_index=-1)


def test_plan_exposes_serializable_summary():
    plan = plan_refinement_requests([10000], reserve_requests=1)
    summary = plan.to_dict()
    assert summary["requests"] == 1
    assert summary["truncated"] is True
    assert summary["dropped_pts_ms"] == [10500, 10750, 11000]
    assert summary["windows"][0]["frames"][0]["pts_ms"] == 9000


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------


def test_merge_refinement_observations_dedupes_and_prefers_new():
    existing = [
        _obs(10000, probability=0.9),
        _obs(10000, question_id="success", probability=0.1),
        _obs(9000, probability=0.1),
    ]
    refined = [
        _obs(10000, probability=0.96),
        _obs(9750, probability=0.2),
        _obs(9000, question_id="success", probability=0.05),
    ]
    merged = merge_refinement_observations(existing, refined)
    assert [(o.pts_ms, o.question_id) for o in merged] == [
        (9000, "error"),
        (9000, "success"),
        (9750, "error"),
        (10000, "error"),
        (10000, "success"),
    ]
    by_key = {(o.pts_ms, o.question_id): o for o in merged}
    assert by_key[(10000, "error")].probability == 0.96  # refined wins
    assert by_key[(10000, "success")].probability == 0.1  # existing kept
    assert all(o.origin == Origin.LIVE_GEMINI for o in merged)

    keep_old = merge_refinement_observations(existing, refined, prefer_new=False)
    old_map = {(o.pts_ms, o.question_id): o for o in keep_old}
    assert old_map[(10000, "error")].probability == 0.9
    assert old_map[(9750, "error")].probability == 0.2

    # Unknown existing value is replaced even when prefer_new=False.
    unknown = [_obs(10000, probability=None)]
    filled = merge_refinement_observations(
        unknown, [_obs(10000, probability=0.87)], prefer_new=False
    )
    assert filled[0].probability == 0.87


def test_merge_refuses_to_mix_origins():
    live = [_obs(10000, origin=Origin.LIVE_GEMINI)]
    fixture = [_obs(10000, origin=Origin.SAMPLE_HAND_LABELED)]
    with pytest.raises(ValueError, match="origin"):
        merge_refinement_observations(live, fixture)
    fixture_refined = [_obs(10500, origin=Origin.SAMPLE_HAND_LABELED)]
    merged = merge_refinement_observations(fixture, fixture_refined)
    assert len(merged) == 2
    assert all(o.origin == Origin.SAMPLE_HAND_LABELED for o in merged)
    assert merge_refinement_observations([], live) == live
    assert merge_refinement_observations(live, []) == live


# ---------------------------------------------------------------------------
# Uncertainty intervals
# ---------------------------------------------------------------------------


def test_uncertainty_interval_last_matching_then_first_differing():
    observations = [
        _obs(9000, probability=0.05),
        _obs(9500, probability=0.10),
        _obs(10000, probability=0.90),
        _obs(10250, probability=0.95),
        _obs(10500, probability=0.05),
        _obs(20000, probability=0.92),
        _obs(20500, probability=0.02),
    ]
    result = find_uncertainty_interval(observations, question_id="error", anchor_ms=10000)
    assert result is not None
    assert result.last_match_pts == 10250
    assert result.first_differing_pts == 10500
    assert result.start_ms == 10250 and result.end_ms == 10500
    assert result.width_ms == 250
    assert result.last_match.probability == 0.95
    assert result.first_differing.probability == 0.05
    assert result.conflicting_pts == () and result.review_required is False
    assert result.to_dict()["direction"] == "match_to_diff"

    # Anchor near the second episode selects that pair instead.
    second = find_uncertainty_interval(observations, question_id="error", anchor_ms=20200)
    assert second is not None
    assert (second.last_match_pts, second.first_differing_pts) == (20000, 20500)


def test_uncertainty_interval_diff_to_match_onset_and_thresholds():
    observations = [
        _obs(9500, probability=0.5),  # uncertain -> ignored
        _obs(9750, probability=0.1),  # no (differs)
        _obs(10000, probability=0.79),  # still uncertain at 0.80 threshold
        _obs(10250, probability=0.80),  # yes (matches)
        _obs(10500, probability=0.85),
        _obs(10750, probability=None),  # unknown ignored
    ]
    onset = find_uncertainty_interval(
        observations, question_id="error", anchor_ms=10000, direction="diff_to_match"
    )
    assert onset is not None
    assert onset.last_match_pts == 10250
    assert onset.first_differing_pts == 9750
    assert onset.start_ms == 9750 and onset.end_ms == 10250
    assert onset.to_dict()["last_match_probability"] == 0.8
    assert onset.to_dict()["first_differing_probability"] == 0.1

    # match_to_diff has no matching->differing pair in this series.
    assert (
        find_uncertainty_interval(observations, question_id="error", direction="match_to_diff")
        is None
    )
    # Different question ids are ignored.
    assert find_uncertainty_interval(observations, question_id="success", anchor_ms=10000) is None
    # expected_yes=False flips matching/differing semantics.
    flipped_series = [_obs(9500, probability=0.05), _obs(10000, probability=0.95)]
    flipped = find_uncertainty_interval(
        flipped_series,
        question_id="error",
        expected_yes=False,
        anchor_ms=9700,
        direction="match_to_diff",
    )
    assert flipped is not None
    assert (flipped.last_match_pts, flipped.first_differing_pts) == (9500, 10000)


def test_uncertainty_interval_handles_conflicts_and_review_flag():
    observations = [
        _obs(9000, probability=0.95),
        _obs(9500, probability=0.95),
        # Conflicting strong outcomes at the same timestamp are skipped for
        # boundary selection and reported on any interval spanning them.
        _obs(9750, probability=0.96),
        _obs(9750, probability=0.04, confidence=0.9),
        _obs(10000, probability=0.03),
    ]
    result = find_uncertainty_interval(observations, question_id="error", anchor_ms=9800)
    assert result is not None
    assert (result.last_match_pts, result.first_differing_pts) == (9500, 10000)
    assert result.conflicting_pts == (9750,)
    assert result.review_required is True
    assert result.to_dict()["review_required"] is True

    # A boundary pair can span the conflicting timestamp and is flagged.
    spanning_conflict = [
        _obs(9000, probability=0.95),
        _obs(9500, probability=0.96),
        _obs(9500, probability=0.04),
        _obs(10000, probability=0.03),
    ]
    spanning = find_uncertainty_interval(spanning_conflict, question_id="error", anchor_ms=9600)
    assert spanning is not None
    assert (spanning.last_match_pts, spanning.first_differing_pts) == (9000, 10000)
    assert spanning.conflicting_pts == (9500,)
    assert spanning.review_required is True

    # A conflict with no matching->differing pair leaves no interval.
    only_conflict = [
        _obs(9000, probability=0.95),
        _obs(9500, probability=0.96),
        _obs(9500, probability=0.04),
    ]
    assert find_uncertainty_interval(only_conflict, question_id="error", anchor_ms=9600) is None


def test_uncertainty_interval_validation_and_empty():
    assert find_uncertainty_interval([], question_id="error") is None
    assert find_uncertainty_interval([_obs(1000, probability=0.9)], question_id="error") is None
    with pytest.raises(ValueError):
        find_uncertainty_interval([], question_id="error", yes_threshold=0.5, no_threshold=0.5)
    with pytest.raises(ValueError):
        find_uncertainty_interval([], question_id="error", yes_threshold=0.5, no_threshold=0.8)
    with pytest.raises(ValueError):
        find_uncertainty_interval([], question_id="error", direction="sideways")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        find_uncertainty_interval([], question_id="error", anchor_ms=-1)
