"""Budget-aware refinement planning and observation merge helpers.

Around a likely outcome or action time, refinement samples neighboring
decoded frames at 4 Hz over ±1 s (PRD §4.2).  This module turns candidate
timestamps into deterministic ``PlannedWindow`` objects that can be passed
directly to ``takefork.providers.pipeline.score_windows`` with a shared
``Budget`` in ``phase="refinement"``, merges new observations without mixing
origins, and locates the uncertainty interval between the last matching and
first differing observation (or the reverse direction).

Public API
----------
``REFINEMENT_RADIUS_MS`` (1000), ``REFINEMENT_INTERVAL_MS`` (250)
``generate_refinement_pts(candidate_times_ms, *, radius_ms=1000,
interval_ms=250, included_spans=None, existing_pts_ms=()) -> list[int]``
``plan_refinement_requests(candidate_times_ms, *, reserve_requests=None,
max_requests=None, included_spans=None, existing_pts_ms=(),
radius_ms=1000, interval_ms=250, max_frames_per_window=6,
window_max_ms=6000, start_index=0) -> RefinementPlan``
``merge_refinement_observations(existing, refined, *, prefer_new=True)
    -> list[Observation]``
``find_uncertainty_interval(observations, *, question_id, expected_yes=True,
anchor_ms=None, yes_threshold=0.8, no_threshold=0.2,
direction="match_to_diff") -> UncertaintyInterval | None``

``RefinementPlan`` exposes ``windows``, ``pts_ms``, ``dropped_pts_ms``,
``requests``, ``reserve_requests`` and ``truncated``.

Uncertainty interval semantics
------------------------------
Observations for one question are classified as yes (``p >= yes_threshold``),
no (``p <= no_threshold``), or uncertain (ignored for boundaries).  The
default ``direction="match_to_diff"`` retains a consecutive pair where the
earlier observation matches ``expected_yes`` and the later one differs; the
returned interval spans those two timestamps.  ``direction="diff_to_match"``
finds onset boundaries (differing then matching).  When ``anchor_ms`` is
given the pair nearest the anchor (containing it if possible) is selected.
Conflicting strong states at one timestamp are reported in
``conflicting_pts`` for review.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from takefork.core.models import (
    FrameCandidate,
    Observation,
    Origin,
    PlannedWindow,
    TimeRange,
)

REFINEMENT_RADIUS_MS = 1000
REFINEMENT_INTERVAL_MS = 250
DEFAULT_FRAMES_PER_WINDOW = 6
DEFAULT_WINDOW_MAX_MS = 6000
DEFAULT_YES_THRESHOLD = 0.8
DEFAULT_NO_THRESHOLD = 0.2


@dataclass(frozen=True)
class RefinementPlan:
    windows: list[PlannedWindow]
    pts_ms: list[int]
    dropped_pts_ms: list[int]
    requests: int
    reserve_requests: int
    radius_ms: int
    interval_ms: int
    truncated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "windows": [window.model_dump(mode="json") for window in self.windows],
            "pts_ms": list(self.pts_ms),
            "dropped_pts_ms": list(self.dropped_pts_ms),
            "requests": self.requests,
            "reserve_requests": self.reserve_requests,
            "radius_ms": self.radius_ms,
            "interval_ms": self.interval_ms,
            "truncated": self.truncated,
        }


def _span_bounds(spans: Sequence[Any]) -> list[tuple[int, int]]:
    bounds: list[tuple[int, int]] = []
    for span in spans:
        if isinstance(span, TimeRange):
            bounds.append((span.start_ms, span.end_ms))
        elif isinstance(span, Mapping):
            start, end = span.get("start_ms"), span.get("end_ms")
            if isinstance(start, int) and isinstance(end, int) and end > start >= 0:
                bounds.append((start, end))
            else:
                raise ValueError("included span mapping needs integer start_ms < end_ms")
        elif isinstance(span, (tuple, list)) and len(span) == 2:
            start, end = span
            if isinstance(start, int) and isinstance(end, int) and end > start >= 0:
                bounds.append((start, end))
            else:
                raise ValueError("included span tuple needs integer start_ms < end_ms")
        else:
            raise ValueError("included_spans entries must be TimeRange, mapping or (start, end)")
    return bounds


def _validate_positive_int(name: str, value: Any, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def generate_refinement_pts(
    candidate_times_ms: Sequence[int],
    *,
    radius_ms: int = REFINEMENT_RADIUS_MS,
    interval_ms: int = REFINEMENT_INTERVAL_MS,
    included_spans: Sequence[Any] | None = None,
    existing_pts_ms: Sequence[int] = (),
) -> list[int]:
    """Generate deduplicated, ordered 4 Hz samples within ±radius of candidates."""
    _validate_positive_int("radius_ms", radius_ms, minimum=0)
    _validate_positive_int("interval_ms", interval_ms, minimum=1)
    span_bounds = _span_bounds(included_spans) if included_spans is not None else None
    existing: set[int] = set()
    for pts in existing_pts_ms:
        if isinstance(pts, bool) or not isinstance(pts, int):
            raise ValueError("existing_pts_ms must contain integers")
        existing.add(pts)

    offsets_set: set[int] = {0}
    step = interval_ms
    while step <= radius_ms:
        offsets_set.add(step)
        offsets_set.add(-step)
        step += interval_ms
    if radius_ms > 0 and radius_ms % interval_ms != 0:
        offsets_set.add(radius_ms)
        offsets_set.add(-radius_ms)
    offsets = sorted(offsets_set)
    generated: set[int] = set()
    for candidate in candidate_times_ms:
        if isinstance(candidate, bool) or not isinstance(candidate, int) or candidate < 0:
            raise ValueError("candidate_times_ms must contain non-negative integers")
        for offset in offsets:
            pts = candidate + offset
            if pts < 0:
                continue
            if span_bounds is not None and not any(
                start <= pts < end for start, end in span_bounds
            ):
                continue
            if pts in existing:
                continue
            generated.add(pts)
    return sorted(generated)


def _pack_windows(
    pts: Sequence[int],
    *,
    start_index: int,
    interval_ms: int,
    max_frames_per_window: int,
    window_max_ms: int,
) -> list[PlannedWindow]:
    windows: list[PlannedWindow] = []
    current: list[int] = []
    for pts_ms in pts:
        if current and (
            len(current) >= max_frames_per_window or pts_ms - current[0] > window_max_ms
        ):
            windows.append(
                _make_window(current, start_index + len(windows), interval_ms, window_max_ms)
            )
            current = []
        current.append(pts_ms)
    if current:
        windows.append(
            _make_window(current, start_index + len(windows), interval_ms, window_max_ms)
        )
    return windows


def _make_window(
    pts: Sequence[int],
    index: int,
    interval_ms: int,
    window_max_ms: int,
) -> PlannedWindow:
    start_ms = pts[0]
    end_ms = min(start_ms + window_max_ms, max(start_ms + 1, pts[-1] + interval_ms))
    if end_ms <= start_ms:
        end_ms = start_ms + 1
    return PlannedWindow(
        index=index,
        start_ms=start_ms,
        end_ms=end_ms,
        frames=[FrameCandidate(pts_ms=pts_ms, retained_reason="refinement") for pts_ms in pts],
    )


def plan_refinement_requests(
    candidate_times_ms: Sequence[int],
    *,
    reserve_requests: int | None = None,
    max_requests: int | None = None,
    included_spans: Sequence[Any] | None = None,
    existing_pts_ms: Sequence[int] = (),
    radius_ms: int = REFINEMENT_RADIUS_MS,
    interval_ms: int = REFINEMENT_INTERVAL_MS,
    max_frames_per_window: int = DEFAULT_FRAMES_PER_WINDOW,
    window_max_ms: int = DEFAULT_WINDOW_MAX_MS,
    start_index: int = 0,
) -> RefinementPlan:
    """Plan refinement windows within the reserved request count.

    Provide ``reserve_requests`` (preferred) or its alias ``max_requests``.
    If both are supplied the smaller valid cap is used.  Points are packed
    into windows of at most ``max_frames_per_window`` (<= 6) frames and at
    most ``window_max_ms`` span; windows beyond the cap are dropped and
    reported in ``dropped_pts_ms`` with ``truncated=True``.
    """
    caps: list[int] = []
    if reserve_requests is not None:
        caps.append(_validate_positive_int("reserve_requests", reserve_requests, minimum=0))
    if max_requests is not None:
        caps.append(_validate_positive_int("max_requests", max_requests, minimum=0))
    if not caps:
        raise ValueError("reserve_requests (or max_requests) is required")
    allowed = min(caps)
    _validate_positive_int("radius_ms", radius_ms, minimum=0)
    _validate_positive_int("interval_ms", interval_ms, minimum=1)
    _validate_positive_int("max_frames_per_window", max_frames_per_window, minimum=1)
    if max_frames_per_window > 6:
        raise ValueError("max_frames_per_window must be <= 6")
    _validate_positive_int("window_max_ms", window_max_ms, minimum=1)
    _validate_positive_int("start_index", start_index, minimum=0)

    all_pts = generate_refinement_pts(
        candidate_times_ms,
        radius_ms=radius_ms,
        interval_ms=interval_ms,
        included_spans=included_spans,
        existing_pts_ms=existing_pts_ms,
    )
    all_windows = _pack_windows(
        all_pts,
        start_index=start_index,
        interval_ms=interval_ms,
        max_frames_per_window=max_frames_per_window,
        window_max_ms=window_max_ms,
    )
    if allowed == 0:
        return RefinementPlan(
            windows=[],
            pts_ms=[],
            dropped_pts_ms=list(all_pts),
            requests=0,
            reserve_requests=0,
            radius_ms=radius_ms,
            interval_ms=interval_ms,
            truncated=bool(all_pts),
        )
    kept_windows = all_windows[:allowed]
    kept_pts = [frame.pts_ms for window in kept_windows for frame in window.frames]
    kept_set = set(kept_pts)
    dropped_pts = [pts for pts in all_pts if pts not in kept_set]
    return RefinementPlan(
        windows=kept_windows,
        pts_ms=kept_pts,
        dropped_pts_ms=dropped_pts,
        requests=len(kept_windows),
        reserve_requests=allowed,
        radius_ms=radius_ms,
        interval_ms=interval_ms,
        truncated=bool(dropped_pts) or len(kept_windows) < len(all_windows),
    )


def merge_refinement_observations(
    existing: Sequence[Observation],
    refined: Sequence[Observation],
    *,
    prefer_new: bool = True,
) -> list[Observation]:
    """Merge observations by ``(pts_ms, question_id)``, never mixing origins."""
    origins: set[str] = set()
    for obs in list(existing) + list(refined):
        origins.add(obs.origin.value if isinstance(obs.origin, Origin) else str(obs.origin))
    if len(origins) > 1:
        raise ValueError(
            "refusing to merge observations with different origins: " + ", ".join(sorted(origins))
        )
    merged: dict[tuple[int, str], Observation] = {}
    for obs in existing:
        merged[(obs.pts_ms, obs.question_id)] = obs
    for obs in refined:
        key = (obs.pts_ms, obs.question_id)
        if (
            prefer_new
            or key not in merged
            or merged[key].probability is None
            and obs.probability is not None
        ):
            merged[key] = obs
    return sorted(merged.values(), key=lambda obs: (obs.pts_ms, obs.question_id))


@dataclass(frozen=True)
class UncertaintyInterval:
    question_id: str
    direction: Literal["match_to_diff", "diff_to_match"]
    last_match: Observation
    first_differing: Observation
    start_ms: int
    end_ms: int
    conflicting_pts: tuple[int, ...] = ()

    @property
    def last_match_pts(self) -> int:
        return self.last_match.pts_ms

    @property
    def first_differing_pts(self) -> int:
        return self.first_differing.pts_ms

    @property
    def width_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def review_required(self) -> bool:
        return bool(self.conflicting_pts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "direction": self.direction,
            "last_match_pts": self.last_match_pts,
            "first_differing_pts": self.first_differing_pts,
            "last_match_probability": self.last_match.probability,
            "first_differing_probability": self.first_differing.probability,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "width_ms": self.width_ms,
            "conflicting_pts": list(self.conflicting_pts),
            "review_required": self.review_required,
        }


def _state_for(probability: float | None, yes_threshold: float, no_threshold: float) -> str:
    if probability is None or not math.isfinite(probability):
        return "unknown"
    if probability >= yes_threshold:
        return "yes"
    if probability <= no_threshold:
        return "no"
    return "uncertain"


def find_uncertainty_interval(
    observations: Sequence[Observation],
    *,
    question_id: str,
    expected_yes: bool = True,
    anchor_ms: int | None = None,
    yes_threshold: float = DEFAULT_YES_THRESHOLD,
    no_threshold: float = DEFAULT_NO_THRESHOLD,
    direction: Literal["match_to_diff", "diff_to_match"] = "match_to_diff",
) -> UncertaintyInterval | None:
    """Return the boundary pair between matching and differing observations.

    See module docstring for semantics.  Observations with missing/invalid
    probabilities and values between ``no_threshold`` and ``yes_threshold``
    are ignored for boundary selection.  Returns ``None`` when no matching
    pair exists.
    """
    if direction not in ("match_to_diff", "diff_to_match"):
        raise ValueError("direction must be 'match_to_diff' or 'diff_to_match'")
    if (
        not isinstance(yes_threshold, (int, float))
        or isinstance(yes_threshold, bool)
        or not math.isfinite(yes_threshold)
        or not isinstance(no_threshold, (int, float))
        or isinstance(no_threshold, bool)
        or not math.isfinite(no_threshold)
        or not (0.0 <= no_threshold < yes_threshold <= 1.0)
    ):
        raise ValueError("thresholds must satisfy 0 <= no_threshold < yes_threshold <= 1")
    if anchor_ms is not None and (
        isinstance(anchor_ms, bool) or not isinstance(anchor_ms, int) or anchor_ms < 0
    ):
        raise ValueError("anchor_ms must be a non-negative integer or None")

    match_state = "yes" if expected_yes else "no"
    differ_state = "no" if expected_yes else "yes"

    by_pts: dict[int, list[Observation]] = {}
    for obs in observations:
        if obs.question_id != question_id:
            continue
        by_pts.setdefault(obs.pts_ms, []).append(obs)

    reliable: list[tuple[int, str, Observation]] = []
    conflicting_pts: list[int] = []
    for pts in sorted(by_pts):
        entries = by_pts[pts]
        strong: list[tuple[str, Observation]] = []
        for obs in entries:
            state = _state_for(obs.probability, yes_threshold, no_threshold)
            if state in ("yes", "no"):
                strong.append((state, obs))
        states = {state for state, _ in strong}
        if len(states) > 1:
            conflicting_pts.append(pts)
            continue
        if not strong:
            continue
        # Deterministic choice if several observations agree at the same PTS:
        # prefer the strongest support for the shared state (highest yes,
        # lowest no).
        chosen_state, chosen = strong[0]
        for state, obs in strong[1:]:
            if obs.probability is None:
                continue
            stronger = chosen.probability is None or (
                (chosen_state == "yes" and obs.probability > chosen.probability)
                or (chosen_state == "no" and obs.probability < chosen.probability)
            )
            if stronger:
                chosen = obs
                chosen_state = state
        reliable.append((pts, chosen_state, chosen))

    candidates: list[tuple[int, int, Observation, Observation]] = []
    for previous, current in zip(reliable, reliable[1:], strict=False):
        prev_pts, prev_state, prev_obs = previous
        curr_pts, curr_state, curr_obs = current
        if prev_pts == curr_pts:
            continue
        if direction == "match_to_diff":
            if prev_state == match_state and curr_state == differ_state:
                candidates.append((prev_pts, curr_pts, prev_obs, curr_obs))
        else:
            if prev_state == differ_state and curr_state == match_state:
                candidates.append((prev_pts, curr_pts, prev_obs, curr_obs))
    if not candidates:
        return None

    def distance(item: tuple[int, int, Observation, Observation]) -> tuple[int, int, int]:
        start, end = item[0], item[1]
        if anchor_ms is None:
            return (0, end - start, start)
        if start <= anchor_ms <= end:
            return (0, 0, start)
        return (min(abs(start - anchor_ms), abs(end - anchor_ms)), end - start, start)

    start_pts, end_pts, first_obs, second_obs = min(candidates, key=distance)
    # For match_to_diff the earlier observation is the last match and the later
    # one is the first differing observation.  For diff_to_match the roles are
    # reversed chronologically but retain the same semantic fields.
    if direction == "match_to_diff":
        last_match_obs, first_differing_obs = first_obs, second_obs
    else:
        last_match_obs, first_differing_obs = second_obs, first_obs
    conflicts_in_interval = tuple(
        pts for pts in conflicting_pts if min(start_pts, end_pts) <= pts <= max(start_pts, end_pts)
    )
    return UncertaintyInterval(
        question_id=question_id,
        direction=direction,
        last_match=last_match_obs,
        first_differing=first_differing_obs,
        start_ms=min(start_pts, end_pts),
        end_ms=max(start_pts, end_pts),
        conflicting_pts=conflicts_in_interval,
    )


__all__ = [
    "DEFAULT_FRAMES_PER_WINDOW",
    "DEFAULT_NO_THRESHOLD",
    "DEFAULT_YES_THRESHOLD",
    "REFINEMENT_INTERVAL_MS",
    "REFINEMENT_RADIUS_MS",
    "RefinementPlan",
    "UncertaintyInterval",
    "find_uncertainty_interval",
    "generate_refinement_pts",
    "merge_refinement_observations",
    "plan_refinement_requests",
]
