"""Rank complete, unambiguous successful attempts (PRD §4.4).

Only attempts that are confirmed ``success`` with a reliable action anchor,
a confirmed outcome time and ``review_status == ok`` are eligible. The score is

    rank_score = 0.55 * success_mean
               + 0.30 * clear_mean
               + 0.15 * (1 - idle_fraction)

where

* ``success_mean`` is the mean probability of the observations that confirmed
  the success (same-PTS duplicates collapsed to their mean, distinct PTS only).
* ``clear_mean`` is the mean observed clarity over the attempt's readable
  success hold ``[outcome_ms, end_ms]``; if the ``clear`` detector has no
  observations in the hold, observations elsewhere inside the attempt are
  used. No observations at all is a missing input.
* ``idle_fraction`` is the fraction of the attempt interval not covered by
  meaningful activity plus the required outcome hold. Meaningful activity is
  either caller-supplied ``activity`` spans or, deterministically, the union
  of local windows around stored observations with probability >= 0.50
  (window half-width ``idle_activity_window_ms / 2``, i.e. ±250 ms in v1).
  The required outcome hold is ``[outcome_ms, min(end, outcome_ms + 4s)]``.
  With no numeric observations and no activity input, idle is missing.

Missing required inputs force the attempt to ``needs_review``; it is not
ranked. Hand-labeled sample attempts (origin ``sample_hand_labeled``) with no
observations at all are still ordered/recommended by explicit label, but no
numeric score is fabricated (``rank_score`` stays ``None``).

Ties are broken by earlier source ``start_ms`` (then id). Rank 1 is the
recommended take when it is a complete unambiguous success. Scores rank
candidates only; they never certify correctness.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from takefork.core.attempts import Sample, collapse_samples, confirm_events
from takefork.core.models import Attempt, Observation, Origin, Outcome, ReviewStatus, TimeRange
from takefork.core.policy import DEFAULT_POLICY, OutcomePolicy


@dataclass(frozen=True)
class ScoreBreakdown:
    """The inputs and resulting score for one attempt."""

    eligible: bool
    success_mean: float | None = None
    clear_mean: float | None = None
    idle_fraction: float | None = None
    rank_score: float | None = None
    missing_inputs: tuple[str, ...] = ()
    success_sample_count: int = 0
    clear_sample_count: int = 0
    activity_source: str = "none"
    hand_labeled_fallback: bool = False


@dataclass
class RankingResult:
    """Attempts with rank fields applied plus warnings for the review model."""

    attempts: list[Attempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    breakdowns: dict[str, ScoreBreakdown] = field(default_factory=dict)
    recommended_id: str | None = None


# ---------------------------------------------------------------------------
# Interval helpers
# ---------------------------------------------------------------------------


def _merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    ordered = sorted((start, end) for start, end in intervals if end > start)
    if not ordered:
        return []
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def _intersect_intervals(
    intervals: Sequence[tuple[int, int]], start_ms: int, end_ms: int
) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    for start, end in intervals:
        left = max(start, start_ms)
        right = min(end, end_ms)
        if right > left:
            result.append((left, right))
    return result


def _covered_duration(intervals: Sequence[tuple[int, int]]) -> int:
    return sum(end - start for start, end in _merge_intervals(intervals))


def _in_attempt(pts_ms: int, attempt: Attempt, *, inclusive_end: bool = False) -> bool:
    if inclusive_end:
        return attempt.start_ms <= pts_ms <= attempt.end_ms
    return attempt.start_ms <= pts_ms < attempt.end_ms


# ---------------------------------------------------------------------------
# Component computation
# ---------------------------------------------------------------------------


def confirmed_success_probabilities(
    observations: Sequence[Observation],
    attempt: Attempt,
    *,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> list[float]:
    """Mean-collapsed probabilities of observations that confirmed success."""
    if attempt.outcome is not Outcome.SUCCESS:
        return []
    all_samples = collapse_samples(observations, "success", spans=None)
    # Only samples inside this attempt (inclusive boundary for outcome at end).
    samples = [s for s in all_samples if _in_attempt(s.pts_ms, attempt, inclusive_end=True)]
    events = confirm_events(samples, policy, detector="success")
    if not events:
        return []
    if attempt.outcome_ms is not None:
        matching = [
            ev
            for ev in events
            if ev.onset_ms == attempt.outcome_ms
            or (ev.onset_ms <= attempt.outcome_ms <= ev.last_ms)
        ]
        # Choose the matching event(s), or the closest confirmed event.
        events = matching or [min(events, key=lambda ev: abs(ev.onset_ms - attempt.outcome_ms))]
    elif len(events) > 1:
        events = [events[0]]
    probabilities: list[float] = []
    for event in events:
        probabilities.extend(event.probabilities)
    return probabilities


def clarity_samples(observations: Sequence[Observation], attempt: Attempt) -> list[Sample]:
    """Mean-collapsed clarity samples used for scoring this attempt.

    Prefers observations inside the readable success hold; falls back to the
    whole attempt interval when the hold has none.
    """
    samples = [
        s
        for s in collapse_samples(observations, "clear", spans=None)
        if s.probability is not None and _in_attempt(s.pts_ms, attempt, inclusive_end=False)
    ]
    if attempt.outcome_ms is not None:
        hold = [s for s in samples if attempt.outcome_ms <= s.pts_ms <= attempt.end_ms]
        if hold:
            return hold
    return samples


def required_outcome_hold(
    attempt: Attempt, policy: OutcomePolicy = DEFAULT_POLICY
) -> list[tuple[int, int]]:
    """Interval that is never counted as idle for a successful attempt."""
    if attempt.outcome_ms is None:
        return []
    hold_end = min(attempt.end_ms, attempt.outcome_ms + policy.success_hold_target_ms)
    if hold_end > attempt.outcome_ms:
        return [(attempt.outcome_ms, hold_end)]
    return []


def derive_idle_fraction(
    attempt: Attempt,
    observations: Sequence[Observation],
    *,
    activity: Sequence[TimeRange] | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> tuple[float | None, str]:
    """Deterministic idle fraction in ``[0, 1]`` plus the source used.

    Returns ``(None, "missing")`` when neither explicit activity nor numeric
    observations are available. See the module docstring for the definition.
    """
    duration = attempt.end_ms - attempt.start_ms
    if duration <= 0:
        return None, "missing"
    hold = required_outcome_hold(attempt, policy)
    if activity is not None:
        active = [(span.start_ms, span.end_ms) for span in activity]
        source = "activity"
    else:
        half = policy.idle_activity_window_ms // 2
        active = []
        for obs in observations:
            if obs.probability is None:
                continue
            if not _in_attempt(obs.pts_ms, attempt, inclusive_end=True):
                continue
            if obs.probability < policy.idle_activity_threshold:
                continue
            active.append((obs.pts_ms - half, obs.pts_ms + half))
        source = "observations"
        if not active and not any(
            obs.probability is not None and _in_attempt(obs.pts_ms, attempt, inclusive_end=True)
            for obs in observations
        ):
            return None, "missing"
    combined = _merge_intervals(list(active) + list(hold))
    clipped = _intersect_intervals(combined, attempt.start_ms, attempt.end_ms)
    active_ms = _covered_duration(clipped)
    idle = max(0.0, min(1.0, (duration - active_ms) / duration))
    return idle, source


def compute_breakdown(
    attempt: Attempt,
    observations: Sequence[Observation],
    *,
    activity: Sequence[TimeRange] | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> ScoreBreakdown:
    """Compute ranking inputs for one attempt without mutating it."""
    if attempt.outcome is not Outcome.SUCCESS:
        return ScoreBreakdown(eligible=False, missing_inputs=("outcome_not_success",))
    if attempt.review_status is not ReviewStatus.OK:
        return ScoreBreakdown(
            eligible=False, missing_inputs=(f"review_status_{attempt.review_status.value}",)
        )
    if attempt.anchor_ms is None:
        return ScoreBreakdown(eligible=False, missing_inputs=("action_anchor",))
    if attempt.outcome_ms is None:
        return ScoreBreakdown(eligible=False, missing_inputs=("outcome_time",))

    numeric_obs = [obs for obs in observations if obs.probability is not None]

    missing: list[str] = []
    success_probs = confirmed_success_probabilities(observations, attempt, policy=policy)
    success_mean: float | None = None
    if success_probs:
        success_mean = sum(success_probs) / len(success_probs)
    else:
        missing.append("confirmed_success_observations")

    clarity = clarity_samples(observations, attempt)
    clear_mean: float | None = None
    if clarity:
        clear_mean = sum(s.probability for s in clarity if s.probability is not None) / len(clarity)
    else:
        missing.append("clarity_observations")

    idle_fraction, activity_source = derive_idle_fraction(
        attempt, observations, activity=activity, policy=policy
    )
    if idle_fraction is None:
        missing.append("idle_activity")

    if not numeric_obs and not observations and attempt.origin is Origin.SAMPLE_HAND_LABELED:
        # Explicit hand label with no observations at all: order/recommend it
        # without fabricating a numeric score or fake model inputs.
        return ScoreBreakdown(
            eligible=True,
            hand_labeled_fallback=True,
            missing_inputs=(),
            activity_source="hand_labeled",
        )

    if missing:
        return ScoreBreakdown(
            eligible=False,
            success_mean=success_mean,
            clear_mean=clear_mean,
            idle_fraction=idle_fraction,
            missing_inputs=tuple(missing),
            success_sample_count=len(success_probs),
            clear_sample_count=len(clarity),
            activity_source=activity_source,
        )

    assert success_mean is not None and clear_mean is not None and idle_fraction is not None
    raw_score = (
        policy.weight_success * success_mean
        + policy.weight_clear * clear_mean
        + policy.weight_active * (1.0 - idle_fraction)
    )
    score = round(max(0.0, min(1.0, raw_score)), 6)
    return ScoreBreakdown(
        eligible=True,
        success_mean=round(success_mean, 6),
        clear_mean=round(clear_mean, 6),
        idle_fraction=round(idle_fraction, 6),
        rank_score=score,
        missing_inputs=(),
        success_sample_count=len(success_probs),
        clear_sample_count=len(clarity),
        activity_source=activity_source,
    )


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def _lookup_activity(
    activity: Sequence[TimeRange] | Mapping[str, Sequence[TimeRange]] | None,
    attempt_id: str,
) -> Sequence[TimeRange] | None:
    if activity is None:
        return None
    if isinstance(activity, Mapping):
        value = activity.get(attempt_id)
        return value
    return activity


def _format_score_explanation(
    attempt: Attempt,
    breakdown: ScoreBreakdown,
    *,
    rank: int,
    policy: OutcomePolicy,
) -> str:
    assert breakdown.success_mean is not None
    assert breakdown.clear_mean is not None
    assert breakdown.idle_fraction is not None
    assert breakdown.rank_score is not None
    active = 1.0 - breakdown.idle_fraction
    parts = [
        f"Rank {rank} (score {breakdown.rank_score:.3f}): "
        f"success {breakdown.success_mean:.2f}×{policy.weight_success:.2f} + "
        f"clarity {breakdown.clear_mean:.2f}×{policy.weight_clear:.2f} + "
        f"active {active:.2f}×{policy.weight_active:.2f}.",
        f"Success confirmed at {attempt.outcome_ms} ms by {breakdown.success_sample_count} "
        f"agreeing observation(s).",
        f"Clarity averaged over {breakdown.clear_sample_count} sample(s); "
        f"idle fraction {breakdown.idle_fraction:.2f} from {breakdown.activity_source}.",
        f"Action anchor at {attempt.anchor_ms} ms; range {attempt.start_ms}-{attempt.end_ms} ms.",
    ]
    return " ".join(parts)


def _format_score_uncertainty(attempt: Attempt, breakdown: ScoreBreakdown) -> str:
    base = (
        "Scores rank candidates only and do not certify correctness; onset and idle "
        "estimates depend on sampling density."
    )
    if breakdown.success_sample_count <= 2:
        base += " Success was confirmed by the minimum number of agreeing observations."
    if attempt.uncertainty and attempt.uncertainty not in base:
        # Keep attempt-level caveats such as a short readable hold.
        for sentence in attempt.uncertainty.split(". "):
            if sentence and sentence not in base and "Onset observed" not in sentence:
                base = f"{base} {sentence.rstrip('.')}."
                break
    return base


def rank_attempts(
    attempts: Sequence[Attempt],
    observations: Sequence[Observation] = (),
    *,
    policy: OutcomePolicy = DEFAULT_POLICY,
    activity: Sequence[TimeRange] | Mapping[str, Sequence[TimeRange]] | None = None,
) -> RankingResult:
    """Rank complete unambiguous successes and mark unrankable inputs for review.

    Returns new ``Attempt`` objects; the input list is not mutated. Error and
    unknown attempts keep their existing review state. Success attempts with
    missing scoring inputs become ``needs_review`` (unless hand-labeled with no
    observations at all, in which case they are ordered without a numeric
    score).
    """
    policy.validate()
    observations = list(observations)
    updated: dict[str, Attempt] = {}
    warnings: list[str] = []
    breakdowns: dict[str, ScoreBreakdown] = {}

    for attempt in attempts:
        if attempt.outcome is not Outcome.SUCCESS:
            updated[attempt.id] = _clear_rank(attempt)
            continue
        if attempt.review_status is ReviewStatus.IGNORED:
            updated[attempt.id] = _clear_rank(attempt)
            continue
        if attempt.review_status is ReviewStatus.NEEDS_REVIEW:
            # Already flagged by segmentation; never ranked or recommended.
            updated[attempt.id] = _clear_rank(attempt)
            continue
        breakdown = compute_breakdown(
            attempt,
            observations,
            activity=_lookup_activity(activity, attempt.id),
            policy=policy,
        )
        breakdowns[attempt.id] = breakdown
        if breakdown.eligible:
            updated[attempt.id] = attempt
            continue
        if breakdown.hand_labeled_fallback:  # pragma: no cover - handled below
            updated[attempt.id] = attempt
            continue
        missing = ", ".join(breakdown.missing_inputs) or "required inputs"
        reason = f"Insufficient inputs for ranking: missing {missing}"
        existing_reason = attempt.review_reason or ""
        combined_reason = (
            f"{existing_reason}; {reason}"
            if existing_reason and reason not in existing_reason
            else reason
        )
        warnings.append(f"attempt {attempt.id}: {reason}")
        updated[attempt.id] = attempt.model_copy(
            update={
                "review_status": ReviewStatus.NEEDS_REVIEW,
                "review_reason": combined_reason,
                "rank": None,
                "rank_score": None,
                "recommended": False,
                "explanation": (
                    f"Cannot rank: missing {missing}. " + (attempt.explanation or "")
                ).strip(),
                "uncertainty": (
                    f"{attempt.uncertainty or ''} Missing scoring inputs: {missing}."
                ).strip(),
            }
        )

    # Eligible attempts: scored and hand-labeled fallback.
    scored: list[tuple[Attempt, ScoreBreakdown]] = []
    for attempt in attempts:
        candidate = updated[attempt.id]
        if candidate.outcome is not Outcome.SUCCESS:
            continue
        if candidate.review_status is not ReviewStatus.OK:
            continue
        breakdown = breakdowns.get(attempt.id)
        if breakdown is None:
            breakdown = compute_breakdown(
                candidate,
                observations,
                activity=_lookup_activity(activity, candidate.id),
                policy=policy,
            )
            breakdowns[candidate.id] = breakdown
        if breakdown.eligible and (
            breakdown.rank_score is not None or breakdown.hand_labeled_fallback
        ):
            scored.append((candidate, breakdown))

    def sort_key(item: tuple[Attempt, ScoreBreakdown]) -> tuple:
        attempt, breakdown = item
        if breakdown.rank_score is not None:
            return (0, -breakdown.rank_score, attempt.start_ms, attempt.id)
        return (1, 0.0, attempt.start_ms, attempt.id)

    scored.sort(key=sort_key)
    recommended_id: str | None = None
    for index, (attempt, breakdown) in enumerate(scored, start=1):
        breakdowns[attempt.id] = breakdown
        if breakdown.rank_score is not None:
            explanation = _format_score_explanation(attempt, breakdown, rank=index, policy=policy)
            uncertainty = _format_score_uncertainty(attempt, breakdown)
            updated[attempt.id] = attempt.model_copy(
                update={
                    "rank": index,
                    "rank_score": breakdown.rank_score,
                    "recommended": index == 1,
                    "explanation": explanation,
                    "uncertainty": uncertainty,
                    "evidence_label": attempt.evidence_label
                    or f"Success confirmed at {attempt.outcome_ms} ms",
                }
            )
        else:
            # Hand-labeled fallback: no numeric score is fabricated.
            updated[attempt.id] = attempt.model_copy(
                update={
                    "rank": index,
                    "rank_score": None,
                    "recommended": index == 1,
                    "explanation": (
                        "Hand-labeled complete success; no observation scores were recorded for "
                        f"this attempt, so no numeric rank score is computed. Ranked by "
                        f"chronology at position {index}."
                    ),
                    "uncertainty": (
                        "Hand-labeled fixture: ranking is based on explicit labels, not model "
                        "scores."
                    ),
                    "evidence_label": attempt.evidence_label or "Hand-labeled success",
                }
            )
        if index == 1:
            recommended_id = attempt.id

    # Clear rank on all non-success / ineligible attempts already done.
    ordered = [updated[attempt.id] for attempt in attempts]
    return RankingResult(
        attempts=ordered,
        warnings=warnings,
        breakdowns=breakdowns,
        recommended_id=recommended_id,
    )


def _clear_rank(attempt: Attempt) -> Attempt:
    if attempt.rank is None and attempt.rank_score is None and not attempt.recommended:
        return attempt
    return attempt.model_copy(update={"rank": None, "rank_score": None, "recommended": False})


__all__ = [
    "RankingResult",
    "ScoreBreakdown",
    "clarity_samples",
    "compute_breakdown",
    "confirmed_success_probabilities",
    "derive_idle_fraction",
    "rank_attempts",
    "required_outcome_hold",
]
