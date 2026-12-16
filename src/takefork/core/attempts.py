"""Turn timestamped detector observations into attempt candidates.

The segmenter follows the PRD §4.4 sequence::

    start -> action -> pending (optional) -> outcome

Boundaries
----------
* A confirmed ``reset`` closes the current attempt at the reset onset.
* A new ``action`` after a terminal state closes the previous attempt and
  starts a new one (never joining two attempts into one success).
* A new ``task_start`` far enough after a terminal state starts a new attempt;
  lingering ``task_start`` observations during a pending wait are ignored so a
  slow spinner does not split an attempt.
* Excluded spans are authoritative: observations in excluded spans are
  ignored and attempts clamp to the included span containing the event.

Outcomes
--------
``error`` or ``success`` must be *confirmed* (see ``confirm_events``). An
outcome without a reliable confirmed ``action`` anchor produces an attempt
marked ``needs_review``. Conflicting confirmed success and error observations
near each other produce an unresolved attempt marked ``needs_review`` instead
of picking a winner. A wait/spinner without a terminal outcome is never
treated as a failure; it is marked ``needs_review``.

Evidence range
--------------
For confirmed failures with a reliable anchor::

    [max(start, anchor - 5s), min(end, outcome + 3s))

clamped to included spans and trimmed so it never includes another attempt.
Available pre/post context shorter than the target flags a warning and is
recorded in the attempt's uncertainty text.

Confirmation rules
------------------
Samples for one detector are first collapsed by PTS: duplicate numeric
observations at the same PTS contribute their mean once. A "yes" sample is a
probability ``>= 0.80``. Agreeing yes samples form a cluster when consecutive
samples are within ``persist_confirm_ms`` and there is no explicit ``no``
sample (``<= 0.20``) between them. A cluster is confirmed when it contains at
least two distinct PTS (two agreeing samples within ``confirm_window_ms`` at
distinct PTS, or a persistent outcome confirmed at a separate later PTS), or
when the user explicitly confirms it. A single strong (``>= 0.95``) sample is
still one PTS and therefore needs a distinct agreeing observation or the user.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from takefork.core.models import (
    Attempt,
    Observation,
    Origin,
    Outcome,
    ReviewStatus,
    TimeRange,
)
from takefork.core.policy import DEFAULT_POLICY, OutcomePolicy

BUILTIN_SEGMENT_DETECTORS = (
    "task_start",
    "action",
    "waiting",
    "error",
    "success",
    "reset",
    "clear",
)
TERMINAL_DETECTORS = ("error", "success")

# Event ordering when timestamps collide: reset last so a reset at the same
# PTS as a terminal outcome closes that attempt after the outcome is attached.
_EVENT_PRIORITY = {
    "reset": -1,
    "task_start": 0,
    "action": 1,
    "error": 2,
    "success": 2,
    "waiting": 4,
}


# ---------------------------------------------------------------------------
# Sample collapsing and confirmation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sample:
    """One detector score at one PTS, with same-PTS duplicates collapsed."""

    pts_ms: int
    probability: float | None
    observation_ids: tuple[str, ...] = ()
    confidence: float | None = None


@dataclass(frozen=True)
class ConfirmedEvent:
    """A confirmed positive onset for one detector."""

    detector: str
    onset_ms: int
    confirmed_ms: int
    probabilities: tuple[float, ...]
    observation_ids: tuple[str, ...]
    pts_list: tuple[int, ...]
    strong: bool
    user_confirmed: bool = False

    @property
    def last_ms(self) -> int:
        return self.pts_list[-1] if self.pts_list else self.onset_ms

    @property
    def mean_probability(self) -> float:
        if not self.probabilities:
            return 0.0
        return sum(self.probabilities) / len(self.probabilities)

    @property
    def confirmation_kind(self) -> str:
        if self.user_confirmed:
            return "user"
        if len(self.pts_list) >= 2:
            return "distinct_pts"
        return "unconfirmed"


def _in_spans(pts_ms: int, spans: Sequence[TimeRange] | None) -> bool:
    if spans is None:
        return True
    return any(span.start_ms <= pts_ms < span.end_ms for span in spans)


def collapse_samples(
    observations: Sequence[Observation],
    question_id: str,
    *,
    spans: Sequence[TimeRange] | None = None,
) -> list[Sample]:
    """Collapse one detector's observations to one sample per PTS.

    Duplicate numeric observations at the same PTS contribute their arithmetic
    mean once (so two copies never count twice for confirmation). A PTS whose
    observations are all ``None`` stays ``probability=None`` (unknown).
    """
    values: dict[int, list[float]] = {}
    confidences: dict[int, list[float]] = {}
    ids: dict[int, list[str]] = {}
    for obs in observations:
        if obs.question_id != question_id:
            continue
        if spans is not None and not _in_spans(obs.pts_ms, spans):
            continue
        values.setdefault(obs.pts_ms, [])
        confidences.setdefault(obs.pts_ms, [])
        ids.setdefault(obs.pts_ms, [])
        if obs.probability is not None:
            values[obs.pts_ms].append(float(obs.probability))
        if obs.confidence is not None:
            confidences[obs.pts_ms].append(float(obs.confidence))
        if obs.id:
            ids[obs.pts_ms].append(obs.id)
    samples: list[Sample] = []
    for pts_ms in sorted(values):
        nums = values[pts_ms]
        probability = sum(nums) / len(nums) if nums else None
        conf_list = confidences[pts_ms]
        confidence = sum(conf_list) / len(conf_list) if conf_list else None
        samples.append(
            Sample(
                pts_ms=pts_ms,
                probability=probability,
                observation_ids=tuple(ids[pts_ms]),
                confidence=confidence,
            )
        )
    return samples


def confirm_events(
    samples: Sequence[Sample],
    policy: OutcomePolicy = DEFAULT_POLICY,
    *,
    detector: str = "outcome",
    user_confirmed: bool | Iterable[int] = False,
    accept_strong_single: bool = False,
) -> list[ConfirmedEvent]:
    """Return confirmed positive onset events for a detector's samples.

    ``samples`` must already be collapsed to distinct PTS (use
    :func:`collapse_samples`). Only "yes" samples (``>= yes_threshold``)
    participate. Agreeing samples are grouped across gaps up to
    ``persist_confirm_ms`` when no explicit "no" sample lies between them.
    A group confirms with at least ``min_agreeing_samples`` distinct PTS or
    when the user confirms it. A lone strong sample does not confirm by itself
    unless ``accept_strong_single=True`` (used for transition markers such as
    ``action``, where a single transition frame can be the only strong sample).

    ``user_confirmed`` may be ``True`` (confirm every yes group), ``False``, or
    an iterable of PTS values whose containing group is user-confirmed.
    """
    if isinstance(user_confirmed, bool):
        confirmed_pts: set[int] | None = set() if user_confirmed else None
    else:
        confirmed_pts = set(int(pts) for pts in user_confirmed)

    yes = [s for s in samples if s.probability is not None and policy.is_yes(s.probability)]
    if not yes:
        return []
    no_pts = [
        s.pts_ms for s in samples if s.probability is not None and policy.is_no(s.probability)
    ]

    groups: list[list[Sample]] = []
    for sample in yes:
        if not groups:
            groups.append([sample])
            continue
        previous = groups[-1][-1]
        gap = sample.pts_ms - previous.pts_ms
        has_no_between = any(previous.pts_ms < np < sample.pts_ms for np in no_pts)
        if gap <= policy.persist_confirm_ms and (
            gap <= policy.confirm_window_ms or not has_no_between
        ):
            groups[-1].append(sample)
        else:
            groups.append([sample])

    events: list[ConfirmedEvent] = []
    for group in groups:
        is_user = confirmed_pts is not None and (
            isinstance(user_confirmed, bool)
            and user_confirmed
            or any(s.pts_ms in confirmed_pts for s in group)
        )
        strong_single = (
            accept_strong_single
            and len(group) == 1
            and group[0].probability is not None
            and policy.is_strong(group[0].probability)
        )
        confirmed = len(group) >= policy.min_agreeing_samples or is_user or strong_single
        if not confirmed:
            continue
        if is_user and len(group) == 1:
            confirmed_ms = group[0].pts_ms
        else:
            # Confirmation happens at the first PTS where a distinct agreeing
            # sample has been seen (or the first PTS for a user confirmation).
            confirmed_ms = group[1].pts_ms if len(group) >= 2 else group[0].pts_ms
        ids: list[str] = []
        for sample in group:
            for obs_id in sample.observation_ids:
                if obs_id not in ids:
                    ids.append(obs_id)
        events.append(
            ConfirmedEvent(
                detector=detector,
                onset_ms=group[0].pts_ms,
                confirmed_ms=confirmed_ms,
                probabilities=tuple(
                    float(s.probability) for s in group if s.probability is not None
                ),
                observation_ids=tuple(ids),
                pts_list=tuple(s.pts_ms for s in group),
                strong=any(policy.is_strong(s.probability) for s in group),
                user_confirmed=bool(is_user),
            )
        )
    return events


# ---------------------------------------------------------------------------
# Evidence ranges
# ---------------------------------------------------------------------------


def included_span_containing(pts_ms: int, spans: Sequence[TimeRange] | None) -> TimeRange | None:
    """Return the included span containing ``pts_ms`` (inclusive at end for anchors)."""
    if spans is None:
        return None
    for span in spans:
        if span.start_ms <= pts_ms < span.end_ms:
            return span
    # Anchors/outcomes may legally sit exactly at a span end boundary.
    for span in spans:
        if pts_ms == span.end_ms:
            return span
    return None


def _clamp_single_piece(
    start_ms: int,
    end_ms: int,
    spans: Sequence[TimeRange] | None,
    anchor_ms: int | None,
    outcome_ms: int | None,
) -> tuple[int, int] | None:
    if spans is None:
        if end_ms <= start_ms:
            return None
        return max(0, start_ms), end_ms
    candidates: list[tuple[int, int]] = []
    for span in spans:
        start = max(start_ms, span.start_ms)
        end = min(end_ms, span.end_ms)
        if end > start:
            candidates.append((start, end))
    if not candidates:
        return None
    # Prefer the piece that contains the observed outcome (the evidence being
    # clipped), then the action anchor, then the longest/earliest piece.
    for candidate in candidates:
        if outcome_ms is not None and candidate[0] <= outcome_ms < candidate[1]:
            return candidate
    for candidate in candidates:
        if anchor_ms is not None and candidate[0] <= anchor_ms <= candidate[1]:
            return candidate
    return max(candidates, key=lambda item: (item[1] - item[0], -item[0]))


def _subtract_other_attempts(
    start_ms: int,
    end_ms: int,
    others: Sequence[tuple[int, int]],
    anchor_ms: int | None,
    outcome_ms: int | None,
) -> tuple[int, int] | None:
    pieces: list[tuple[int, int]] = [(start_ms, end_ms)]
    for other_start, other_end in others:
        next_pieces: list[tuple[int, int]] = []
        for piece_start, piece_end in pieces:
            if other_end <= piece_start or other_start >= piece_end:
                next_pieces.append((piece_start, piece_end))
                continue
            if other_start > piece_start:
                next_pieces.append((piece_start, other_start))
            if other_end < piece_end:
                next_pieces.append((other_end, piece_end))
        pieces = next_pieces
        if not pieces:
            return None
    if not pieces:
        return None
    if len(pieces) == 1:
        return pieces[0]
    # Prefer the piece containing the outcome, then the anchor, then the longest.
    for piece in pieces:
        if outcome_ms is not None and piece[0] <= outcome_ms < piece[1]:
            return piece
    for piece in pieces:
        if anchor_ms is not None and piece[0] <= anchor_ms < piece[1]:
            return piece
    return max(pieces, key=lambda item: (item[1] - item[0], -item[0]))


def clamp_range_to_included(
    start_ms: int,
    end_ms: int,
    included_spans: Sequence[TimeRange] | None,
    *,
    anchor_ms: int | None = None,
    outcome_ms: int | None = None,
) -> tuple[int, int] | None:
    """Clamp a half-open range to included spans, returning one contiguous piece."""
    if end_ms <= start_ms:
        return None
    return _clamp_single_piece(start_ms, end_ms, included_spans, anchor_ms, outcome_ms)


def failure_evidence_range(
    attempt: Attempt,
    *,
    other_attempts: Sequence[Attempt] = (),
    included_spans: Sequence[TimeRange] | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> TimeRange | None:
    """Compute the failure clip range for a confirmed error attempt.

    ``[max(start, anchor - 5s), min(end, outcome + 3s))`` clamped to included
    spans and trimmed to never include another attempt. Returns ``None`` when
    no reliable anchor/outcome exists or the clamped range is empty.
    """
    if attempt.outcome is not Outcome.ERROR:
        return None
    if attempt.anchor_ms is None or attempt.outcome_ms is None:
        return None
    start = max(attempt.start_ms, attempt.anchor_ms - policy.failure_pre_context_ms)
    end = min(attempt.end_ms, attempt.outcome_ms + policy.failure_post_context_ms)
    if end <= start:
        return None
    clamped = _clamp_single_piece(start, end, included_spans, attempt.anchor_ms, attempt.outcome_ms)
    if clamped is None:
        return None
    start, end = clamped
    others = sorted(
        (other.start_ms, other.end_ms)
        for other in other_attempts
        if other.id != attempt.id
        and other.review_status is not ReviewStatus.IGNORED
        and other.start_ms < end
        and other.end_ms > start
    )
    if others:
        trimmed = _subtract_other_attempts(
            start, end, others, attempt.anchor_ms, attempt.outcome_ms
        )
        if trimmed is None:
            return None
        start, end = trimmed
    if end <= start:
        return None
    return TimeRange(start_ms=start, end_ms=end)


def attempt_clip_range(
    attempt: Attempt,
    *,
    included_spans: Sequence[TimeRange] | None = None,
    anchor_ms: int | None = None,
    outcome_ms: int | None = None,
) -> TimeRange | None:
    """Clamp an attempt's full interval to a single included span."""
    clamped = _clamp_single_piece(
        attempt.start_ms,
        attempt.end_ms,
        included_spans,
        anchor_ms if anchor_ms is not None else attempt.anchor_ms,
        outcome_ms if outcome_ms is not None else attempt.outcome_ms,
    )
    if clamped is None:
        return None
    return TimeRange(start_ms=clamped[0], end_ms=clamped[1])


def short_context_detail(
    evidence_range: TimeRange | None,
    attempt: Attempt,
    *,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> str | None:
    """Describe why failure context is shorter than the policy target."""
    if attempt.anchor_ms is None or attempt.outcome_ms is None:
        return None
    desired_start = max(attempt.start_ms, attempt.anchor_ms - policy.failure_pre_context_ms)
    desired_end = min(attempt.end_ms, attempt.outcome_ms + policy.failure_post_context_ms)
    if evidence_range is None:
        return "no usable failure context after clamping to included spans/other attempts"
    reasons: list[str] = []
    pre = evidence_range.start_ms - (attempt.anchor_ms - policy.failure_pre_context_ms)
    post = (attempt.outcome_ms + policy.failure_post_context_ms) - evidence_range.end_ms
    if (
        evidence_range.start_ms > desired_start
        or attempt.anchor_ms - attempt.start_ms < policy.failure_pre_context_ms
    ):
        available_pre = max(0, attempt.anchor_ms - attempt.start_ms)
        reasons.append(
            f"pre-action context {available_pre} ms < {policy.failure_pre_context_ms} ms target"
        )
    if (
        evidence_range.end_ms < desired_end
        or attempt.end_ms - attempt.outcome_ms < policy.failure_post_context_ms
    ):
        available_post = max(0, attempt.end_ms - attempt.outcome_ms)
        reasons.append(
            f"post-outcome context {available_post} ms < {policy.failure_post_context_ms} ms target"
        )
    if pre > 0 and not reasons:
        reasons.append("context clipped by an excluded span or another attempt")
    if post > 0 and not reasons:
        reasons.append("context clipped by an excluded span or another attempt")
    if not reasons:
        return None
    return "Short context: " + "; ".join(reasons)


# ---------------------------------------------------------------------------
# Attempt ids
# ---------------------------------------------------------------------------


def attempt_letter_id(index: int) -> str:
    """Chronological letter id: a..z, then ``attempt-27`` etc."""
    if index < 26:
        return chr(ord("a") + index)
    return f"attempt-{index + 1}"


def next_attempt_id(existing_ids: Iterable[str]) -> str:
    """Return the next free stable id (next unused letter, else ``attempt-N``)."""
    used = set(existing_ids)
    for code in range(ord("a"), ord("z") + 1):
        candidate = chr(code)
        if candidate not in used:
            return candidate
    counter = 1
    while f"attempt-{counter}" in used:
        counter += 1
    return f"attempt-{counter}"


def sort_and_assign_ids(attempts: Sequence[Attempt]) -> list[Attempt]:
    """Sort chronologically and assign stable ids a, b, c... (unless duplicate)."""
    ordered = sorted(
        attempts,
        key=lambda item: (
            item.start_ms,
            item.end_ms,
            item.anchor_ms if item.anchor_ms is not None else -1,
            item.id,
        ),
    )
    result: list[Attempt] = []
    for index, attempt in enumerate(ordered):
        assigned = attempt_letter_id(index)
        result.append(attempt.model_copy(update={"id": assigned}))
    return result


# ---------------------------------------------------------------------------
# Derivation state machine
# ---------------------------------------------------------------------------


@dataclass
class _Draft:
    start_ms: int
    span: TimeRange
    anchor_event: ConfirmedEvent | None = None
    start_event: ConfirmedEvent | None = None
    terminal: str | None = None  # "success" | "error" | "conflict" | None
    outcome_event: ConfirmedEvent | None = None
    outcome_ms: int | None = None
    pending: bool = False
    orphan_outcome: bool = False
    extra_actions: list[ConfirmedEvent] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    observation_ids: list[str] = field(default_factory=list)
    last_activity_ms: int = 0
    conflict_last_ms: int | None = None

    def add_obs_ids(self, event: ConfirmedEvent | None) -> None:
        if event is None:
            return
        for obs_id in event.observation_ids:
            if obs_id not in self.observation_ids:
                self.observation_ids.append(obs_id)


@dataclass
class AttemptDerivation:
    """Result of segmenting observations into attempts."""

    attempts: list[Attempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _task_tag_for(
    attempt: Attempt,
    task_tag: str | None,
    task_tag_spans: Sequence[tuple[TimeRange, str]],
) -> str | None:
    probe = attempt.anchor_ms if attempt.anchor_ms is not None else attempt.start_ms
    for span, tag in task_tag_spans:
        if span.start_ms <= probe < span.end_ms:
            return tag
    return task_tag


def _describe_attempt(attempt: Attempt, policy: OutcomePolicy) -> Attempt:
    """Fill evidence_label / explanation / uncertainty from observed times."""
    outcome = attempt.outcome
    anchor = attempt.anchor_ms
    out_ms = attempt.outcome_ms
    existing_uncertainty = (attempt.uncertainty or "").strip()

    if outcome is Outcome.ERROR and out_ms is not None:
        label = f"Error confirmed at {out_ms} ms"
        if anchor is not None:
            explanation = (
                f"Error observed at {out_ms} ms, {out_ms - anchor} ms after the action "
                f"anchor at {anchor} ms."
            )
            if attempt.evidence_range is not None:
                explanation += (
                    f" Failure clip spans {attempt.evidence_range.start_ms}-"
                    f"{attempt.evidence_range.end_ms} ms."
                )
        else:
            explanation = f"Error observed at {out_ms} ms without a reliable action anchor."
        uncertainty = (
            f"Onset observed at {out_ms} ms; timing uncertainty depends on sampling density."
        )
    elif outcome is Outcome.SUCCESS and out_ms is not None:
        label = f"Success confirmed at {out_ms} ms"
        if anchor is not None:
            explanation = (
                f"Success observed at {out_ms} ms, {out_ms - anchor} ms after the action "
                f"anchor at {anchor} ms; range preserved through a readable hold to "
                f"{attempt.end_ms} ms."
            )
        else:
            explanation = f"Success observed at {out_ms} ms without a reliable action anchor."
        uncertainty = (
            f"Onset observed at {out_ms} ms; hold length and onset uncertainty depend on "
            "sampling density."
        )
    else:
        label = "Outcome not confirmed"
        explanation = attempt.review_reason or (
            "No confirmed terminal outcome was observed; pending indicators and timeouts do not "
            "prove failure."
        )
        uncertainty = (
            "Needs review: pending states, ambiguous endings and conflicting observations are not "
            "treated as success or failure."
        )

    if attempt.review_reason and attempt.review_reason not in explanation:
        explanation = f"{explanation} {attempt.review_reason}."

    if existing_uncertainty and existing_uncertainty not in uncertainty:
        uncertainty = f"{uncertainty} {existing_uncertainty}"
    if (
        attempt.review_reason
        and attempt.review_status == ReviewStatus.NEEDS_REVIEW
        and attempt.review_reason not in uncertainty
    ):
        uncertainty = f"{uncertainty} Review reason: {attempt.review_reason}."

    return attempt.model_copy(
        update={
            "evidence_label": attempt.evidence_label or label,
            "explanation": attempt.explanation or explanation,
            "uncertainty": uncertainty.strip() or None,
        }
    )


def derive_attempts(
    observations: Sequence[Observation],
    *,
    duration_ms: int | None = None,
    included_spans: Sequence[TimeRange] | None = None,
    task_tag: str | None = None,
    task_tag_spans: Sequence[tuple[TimeRange, str]] = (),
    origin: Origin = Origin.LIVE_GEMINI,
    policy: OutcomePolicy = DEFAULT_POLICY,
    user_confirmed_pts: Mapping[str, Iterable[int]] | None = None,
) -> AttemptDerivation:
    """Derive attempt candidates from stored observations deterministically.

    See the module docstring for segmentation, confirmation and evidence rules.
    ``included_spans`` are authoritative; when omitted, ``[0, duration_ms)`` is
    used. Observations outside included spans are ignored. ``task_tag_spans``
    optionally assigns different task tags to different regions so attempts for
    different forms are never paired blindly.
    """
    policy.validate()
    observations = list(observations)
    if duration_ms is None:
        if included_spans:
            duration_ms = max(span.end_ms for span in included_spans)
        elif observations:
            duration_ms = max(obs.pts_ms for obs in observations) + 1
        else:
            duration_ms = 0
    if duration_ms < 0:
        raise ValueError("duration_ms must be non-negative")
    if included_spans is None:
        spans: list[TimeRange] | None = None
        effective_spans = [TimeRange(start_ms=0, end_ms=duration_ms)] if duration_ms > 0 else []
    else:
        spans = [
            TimeRange(start_ms=max(0, span.start_ms), end_ms=min(span.end_ms, duration_ms))
            for span in included_spans
            if min(span.end_ms, duration_ms) > max(0, span.start_ms)
        ]
        effective_spans = spans
    user_pts = {key: set(value) for key, value in (user_confirmed_pts or {}).items()}

    # ---- confirmed events per detector ---------------------------------
    events_by_detector: dict[str, list[ConfirmedEvent]] = {}
    raw_waiting: list[Sample] = []
    # Reset is resolved first: a reset interval (e.g. 14s..17s) returns the
    # sequence to the starting state, so task_start observations during it
    # belong to the reset transition, not to the next attempt's setup.
    reset_samples = collapse_samples(observations, "reset", spans=spans)
    reset_events = confirm_events(
        reset_samples,
        policy,
        detector="reset",
        user_confirmed=user_pts.get("reset", False),
    )
    events_by_detector["reset"] = reset_events
    reset_intervals = [(ev.onset_ms, ev.last_ms) for ev in reset_events]

    for detector in BUILTIN_SEGMENT_DETECTORS:
        if detector == "reset":
            continue
        samples = collapse_samples(observations, detector, spans=spans)
        if detector == "waiting":
            raw_waiting = samples
            events_by_detector[detector] = []
            continue
        if detector == "task_start" and reset_intervals:
            samples = [
                sample
                for sample in samples
                if not any(start <= sample.pts_ms <= end for start, end in reset_intervals)
            ]
        confirmed_pts = user_pts.get(detector)
        user_arg: bool | Iterable[int] = confirmed_pts if confirmed_pts else False
        # A visible transition (action anchor) may be a single strong frame at
        # sparse sampling; terminal outcomes still require full confirmation.
        confirmed = confirm_events(
            samples,
            policy,
            detector=detector,
            user_confirmed=user_arg,
            accept_strong_single=(detector == "action"),
        )
        events_by_detector[detector] = confirmed

    terminal_events = sorted(
        events_by_detector["error"] + events_by_detector["success"],
        key=lambda ev: (ev.onset_ms, ev.detector),
    )
    conflict_ids: set[int] = set()
    for index, event in enumerate(terminal_events):
        for other in terminal_events[index + 1 :]:
            if other.detector == event.detector:
                continue
            if other.onset_ms > event.last_ms + policy.confirm_window_ms:
                break
            if not (
                event.last_ms + policy.confirm_window_ms < other.onset_ms
                or other.last_ms + policy.confirm_window_ms < event.onset_ms
            ):
                conflict_ids.add(id(event))
                conflict_ids.add(id(other))

    # ---- ordered timeline ----------------------------------------------
    timeline: list[tuple[int, int, str, Any]] = []
    for detector in ("task_start", "action", "error", "success", "reset"):
        for event in events_by_detector[detector]:
            timeline.append((event.onset_ms, _EVENT_PRIORITY[detector], detector, event))
    for sample in raw_waiting:
        if sample.probability is not None and policy.is_yes(sample.probability):
            timeline.append((sample.pts_ms, _EVENT_PRIORITY["waiting"], "waiting", sample))
    timeline.sort(key=lambda item: (item[0], item[1]))

    warnings: list[str] = []
    drafts: list[_Draft] = []
    current: _Draft | None = None
    floor_ms = 0

    def span_for(pts_ms: int) -> TimeRange:
        if not effective_spans:
            return TimeRange(
                start_ms=max(0, min(pts_ms, max(0, duration_ms - 1))), end_ms=max(1, duration_ms)
            )
        found = included_span_containing(pts_ms, effective_spans)
        if found is not None:
            return found
        # Fall back to the span nearest at/after pts.
        after = [span for span in effective_spans if span.start_ms >= pts_ms]
        return after[0] if after else effective_spans[-1]

    def planned_end(draft: _Draft) -> int:
        if draft.terminal == "success" and draft.outcome_ms is not None:
            return draft.outcome_ms + policy.success_hold_target_ms
        if draft.terminal == "error" and draft.outcome_ms is not None:
            return draft.outcome_ms + policy.failure_post_context_ms
        if draft.terminal == "conflict" and draft.conflict_last_ms is not None:
            return draft.conflict_last_ms + policy.failure_post_context_ms
        return draft.last_activity_ms + 1000

    def finalize_current(end_ms: int, *, reason: str) -> None:
        nonlocal current, floor_ms
        draft = current
        current = None
        if draft is None:
            return
        span_end = draft.span.end_ms
        end = min(end_ms, span_end)
        if draft.terminal == "success" and draft.outcome_ms is not None:
            end = max(end, draft.outcome_ms)
            if draft.outcome_ms + policy.success_hold_target_ms < end:
                end = draft.outcome_ms + policy.success_hold_target_ms
        if draft.terminal == "error" and draft.outcome_ms is not None:
            end = max(end, draft.outcome_ms)
        if draft.start_ms >= span_end and draft.span.start_ms >= span_end:
            return
        start = max(0, draft.start_ms)
        if end <= start:
            end = min(span_end, start + 1)
        if end <= start:
            warnings.append(
                f"discarded attempt starting at {start} ms: no room inside included span"
            )
            return

        anchor_ms = draft.anchor_event.onset_ms if draft.anchor_event is not None else None
        outcome = Outcome.UNKNOWN
        outcome_ms: int | None = None
        if draft.terminal == "success" and draft.outcome_event is not None:
            outcome = Outcome.SUCCESS
            outcome_ms = draft.outcome_ms
        elif draft.terminal == "error" and draft.outcome_event is not None:
            outcome = Outcome.ERROR
            outcome_ms = draft.outcome_ms

        review_reasons = list(dict.fromkeys(draft.review_reasons))
        if draft.terminal is None and not review_reasons:
            if draft.pending:
                review_reasons.append(
                    "Pending indicator observed without a confirmed terminal outcome"
                )
            else:
                review_reasons.append("No confirmed outcome observed")
        if draft.terminal == "conflict":
            review_reasons = list(
                dict.fromkeys(review_reasons + ["Conflicting success and error observations"])
            )
        elif outcome is not Outcome.UNKNOWN and anchor_ms is None:
            review_reasons = list(
                dict.fromkeys(
                    review_reasons + ["Outcome observed without a reliable action anchor"]
                )
            )
        if draft.extra_actions:
            review_reasons = list(
                dict.fromkeys(
                    review_reasons + ["Multiple action anchors observed during one attempt"]
                )
            )

        # Clamp anchor/outcome into [start, end] (they were observed inside).
        if anchor_ms is not None and not (start <= anchor_ms <= end):
            anchor_ms = min(max(anchor_ms, start), end)
        if outcome_ms is not None and not (start <= outcome_ms <= end):
            outcome_ms = min(max(outcome_ms, start), end)

        status = ReviewStatus.NEEDS_REVIEW if review_reasons else ReviewStatus.OK
        checks = [f"action at {anchor_ms} ms"] if anchor_ms is not None else []
        if outcome_ms is not None:
            checks.append(f"outcome {outcome.value} at {outcome_ms} ms")
        if draft.pending:
            checks.append("pending indicator observed")
        explanation = None
        uncertainty = None
        if draft.terminal == "success" and outcome_ms is not None:
            hold = max(0, end - outcome_ms)
            if hold < policy.success_hold_min_ms:
                uncertainty = (
                    f"Readable hold after success is only {hold} ms "
                    f"(target {policy.success_hold_min_ms}-{policy.success_hold_target_ms} ms)."
                )
        attempt = Attempt(
            id="?",
            start_ms=start,
            end_ms=end,
            anchor_ms=anchor_ms,
            outcome=outcome,
            outcome_ms=outcome_ms,
            review_status=status,
            review_reason="; ".join(review_reasons) if review_reasons else None,
            origin=origin,
            manual=False,
            evidence_observation_ids=list(draft.observation_ids),
            task_tag=task_tag,
            explanation=explanation,
            uncertainty=uncertainty,
        )
        drafts.append(draft)
        attempts_raw.append(attempt)
        floor_ms = max(floor_ms, end)
        _ = reason

    attempts_raw: list[Attempt] = []
    # `_Draft` is not expected to carry a `conflict` attribute name on the
    # class; expose it via property below.
    for pts_ms, _priority, kind, payload in timeline:
        if current is not None:
            event_span = span_for(pts_ms)
            if event_span.start_ms >= current.span.end_ms:
                # An attempt never crosses an excluded gap: close the old
                # attempt at the end of its included span and start fresh.
                finalize_current(current.span.end_ms, reason="included span boundary")
        if kind == "reset":
            if current is not None:
                finalize_current(pts_ms, reason="reset")
            floor_ms = max(floor_ms, pts_ms)
            current = None
            continue
        if kind == "task_start":
            event: ConfirmedEvent = payload
            if current is None:
                start = max(pts_ms, floor_ms)
                span = span_for(start)
                if span.start_ms >= span.end_ms:
                    continue
                current = _Draft(
                    start_ms=start, span=span, start_event=event, last_activity_ms=pts_ms
                )
                current.add_obs_ids(event)
            elif current.terminal is not None:
                reference = (
                    current.outcome_ms
                    if current.outcome_ms is not None
                    else current.last_activity_ms
                )
                if pts_ms - reference > policy.success_hold_min_ms:
                    end = min(planned_end(current), pts_ms)
                    finalize_current(end, reason="new task start after terminal")
                    start = max(pts_ms, floor_ms)
                    span = span_for(start)
                    current = _Draft(
                        start_ms=start,
                        span=span,
                        start_event=event,
                        last_activity_ms=pts_ms,
                    )
                    current.add_obs_ids(event)
                # else: lingering start UI around the terminal; ignore.
            else:
                # Repeated/persistent start observations during setup or pending
                # wait do not split an attempt (protects slow spinner success).
                if current.start_event is not None:
                    current.add_obs_ids(event)
            continue
        if kind == "action":
            event = payload
            if current is None:
                span = span_for(pts_ms)
                start = max(pts_ms - policy.failure_pre_context_ms, floor_ms, span.start_ms)
                start = min(start, pts_ms)
                if start < span.start_ms:
                    start = span.start_ms
                current = _Draft(
                    start_ms=start,
                    span=span,
                    anchor_event=event,
                    last_activity_ms=pts_ms,
                )
                current.add_obs_ids(event)
            elif current.terminal is not None:
                end = min(planned_end(current), pts_ms)
                finalize_current(end, reason="new action after terminal")
                span = span_for(pts_ms)
                start = max(pts_ms, floor_ms, span.start_ms)
                current = _Draft(
                    start_ms=start,
                    span=span,
                    anchor_event=event,
                    last_activity_ms=pts_ms,
                )
                current.add_obs_ids(event)
            elif current.anchor_event is None:
                current.anchor_event = event
                current.last_activity_ms = max(current.last_activity_ms, pts_ms)
                current.add_obs_ids(event)
            else:
                current.extra_actions.append(event)
                current.last_activity_ms = max(current.last_activity_ms, pts_ms)
                current.add_obs_ids(event)
            continue
        if kind in ("error", "success"):
            event = payload
            if current is None:
                span = span_for(pts_ms)
                start = max(pts_ms - policy.failure_pre_context_ms, floor_ms, span.start_ms)
                start = min(start, pts_ms)
                current = _Draft(
                    start_ms=start,
                    span=span,
                    orphan_outcome=True,
                    last_activity_ms=pts_ms,
                )
                current.review_reasons.append("Outcome observed without a reliable action anchor")
            if current.terminal is not None:
                if current.terminal == kind:
                    # Same outcome persists or repeats; keep first onset.
                    current.last_activity_ms = max(current.last_activity_ms, event.last_ms)
                    current.add_obs_ids(event)
                else:
                    current.terminal = "conflict"
                    current.outcome_event = None
                    current.outcome_ms = None
                    current.conflict_last_ms = max(current.conflict_last_ms or 0, event.last_ms)
                    current.review_reasons.append("Conflicting success and error observations")
                    current.add_obs_ids(event)
                continue
            if id(event) in conflict_ids:
                current.terminal = "conflict"
                current.outcome_event = None
                current.outcome_ms = None
                current.conflict_last_ms = max(current.conflict_last_ms or 0, event.last_ms, pts_ms)
                current.review_reasons.append("Conflicting success and error observations")
                current.add_obs_ids(event)
                continue
            current.terminal = kind
            current.outcome_event = event
            current.outcome_ms = event.onset_ms
            current.last_activity_ms = max(current.last_activity_ms, event.last_ms)
            current.add_obs_ids(event)
            if current.anchor_event is None:
                current.review_reasons.append("Outcome observed without a reliable action anchor")
            continue
        if kind == "waiting":
            sample: Sample = payload
            if current is not None and current.terminal is None:
                current.pending = True
                current.last_activity_ms = max(current.last_activity_ms, sample.pts_ms)
                for obs_id in sample.observation_ids:
                    if obs_id not in current.observation_ids:
                        current.observation_ids.append(obs_id)
            continue

    if current is not None:
        draft = current
        end = planned_end(draft)
        finalize_current(end, reason="end of timeline")

    # ---- assign stable chronological ids --------------------------------
    attempts = sort_and_assign_ids(attempts_raw)

    # ---- evidence ranges and descriptions -------------------------------
    enriched: list[Attempt] = []
    for attempt in attempts:
        update: dict[str, Any] = {}
        if attempt.task_tag is None:
            update["task_tag"] = _task_tag_for(attempt, task_tag, task_tag_spans)
        if (
            attempt.outcome is Outcome.ERROR
            and attempt.anchor_ms is not None
            and attempt.outcome_ms is not None
        ):
            ev_range = failure_evidence_range(
                attempt,
                other_attempts=attempts,
                included_spans=effective_spans if included_spans is not None else None,
                policy=policy,
            )
            update["evidence_range"] = ev_range
            short = short_context_detail(ev_range, attempt, policy=policy)
            if short:
                warnings.append(f"attempt {attempt.id}: {short}")
                existing = attempt.uncertainty or ""
                update["uncertainty"] = f"{short}. {existing}".strip()
        candidate = attempt.model_copy(update=update) if update else attempt
        candidate = _describe_attempt(candidate, policy)
        enriched.append(candidate)

    return AttemptDerivation(attempts=enriched, warnings=warnings)


describe_attempt = _describe_attempt

__all__ = [
    "AttemptDerivation",
    "BUILTIN_SEGMENT_DETECTORS",
    "ConfirmedEvent",
    "Sample",
    "TERMINAL_DETECTORS",
    "attempt_clip_range",
    "attempt_letter_id",
    "clamp_range_to_included",
    "collapse_samples",
    "confirm_events",
    "derive_attempts",
    "describe_attempt",
    "failure_evidence_range",
    "included_span_containing",
    "next_attempt_id",
    "short_context_detail",
    "sort_and_assign_ids",
]
