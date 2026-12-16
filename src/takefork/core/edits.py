"""Reversible review edits applied to an immutable baseline review state.

``apply_edit(state, action)`` is a pure state transition for one ``EditAction``
(``UndoAction`` is handled by ``patch_document`` because undo needs the prior
effective state). ``patch_document(document, revision, action)`` implements
optimistic-concurrency patching: a stale ``revision`` raises
``StaleRevisionError`` and changes nothing; every successful call increments the
revision by 1 and appends an ``EditEvent``.

Undo semantics
--------------
Each non-undo edit records a snapshot of the exact effective ``ReviewState``
before and after the edit. ``undo`` finds the most recent non-undone edit whose
action is not itself ``undo`` (an undo can never be undone), restores its
``previous_state`` exactly, marks that target event ``undone=True``, appends a
new undo ``EditEvent`` at the next revision and recomputes ``can_undo``.

Manual decisions never mutate ``Observation`` rows or claim model origin:
changed attempts get ``manual=True``; attempts created/re-anchored/re-ranged/
re-outcome'd or split/merged get ``origin=manual``; outputs changed by a manual
action get ``origin=manual``; pairs created/edited by the user get
``origin=manual`` and default ``confirmed=True``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from takefork.core.attempts import (
    attempt_clip_range,
    clamp_range_to_included,
    describe_attempt,
    failure_evidence_range,
    next_attempt_id,
    short_context_detail,
)
from takefork.core.errors import EditError, StaleRevisionError
from takefork.core.models import (
    Attempt,
    CreateAttemptAction,
    EditAction,
    EditEvent,
    IgnoreAction,
    MarkOutcomeAction,
    MergeAction,
    MoveAnchorAction,
    NeedsReviewAction,
    Origin,
    Outcome,
    OutputSpec,
    Pair,
    RemoveOutputAction,
    ReviewState,
    ReviewStatus,
    SaveAsEvidenceAction,
    SetRangeAction,
    SplitAction,
    TFModel,
    TimeRange,
    UndoAction,
    UpdatePairAction,
    UseForDemoAction,
)
from takefork.core.pairing import compute_divergence, pair_attempts
from takefork.core.policy import DEFAULT_POLICY, OutcomePolicy

_EDIT_ADAPTER = TypeAdapter(EditAction)


# ---------------------------------------------------------------------------
# Document models
# ---------------------------------------------------------------------------


class EditSnapshot(TFModel):
    """Exact effective states before/after one edit (for undo)."""

    edit_id: str
    revision: int = Field(ge=1)
    previous_state: ReviewState
    new_state: ReviewState
    undone: bool = False


class ReviewDocument(TFModel):
    """Immutable baseline + current effective state + edit history/snapshots."""

    project_id: str
    revision: int = Field(default=0, ge=0)
    baseline: ReviewState
    state: ReviewState
    edits: list[EditEvent] = Field(default_factory=list)
    snapshots: list[EditSnapshot] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] | None = None
    can_undo: bool = False


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def coerce_action(action: EditAction | Mapping[str, Any] | BaseModel) -> EditAction:
    """Validate a JSON/dict/model edit action, raising ``EditError`` on failure."""
    if isinstance(
        action,
        (
            UseForDemoAction,
            SaveAsEvidenceAction,
            RemoveOutputAction,
            NeedsReviewAction,
            IgnoreAction,
            SplitAction,
            MergeAction,
            MoveAnchorAction,
            SetRangeAction,
            MarkOutcomeAction,
            CreateAttemptAction,
            UpdatePairAction,
            UndoAction,
        ),
    ):
        return action
    try:
        if isinstance(action, BaseModel):
            data = action.model_dump(mode="json")
        elif isinstance(action, Mapping):
            data = dict(action)
        else:
            raise EditError("edit action must be a mapping or EditAction model")
        return _EDIT_ADAPTER.validate_python(data)
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0] if errors else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        message = first.get("msg", "invalid action")
        raise EditError(
            f"invalid edit action{f' ({location})' if location else ''}: {message}",
            code="invalid_edit",
            details={"errors": errors},
        ) from exc


# ---------------------------------------------------------------------------
# Shared state helpers (also used by review.py)
# ---------------------------------------------------------------------------


def effective_included_spans(state: ReviewState) -> list[TimeRange]:
    """Included spans used for validation/clamping.

    When ``included_spans`` is empty, the whole source ``[0, duration_ms)`` is
    treated as included. Explicit spans are authoritative.
    """
    if state.included_spans:
        return list(state.included_spans)
    duration = state.project.duration_ms
    if duration > 0:
        return [TimeRange(start_ms=0, end_ms=duration)]
    return []


def _merge_spans(spans: Sequence[TimeRange]) -> list[TimeRange]:
    ordered = sorted(spans, key=lambda span: (span.start_ms, span.end_ms))
    merged: list[TimeRange] = []
    for span in ordered:
        if merged and span.start_ms <= merged[-1].end_ms:
            if span.end_ms > merged[-1].end_ms:
                merged[-1] = TimeRange(start_ms=merged[-1].start_ms, end_ms=span.end_ms)
        else:
            merged.append(TimeRange(start_ms=span.start_ms, end_ms=span.end_ms))
    return merged


def range_covered_by_included(
    start_ms: int, end_ms: int, spans: Sequence[TimeRange]
) -> bool:
    if start_ms < 0 or end_ms <= start_ms:
        return False
    return any(
        span.start_ms <= start_ms and end_ms <= span.end_ms for span in _merge_spans(spans)
    )


def point_in_included(
    pts_ms: int, spans: Sequence[TimeRange], *, allow_span_end: bool = True
) -> bool:
    for span in _merge_spans(spans):
        if span.start_ms <= pts_ms < span.end_ms:
            return True
        if allow_span_end and pts_ms == span.end_ms:
            return True
    return False


def _find_attempt(state: ReviewState, attempt_id: str) -> Attempt:
    for attempt in state.attempts:
        if attempt.id == attempt_id:
            return attempt
    raise EditError(
        f"unknown attempt '{attempt_id}'",
        code="unknown_attempt",
        details={"attempt_id": attempt_id, "available": [a.id for a in state.attempts]},
    )


def _attempt_index(state: ReviewState, attempt_id: str) -> int:
    for index, attempt in enumerate(state.attempts):
        if attempt.id == attempt_id:
            return index
    raise EditError(
        f"unknown attempt '{attempt_id}'",
        code="unknown_attempt",
        details={"attempt_id": attempt_id, "available": [a.id for a in state.attempts]},
    )


def _find_pair(state: ReviewState, pair_id: str) -> Pair:
    for pair in state.pairs:
        if pair.id == pair_id:
            return pair
    raise EditError(
        f"unknown pair '{pair_id}'",
        code="unknown_pair",
        details={"pair_id": pair_id, "available": [p.id for p in state.pairs]},
    )


def _reject_ignored(attempt: Attempt, action_name: str) -> None:
    if attempt.review_status is ReviewStatus.IGNORED:
        raise EditError(
            f"cannot {action_name} ignored attempt '{attempt.id}'; unignore it first",
            code="attempt_ignored",
            details={"attempt_id": attempt.id},
        )


def _validate_source_range(
    state: ReviewState, start_ms: int, end_ms: int, *, label: str
) -> None:
    if end_ms <= start_ms:
        raise EditError(f"{label}: end_ms must be greater than start_ms")
    if start_ms < 0:
        raise EditError(f"{label}: start_ms must be non-negative")
    duration = state.project.duration_ms
    if duration > 0 and end_ms > duration:
        raise EditError(
            f"{label}: range {start_ms}-{end_ms} ms exceeds source duration {duration} ms",
            code="out_of_range",
        )
    spans = effective_included_spans(state)
    if not range_covered_by_included(start_ms, end_ms, spans):
        raise EditError(
            f"{label}: range {start_ms}-{end_ms} ms is not within the included spans",
            code="excluded_range",
            details={"start_ms": start_ms, "end_ms": end_ms},
        )


def _clamp_output_to_attempt(
    output: OutputSpec,
    attempt: Attempt,
    spans: Sequence[TimeRange],
) -> OutputSpec | None:
    start = max(output.start_ms, attempt.start_ms)
    end = min(output.end_ms, attempt.end_ms)
    clamped = clamp_range_to_included(
        start,
        end,
        spans,
        anchor_ms=attempt.anchor_ms,
        outcome_ms=attempt.outcome_ms,
    )
    if clamped is None:
        return None
    new_start, new_end = clamped
    if new_start == output.start_ms and new_end == output.end_ms:
        return output
    return output.model_copy(update={"start_ms": new_start, "end_ms": new_end, "origin": Origin.MANUAL})


def _sort_evidence(outputs: Sequence[OutputSpec], attempts: Sequence[Attempt]) -> list[OutputSpec]:
    order = {attempt.id: index for index, attempt in enumerate(attempts)}

    def key(output: OutputSpec) -> tuple:
        return (order.get(output.attempt_id, len(order)), output.start_ms, output.id)

    return sorted(outputs, key=key)


def pair_offset_bounds(left: Attempt, right: Attempt) -> tuple[int, int]:
    """Inclusive non-negative shared-offset bounds for two attempts."""
    if left.anchor_ms is None or right.anchor_ms is None:
        return 0, 0
    upper = min(left.end_ms - left.anchor_ms, right.end_ms - right.anchor_ms)
    return 0, max(0, upper)


def compute_attempt_evidence_range(
    attempt: Attempt,
    *,
    other_attempts: Sequence[Attempt],
    included_spans: Sequence[TimeRange] | None,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> TimeRange | None:
    """Recompute the canonical evidence range stored on an attempt."""
    if attempt.outcome is Outcome.ERROR:
        if attempt.anchor_ms is None or attempt.outcome_ms is None:
            return None
        return failure_evidence_range(
            attempt,
            other_attempts=other_attempts,
            included_spans=included_spans,
            policy=policy,
        )
    if attempt.evidence_range is not None:
        start = max(attempt.evidence_range.start_ms, attempt.start_ms)
        end = min(attempt.evidence_range.end_ms, attempt.end_ms)
        clamped = clamp_range_to_included(
            start,
            end,
            included_spans,
            anchor_ms=attempt.anchor_ms,
            outcome_ms=attempt.outcome_ms,
        )
        if clamped is not None:
            return TimeRange(start_ms=clamped[0], end_ms=clamped[1])
    return None


def _recompute_attempt_evidence_range(
    state: ReviewState, attempt: Attempt, spans: Sequence[TimeRange], policy: OutcomePolicy
) -> Attempt:
    others = [item for item in state.attempts if item.id != attempt.id]
    new_range = compute_attempt_evidence_range(
        attempt, other_attempts=others, included_spans=spans, policy=policy
    )
    if new_range == attempt.evidence_range:
        return attempt
    return attempt.model_copy(update={"evidence_range": new_range})


def _resynthesize_attempt(attempt: Attempt, policy: OutcomePolicy) -> Attempt:
    """Refresh derived label/explanation/uncertainty after a manual change."""
    short = (
        short_context_detail(attempt.evidence_range, attempt, policy=policy)
        if attempt.outcome is Outcome.ERROR
        else None
    )
    base = attempt.model_copy(
        update={
            "evidence_label": None,
            "explanation": None,
            "uncertainty": short,
        }
    )
    return describe_attempt(base, policy)


def _recompute_recommended_pair_id(pairs: Sequence[Pair], attempts: Sequence[Attempt]) -> str | None:
    by_id = {attempt.id: attempt for attempt in attempts}
    candidates: list[tuple[float, int, str]] = []
    for pair in pairs:
        if not pair.confirmed or not pair.resolved:
            continue
        left = by_id.get(pair.left)
        right = by_id.get(pair.right)
        if left is None or right is None:
            continue
        if left.review_status is ReviewStatus.IGNORED or right.review_status is ReviewStatus.IGNORED:
            continue
        if {left.outcome, right.outcome} != {Outcome.SUCCESS, Outcome.ERROR}:
            continue
        similarity = pair.match_similarity if pair.match_similarity is not None else 0.0
        earliest = min(left.start_ms, right.start_ms)
        candidates.append((-similarity, earliest, pair.id))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


def _update_recommended(state: ReviewState) -> None:
    state.recommended_pair_id = _recompute_recommended_pair_id(state.pairs, state.attempts)


def _refresh_pair(pair: Pair, by_id: Mapping[str, Attempt]) -> Pair | None:
    left = by_id.get(pair.left)
    right = by_id.get(pair.right)
    if left is None or right is None:
        return None
    if (
        left.review_status is ReviewStatus.IGNORED
        or right.review_status is ReviewStatus.IGNORED
    ):
        return None
    _lo, hi = pair_offset_bounds(left, right)
    if left.anchor_ms is None or right.anchor_ms is None:
        return pair.model_copy(
            update={
                "offset_ms": 0,
                "resolved": False,
                "difference_start_ms": None,
                "difference_end_ms": None,
            }
        )
    divergence = compute_divergence(left, right)
    if divergence is None:
        return pair.model_copy(
            update={
                "offset_ms": min(max(0, pair.offset_ms), hi),
                "resolved": False,
                "difference_start_ms": None,
                "difference_end_ms": None,
            }
        )
    in_range = divergence.offset_ms <= hi
    resolved = divergence.resolved and in_range
    confirmed = pair.confirmed
    if not resolved and pair.origin not in (Origin.MANUAL, Origin.SAMPLE_HAND_LABELED):
        confirmed = False
    return pair.model_copy(
        update={
            "offset_ms": min(max(0, divergence.offset_ms), hi),
            "resolved": resolved,
            "difference_start_ms": divergence.difference_start_ms if resolved else None,
            "difference_end_ms": divergence.difference_end_ms if resolved else None,
            "confirmed": confirmed,
        }
    )


def _refresh_pairs_for_attempts(
    state: ReviewState,
    attempt_ids: Iterable[str],
    *,
    remove_touching: bool = False,
    drop_same_outcome: bool = False,
) -> None:
    ids = set(attempt_ids)
    by_id = {attempt.id: attempt for attempt in state.attempts}
    updated: list[Pair] = []
    for pair in state.pairs:
        touches = pair.left in ids or pair.right in ids
        if touches and remove_touching:
            continue
        if touches:
            if drop_same_outcome:
                left = by_id.get(pair.left)
                right = by_id.get(pair.right)
                if left is not None and right is not None and compute_divergence(left, right) is None:
                    # Confirmed outcomes now agree: no divergence pair exists.
                    continue
            refreshed = _refresh_pair(pair, by_id)
            if refreshed is not None:
                updated.append(refreshed)
        else:
            updated.append(pair)
    state.pairs = updated
    _update_recommended(state)


# ---------------------------------------------------------------------------
# Output derivation helpers
# ---------------------------------------------------------------------------


def _evidence_for_attempt(
    state: ReviewState, attempt_id: str
) -> tuple[int, OutputSpec] | None:
    for index, output in enumerate(state.evidence):
        if output.attempt_id == attempt_id:
            return index, output
    return None


def derive_demo_output(
    attempt: Attempt,
    *,
    spans: Sequence[TimeRange],
    origin: Origin = Origin.MANUAL,
    existing: OutputSpec | None = None,
) -> OutputSpec:
    clipped = attempt_clip_range(attempt, included_spans=spans)
    if clipped is None:
        raise EditError(
            f"attempt '{attempt.id}' has no range inside the included spans",
            code="excluded_range",
        )
    if (
        existing is not None
        and existing.attempt_id == attempt.id
        and existing.start_ms == clipped.start_ms
        and existing.end_ms == clipped.end_ms
        and existing.filename == "demo.mp4"
        and existing.enabled
    ):
        return existing
    return OutputSpec(
        id="demo",
        kind="demo",
        attempt_id=attempt.id,
        start_ms=clipped.start_ms,
        end_ms=clipped.end_ms,
        filename="demo.mp4",
        label="Clean demo",
        enabled=True,
        origin=origin,
    )


def derive_evidence_output(
    attempt: Attempt,
    *,
    other_attempts: Sequence[Attempt],
    spans: Sequence[TimeRange],
    origin: Origin = Origin.MANUAL,
    policy: OutcomePolicy = DEFAULT_POLICY,
    existing: OutputSpec | None = None,
    all_evidence: Sequence[OutputSpec] = (),
) -> OutputSpec:
    """Derive the evidence OutputSpec for an attempt per edit semantics."""
    if attempt.evidence_range is not None:
        base = clamp_range_to_included(
            max(attempt.evidence_range.start_ms, attempt.start_ms),
            min(attempt.evidence_range.end_ms, attempt.end_ms),
            spans,
            anchor_ms=attempt.anchor_ms,
            outcome_ms=attempt.outcome_ms,
        )
        if base is not None:
            # Re-run failure trimming to never include another attempt.
            if attempt.outcome is Outcome.ERROR and attempt.anchor_ms is not None and attempt.outcome_ms is not None:
                failure = failure_evidence_range(
                    attempt,
                    other_attempts=other_attempts,
                    included_spans=spans,
                    policy=policy,
                )
                range_pair = (
                    (failure.start_ms, failure.end_ms)
                    if failure is not None
                    else base
                )
            else:
                range_pair = base
        else:
            range_pair = None
    else:
        range_pair = None
    if range_pair is None:
        if attempt.outcome is Outcome.ERROR and attempt.anchor_ms is not None and attempt.outcome_ms is not None:
            failure = failure_evidence_range(
                attempt,
                other_attempts=other_attempts,
                included_spans=spans,
                policy=policy,
            )
            if failure is not None:
                range_pair = (failure.start_ms, failure.end_ms)
        if range_pair is None:
            clipped = attempt_clip_range(attempt, included_spans=spans)
            if clipped is not None:
                range_pair = (clipped.start_ms, clipped.end_ms)
    if range_pair is None:
        raise EditError(
            f"attempt '{attempt.id}' has no valid evidence range",
            code="no_valid_range",
        )
    start_ms, end_ms = range_pair
    if end_ms <= start_ms:
        raise EditError(
            f"attempt '{attempt.id}' has no valid evidence range",
            code="no_valid_range",
        )

    filename = None
    output_id = None
    if existing is not None:
        filename = existing.filename
        output_id = existing.id
    else:
        for candidate in all_evidence:
            if candidate.attempt_id == attempt.id:
                filename = candidate.filename
                output_id = candidate.id
                break
    if not filename:
        filename = f"evidence/attempt-{attempt.id}.mp4"
    if not output_id:
        output_id = f"evidence-{attempt.id}"
        used_ids = {output.id for output in all_evidence if output is not existing}
        suffix = 2
        while output_id in used_ids:
            output_id = f"evidence-{attempt.id}-{suffix}"
            suffix += 1

    if (
        existing is not None
        and existing.start_ms == start_ms
        and existing.end_ms == end_ms
        and existing.filename == filename
        and existing.origin is origin
        and existing.attempt_id == attempt.id
    ):
        return existing
    return OutputSpec(
        id=output_id,
        kind="evidence",
        attempt_id=attempt.id,
        start_ms=start_ms,
        end_ms=end_ms,
        filename=filename,
        label="Bug clip",
        enabled=True,
        origin=origin,
    )


def _sync_evidence_output(
    state: ReviewState,
    attempt: Attempt,
    spans: Sequence[TimeRange],
    *,
    policy: OutcomePolicy,
    remove_if_empty: bool = False,
) -> None:
    found = _evidence_for_attempt(state, attempt.id)
    if found is None:
        return
    index, existing = found
    if attempt.outcome is Outcome.ERROR and attempt.evidence_range is not None:
        new_range = attempt.evidence_range
    else:
        clamped = clamp_range_to_included(
            max(existing.start_ms, attempt.start_ms),
            min(existing.end_ms, attempt.end_ms),
            spans,
            anchor_ms=attempt.anchor_ms,
            outcome_ms=attempt.outcome_ms,
        )
        if clamped is None:
            if remove_if_empty:
                state.evidence = [out for i, out in enumerate(state.evidence) if i != index]
            return
        new_range = TimeRange(start_ms=clamped[0], end_ms=clamped[1])
    if new_range.start_ms == existing.start_ms and new_range.end_ms == existing.end_ms:
        return
    updated = existing.model_copy(
        update={
            "start_ms": new_range.start_ms,
            "end_ms": new_range.end_ms,
            "origin": Origin.MANUAL,
        }
    )
    state.evidence = [
        updated if i == index else out for i, out in enumerate(state.evidence)
    ]


# ---------------------------------------------------------------------------
# Individual edit transitions
# ---------------------------------------------------------------------------


def _apply_use_for_demo(state: ReviewState, action: UseForDemoAction) -> None:
    spans = effective_included_spans(state)
    attempt = _find_attempt(state, action.attempt_id)
    _reject_ignored(attempt, "use for demo")
    state.demo = derive_demo_output(
        attempt, spans=spans, origin=Origin.MANUAL, existing=state.demo
    )


def _apply_save_as_evidence(state: ReviewState, action: SaveAsEvidenceAction) -> None:
    spans = effective_included_spans(state)
    attempt = _find_attempt(state, action.attempt_id)
    _reject_ignored(attempt, "save as evidence")
    others = [item for item in state.attempts if item.id != attempt.id]
    found = _evidence_for_attempt(state, attempt.id)
    existing = found[1] if found else None
    output = derive_evidence_output(
        attempt,
        other_attempts=others,
        spans=spans,
        origin=Origin.MANUAL,
        existing=existing,
        all_evidence=state.evidence,
    )
    if found is not None:
        index, _old = found
        state.evidence = [
            output if i == index else item for i, item in enumerate(state.evidence)
        ]
    else:
        state.evidence = list(state.evidence) + [output]
    state.evidence = _sort_evidence(state.evidence, state.attempts)


def _apply_remove_output(state: ReviewState, action: RemoveOutputAction) -> None:
    output_id = action.output_id
    if state.demo is not None and (output_id == "demo" or state.demo.id == output_id):
        state.demo = None
        return
    for index, output in enumerate(state.evidence):
        if output.id == output_id:
            state.evidence = [
                item for i, item in enumerate(state.evidence) if i != index
            ]
            return
    raise EditError(
        f"unknown output '{output_id}'",
        code="unknown_output",
        details={"output_id": output_id},
    )


def _apply_needs_review(state: ReviewState, action: NeedsReviewAction) -> None:
    attempt = _find_attempt(state, action.attempt_id)
    _reject_ignored(attempt, "change review status of")
    if action.needs_review:
        reason = action.reason
        if reason is None:
            if attempt.review_status is ReviewStatus.NEEDS_REVIEW and attempt.review_reason:
                reason = attempt.review_reason
            else:
                reason = "Marked needs review by user"
        attempt.review_status = ReviewStatus.NEEDS_REVIEW
        attempt.review_reason = reason
        attempt.recommended = False
        attempt.rank = None
        attempt.rank_score = None
    else:
        attempt.review_status = ReviewStatus.OK
        attempt.review_reason = None
    attempt.manual = True


def _apply_ignore(state: ReviewState, action: IgnoreAction) -> None:
    index = _attempt_index(state, action.attempt_id)
    attempt = state.attempts[index].model_copy(deep=True)
    if action.ignored:
        attempt.review_status = ReviewStatus.IGNORED
        attempt.review_reason = "Ignored by user"
        attempt.manual = True
        attempt.rank = None
        attempt.rank_score = None
        attempt.recommended = False
        state.attempts[index] = attempt
        # Outputs referencing ignored attempts are removed.
        if state.demo is not None and state.demo.attempt_id == attempt.id:
            state.demo = None
        state.evidence = [
            output for output in state.evidence if output.attempt_id != attempt.id
        ]
        # Pairs referencing ignored attempts are removed.
        state.pairs = [
            pair
            for pair in state.pairs
            if pair.left != attempt.id and pair.right != attempt.id
        ]
    else:
        attempt.review_status = ReviewStatus.OK
        attempt.review_reason = None
        attempt.manual = True
        state.attempts[index] = attempt
    _update_recommended(state)


def _outputs_for_split(
    state: ReviewState,
    old_attempt: Attempt,
    at_ms: int,
    new_id: str,
) -> tuple[OutputSpec | None, list[OutputSpec]]:
    def fits_left(start: int, end: int) -> bool:
        return old_attempt.start_ms <= start and end <= at_ms

    def fits_right(start: int, end: int) -> bool:
        return at_ms <= start and end <= old_attempt.end_ms

    demo = state.demo
    if demo is not None and demo.attempt_id == old_attempt.id:
        if fits_left(demo.start_ms, demo.end_ms):
            demo = demo
        elif fits_right(demo.start_ms, demo.end_ms):
            demo = demo.model_copy(update={"attempt_id": new_id, "origin": Origin.MANUAL})
        else:
            demo = None

    evidence: list[OutputSpec] = []
    for output in state.evidence:
        if output.attempt_id != old_attempt.id:
            evidence.append(output)
            continue
        if fits_left(output.start_ms, output.end_ms):
            evidence.append(output)
        elif fits_right(output.start_ms, output.end_ms):
            evidence.append(
                output.model_copy(update={"attempt_id": new_id, "origin": Origin.MANUAL})
            )
        # Else the output spanned the split point: drop it (can be re-saved).
    return demo, evidence


def _apply_split(state: ReviewState, action: SplitAction, policy: OutcomePolicy) -> None:
    spans = effective_included_spans(state)
    index = _attempt_index(state, action.attempt_id)
    old = state.attempts[index].model_copy(deep=True)
    _reject_ignored(old, "split")
    at_ms = action.at_ms
    if not (old.start_ms < at_ms < old.end_ms):
        raise EditError(
            f"split point {at_ms} ms must be strictly inside attempt '{old.id}' "
            f"({old.start_ms}-{old.end_ms} ms)",
            code="invalid_split",
        )
    _validate_source_range(state, old.start_ms, at_ms, label="split left part")
    _validate_source_range(state, at_ms, old.end_ms, label="split right part")

    existing_ids = [item.id for item in state.attempts]
    new_id = next_attempt_id(existing_ids)

    anchor_left = old.anchor_ms is not None and old.anchor_ms < at_ms
    anchor_right = old.anchor_ms is not None and old.anchor_ms >= at_ms
    outcome_left = old.outcome_ms is not None and old.outcome_ms < at_ms
    outcome_right = old.outcome_ms is not None and old.outcome_ms >= at_ms
    if old.outcome is not Outcome.UNKNOWN and old.outcome_ms is None:
        # Outcome without a time: attach to the side containing the anchor (or left).
        if anchor_right:
            outcome_right = True
        else:
            outcome_left = True

    def build_side(
        side_id: str, start_ms: int, end_ms: int, has_anchor: bool, has_outcome: bool
    ) -> Attempt:
        anchor = old.anchor_ms if has_anchor else None
        outcome = old.outcome if has_outcome else Outcome.UNKNOWN
        outcome_ms = old.outcome_ms if (has_outcome and old.outcome_ms is not None) else None
        if has_outcome and outcome_ms is None and old.outcome_ms is None and old.outcome is not Outcome.UNKNOWN:
            outcome_ms = None
        reasons: list[str] = []
        if anchor is None:
            reasons.append("Split attempt has no action anchor")
        if outcome is Outcome.UNKNOWN:
            reasons.append("Split attempt has no confirmed outcome")
        elif outcome_ms is None:
            reasons.append("Outcome time not set")
        if old.review_status is ReviewStatus.NEEDS_REVIEW and not reasons:
            reasons.append(old.review_reason or "Attempt needs review")
        status = ReviewStatus.NEEDS_REVIEW if reasons else ReviewStatus.OK
        return Attempt(
            id=side_id,
            start_ms=start_ms,
            end_ms=end_ms,
            anchor_ms=anchor,
            outcome=outcome,
            outcome_ms=outcome_ms,
            review_status=status,
            review_reason="; ".join(reasons) if reasons else None,
            origin=Origin.MANUAL,
            manual=True,
            evidence_observation_ids=list(old.evidence_observation_ids),
            task_tag=old.task_tag,
        )

    left_attempt = build_side(old.id, old.start_ms, at_ms, anchor_left, outcome_left)
    right_attempt = build_side(new_id, at_ms, old.end_ms, anchor_right, outcome_right)

    attempts = list(state.attempts)
    attempts[index] = left_attempt
    attempts.append(right_attempt)
    state.attempts = sorted(attempts, key=lambda item: (item.start_ms, item.end_ms, item.id))

    # Pairs touching the split attempt are invalidated (ids/ranges changed).
    state.pairs = [
        pair for pair in state.pairs if pair.left != old.id and pair.right != old.id
    ]
    demo, evidence = _outputs_for_split(state, old, at_ms, new_id)
    state.demo = demo
    state.evidence = _sort_evidence(evidence, state.attempts)

    # Recompute evidence ranges with both sides present.
    by_id = {item.id: item for item in state.attempts}
    for side_id in (old.id, new_id):
        side = _recompute_attempt_evidence_range(state, by_id[side_id], spans, policy)
        by_id[side_id] = _resynthesize_attempt(side, policy)
    state.attempts = [
        by_id[item.id] if item.id in (old.id, new_id) else item for item in state.attempts
    ]
    _update_recommended(state)


def _apply_merge(state: ReviewState, action: MergeAction, policy: OutcomePolicy) -> None:
    ids = list(action.attempt_ids)
    if len(ids) != 2 or ids[0] == ids[1]:
        raise EditError("merge requires two distinct attempt ids", code="invalid_merge")
    spans = effective_included_spans(state)
    first_lookup = _find_attempt(state, ids[0])
    second_lookup = _find_attempt(state, ids[1])
    _reject_ignored(first_lookup, "merge")
    _reject_ignored(second_lookup, "merge")

    active = sorted(
        [item for item in state.attempts if item.review_status is not ReviewStatus.IGNORED],
        key=lambda item: (item.start_ms, item.end_ms, item.id),
    )
    positions = {item.id: idx for idx, item in enumerate(active)}
    if abs(positions[ids[0]] - positions[ids[1]]) != 1:
        raise EditError(
            "merge requires adjacent attempts (no other active attempt between them)",
            code="not_adjacent",
        )
    if positions[ids[0]] < positions[ids[1]]:
        earlier_id, later_id = ids[0], ids[1]
    else:
        earlier_id, later_id = ids[1], ids[0]
    earlier = _find_attempt(state, earlier_id).model_copy(deep=True)
    later = _find_attempt(state, later_id).model_copy(deep=True)

    start_ms = min(earlier.start_ms, later.start_ms)
    end_ms = max(earlier.end_ms, later.end_ms)
    _validate_source_range(state, start_ms, end_ms, label="merged attempt")

    anchor_ms = later.anchor_ms if later.anchor_ms is not None else earlier.anchor_ms
    if later.outcome is not Outcome.UNKNOWN:
        outcome = later.outcome
        if later.outcome_ms is not None:
            outcome_ms = later.outcome_ms
        elif earlier.outcome is outcome:
            outcome_ms = earlier.outcome_ms
        else:
            outcome_ms = None
    elif earlier.outcome is not Outcome.UNKNOWN:
        outcome = earlier.outcome
        outcome_ms = earlier.outcome_ms
    else:
        outcome = Outcome.UNKNOWN
        outcome_ms = None

    reasons: list[str] = []
    if anchor_ms is None:
        reasons.append("Merged attempt has no action anchor")
    if outcome is Outcome.UNKNOWN:
        reasons.append("Merged attempt has no confirmed outcome")
    elif outcome_ms is None:
        reasons.append("Outcome time not set")
    status = ReviewStatus.NEEDS_REVIEW if reasons else ReviewStatus.OK
    merged = Attempt(
        id=earlier.id,
        start_ms=start_ms,
        end_ms=end_ms,
        anchor_ms=anchor_ms,
        outcome=outcome,
        outcome_ms=outcome_ms,
        review_status=status,
        review_reason="; ".join(reasons) if reasons else None,
        origin=Origin.MANUAL,
        manual=True,
        evidence_observation_ids=list(
            dict.fromkeys(
                list(earlier.evidence_observation_ids) + list(later.evidence_observation_ids)
            )
        ),
        task_tag=later.task_tag if later.task_tag is not None else earlier.task_tag,
    )

    merged_ids = {earlier.id, later.id}
    attempts = [item for item in state.attempts if item.id not in merged_ids]
    attempts.append(merged)
    state.attempts = sorted(attempts, key=lambda item: (item.start_ms, item.end_ms, item.id))

    # Pairs touching either merged attempt are removed.
    state.pairs = [
        pair for pair in state.pairs if pair.left not in merged_ids and pair.right not in merged_ids
    ]
    _update_recommended(state)

    def reassign(output: OutputSpec) -> OutputSpec | None:
        if output.attempt_id not in merged_ids:
            return output
        if start_ms <= output.start_ms and output.end_ms <= end_ms:
            return output.model_copy(
                update={"attempt_id": merged.id, "origin": Origin.MANUAL}
            )
        return None

    if state.demo is not None:
        state.demo = reassign(state.demo)
    new_evidence: list[OutputSpec] = []
    seen_evidence_ids: set[str] = set()
    for output in state.evidence:
        candidate = reassign(output)
        if candidate is None:
            continue
        if candidate.id in seen_evidence_ids:
            candidate = candidate.model_copy(update={"id": f"{candidate.id}-merged"})
        seen_evidence_ids.add(candidate.id)
        new_evidence.append(candidate)
    state.evidence = _sort_evidence(new_evidence, state.attempts)

    merged = _recompute_attempt_evidence_range(
        state,
        next(item for item in state.attempts if item.id == merged.id),
        spans,
        policy,
    )
    merged = _resynthesize_attempt(merged, policy)
    state.attempts = [merged if item.id == merged.id else item for item in state.attempts]


def _apply_move_anchor(
    state: ReviewState, action: MoveAnchorAction, policy: OutcomePolicy
) -> None:
    spans = effective_included_spans(state)
    index = _attempt_index(state, action.attempt_id)
    attempt = state.attempts[index].model_copy(deep=True)
    _reject_ignored(attempt, "move the anchor of")
    anchor = action.anchor_ms
    if not (attempt.start_ms <= anchor <= attempt.end_ms):
        raise EditError(
            f"anchor_ms {anchor} must lie within attempt '{attempt.id}' "
            f"({attempt.start_ms}-{attempt.end_ms} ms)",
            code="invalid_anchor",
        )
    if not point_in_included(anchor, spans, allow_span_end=True):
        raise EditError(
            f"anchor_ms {anchor} is outside the included spans",
            code="excluded_range",
        )
    attempt.anchor_ms = anchor
    attempt.manual = True
    attempt.origin = Origin.MANUAL
    attempt.rank = None
    attempt.rank_score = None
    attempt.recommended = False
    state.attempts[index] = attempt
    attempt = _recompute_attempt_evidence_range(state, attempt, spans, policy)
    if attempt.outcome is Outcome.ERROR and attempt.evidence_range is None:
        # Anchor move invalidated the failure context: drop the derived clip.
        state.evidence = [
            output for output in state.evidence if output.attempt_id != attempt.id
        ]
    else:
        _sync_evidence_output(state, attempt, spans, policy=policy, remove_if_empty=True)
    attempt = _resynthesize_attempt(attempt, policy)
    state.attempts[index] = attempt
    _refresh_pairs_for_attempts(state, [attempt.id])


def _apply_set_range(
    state: ReviewState, action: SetRangeAction, policy: OutcomePolicy
) -> None:
    spans = effective_included_spans(state)
    index = _attempt_index(state, action.attempt_id)
    attempt = state.attempts[index].model_copy(deep=True)
    _reject_ignored(attempt, "change the range of")
    start_ms, end_ms = action.start_ms, action.end_ms
    _validate_source_range(state, start_ms, end_ms, label="attempt range")
    if attempt.anchor_ms is not None and not (start_ms <= attempt.anchor_ms <= end_ms):
        raise EditError(
            f"anchor_ms {attempt.anchor_ms} must remain inside the new range "
            f"{start_ms}-{end_ms} ms",
            code="invalid_range",
        )
    if attempt.outcome_ms is not None and not (start_ms <= attempt.outcome_ms <= end_ms):
        raise EditError(
            f"outcome_ms {attempt.outcome_ms} must remain inside the new range "
            f"{start_ms}-{end_ms} ms",
            code="invalid_range",
        )
    attempt.start_ms = start_ms
    attempt.end_ms = end_ms
    attempt.manual = True
    attempt.origin = Origin.MANUAL
    attempt.rank = None
    attempt.rank_score = None
    attempt.recommended = False
    state.attempts[index] = attempt
    attempt = _recompute_attempt_evidence_range(state, attempt, spans, policy)
    state.attempts[index] = attempt

    if state.demo is not None and state.demo.attempt_id == attempt.id:
        clipped = attempt_clip_range(attempt, included_spans=spans)
        if clipped is None:
            state.demo = None
        else:
            state.demo = state.demo.model_copy(
                update={
                    "start_ms": clipped.start_ms,
                    "end_ms": clipped.end_ms,
                    "origin": Origin.MANUAL,
                }
            )
    _sync_evidence_output(state, attempt, spans, policy=policy, remove_if_empty=True)
    state.evidence = _sort_evidence(state.evidence, state.attempts)
    attempt = _resynthesize_attempt(attempt, policy)
    state.attempts[index] = attempt


def _apply_mark_outcome(
    state: ReviewState, action: MarkOutcomeAction, policy: OutcomePolicy
) -> None:
    spans = effective_included_spans(state)
    index = _attempt_index(state, action.attempt_id)
    attempt = state.attempts[index].model_copy(deep=True)
    _reject_ignored(attempt, "mark the outcome of")

    outcome = action.outcome
    outcome_ms = action.outcome_ms
    if outcome is Outcome.UNKNOWN:
        outcome_ms = None
    elif outcome_ms is None:
        # Keep an existing outcome time only when the outcome label is
        # unchanged; changing the label without a time clears it for review.
        outcome_ms = attempt.outcome_ms if attempt.outcome == outcome else None
    if outcome_ms is not None and not (attempt.start_ms <= outcome_ms <= attempt.end_ms):
        raise EditError(
            f"outcome_ms {outcome_ms} must lie within attempt '{attempt.id}' "
            f"({attempt.start_ms}-{attempt.end_ms} ms)",
            code="invalid_outcome",
        )
    attempt.outcome = outcome
    attempt.outcome_ms = outcome_ms
    attempt.manual = True
    attempt.origin = Origin.MANUAL
    attempt.rank = None
    attempt.rank_score = None
    attempt.recommended = False

    reasons: list[str] = []
    if outcome is Outcome.UNKNOWN:
        reasons.append("Outcome marked unknown by user")
    else:
        if attempt.anchor_ms is None:
            reasons.append("Outcome marked without an action anchor")
        if outcome_ms is None:
            reasons.append("Outcome time not set")
    if reasons:
        attempt.review_status = ReviewStatus.NEEDS_REVIEW
        attempt.review_reason = "; ".join(reasons)
    else:
        attempt.review_status = ReviewStatus.OK
        attempt.review_reason = None

    if outcome is Outcome.ERROR and attempt.anchor_ms is not None and outcome_ms is not None:
        attempt.evidence_range = None
    else:
        attempt.evidence_range = None
    state.attempts[index] = attempt
    attempt = _recompute_attempt_evidence_range(state, attempt, spans, policy)
    state.attempts[index] = attempt
    if attempt.outcome is Outcome.ERROR:
        _sync_evidence_output(state, attempt, spans, policy=policy, remove_if_empty=False)
    else:
        _sync_evidence_output(state, attempt, spans, policy=policy, remove_if_empty=False)
    attempt = _resynthesize_attempt(attempt, policy)
    state.attempts[index] = attempt
    _refresh_pairs_for_attempts(state, [attempt.id], drop_same_outcome=True)


def _apply_create_attempt(
    state: ReviewState, action: CreateAttemptAction, policy: OutcomePolicy
) -> None:
    spans = effective_included_spans(state)
    start_ms, end_ms = action.start_ms, action.end_ms
    _validate_source_range(state, start_ms, end_ms, label="new attempt")
    if action.anchor_ms is not None and not (start_ms <= action.anchor_ms <= end_ms):
        raise EditError(
            f"anchor_ms {action.anchor_ms} must lie within the new attempt "
            f"({start_ms}-{end_ms} ms)",
            code="invalid_anchor",
        )
    if action.outcome_ms is not None and not (start_ms <= action.outcome_ms <= end_ms):
        raise EditError(
            f"outcome_ms {action.outcome_ms} must lie within the new attempt "
            f"({start_ms}-{end_ms} ms)",
            code="invalid_outcome",
        )
    new_id = next_attempt_id([item.id for item in state.attempts])
    outcome = action.outcome
    outcome_ms = action.outcome_ms if outcome is not Outcome.UNKNOWN else None
    task_tag = action.task_tag
    if task_tag is None:
        existing_tags = {
            item.task_tag for item in state.attempts if item.task_tag is not None
        }
        if len(existing_tags) == 1:
            task_tag = next(iter(existing_tags))
    reasons: list[str] = []
    if outcome is Outcome.UNKNOWN:
        reasons.append("Manually created attempt has no confirmed outcome")
    status = ReviewStatus.NEEDS_REVIEW if reasons else ReviewStatus.OK
    attempt = Attempt(
        id=new_id,
        start_ms=start_ms,
        end_ms=end_ms,
        anchor_ms=action.anchor_ms,
        outcome=outcome,
        outcome_ms=outcome_ms,
        review_status=status,
        review_reason="; ".join(reasons) if reasons else None,
        origin=Origin.MANUAL,
        manual=True,
        task_tag=task_tag,
    )
    state.attempts = sorted(
        list(state.attempts) + [attempt],
        key=lambda item: (item.start_ms, item.end_ms, item.id),
    )
    attempt = _recompute_attempt_evidence_range(state, attempt, spans, policy)
    if outcome is Outcome.ERROR and outcome_ms is not None and action.anchor_ms is not None:
        attempt = attempt.model_copy(
            update={
                "evidence_range": compute_attempt_evidence_range(
                    attempt,
                    other_attempts=[a for a in state.attempts if a.id != attempt.id],
                    included_spans=spans,
                    policy=policy,
                )
            }
        )
    described = _resynthesize_attempt(attempt, policy)
    if action.note:
        described = described.model_copy(
            update={
                "explanation": f"{action.note} {described.explanation or ''}".strip(),
            }
        )
    state.attempts = [
        described if item.id == described.id else item for item in state.attempts
    ]
    _update_recommended(state)


def _apply_update_pair(state: ReviewState, action: UpdatePairAction) -> None:
    if action.unpair:
        if action.pair_id is None:
            raise EditError("unpair requires pair_id", code="invalid_pair")
        pair = _find_pair(state, action.pair_id)
        state.pairs = [item for item in state.pairs if item.id != pair.id]
        _update_recommended(state)
        return

    existing: Pair | None = None
    if action.pair_id is not None:
        existing = _find_pair(state, action.pair_id)

    left_id = action.left if action.left is not None else (existing.left if existing else None)
    right_id = action.right if action.right is not None else (existing.right if existing else None)
    if left_id is None or right_id is None:
        raise EditError(
            "update_pair requires pair_id or both left and right attempt ids",
            code="invalid_pair",
        )
    if left_id == right_id:
        raise EditError("a pair needs two distinct attempts", code="invalid_pair")
    left = _find_attempt(state, left_id)
    right = _find_attempt(state, right_id)
    if left.review_status is ReviewStatus.IGNORED or right.review_status is ReviewStatus.IGNORED:
        raise EditError(
            "cannot pair an ignored attempt; unignore it first",
            code="attempt_ignored",
        )
    if left.anchor_ms is None or right.anchor_ms is None:
        raise EditError(
            "both attempts need an action anchor to pair",
            code="missing_anchor",
        )
    if existing is None:
        # Reuse an existing pair between the same two attempts if present.
        for candidate in state.pairs:
            if {candidate.left, candidate.right} == {left_id, right_id}:
                existing = candidate
                break
    if existing is not None:
        pair_id = existing.id
        same_sides = existing.left == left_id and existing.right == right_id
        flipped = existing.left == right_id and existing.right == left_id
        if same_sides:
            cap_left, cap_right = existing.caption_left, existing.caption_right
            evidence_lines = list(existing.match_evidence)
            similarity = existing.match_similarity
        elif flipped:
            cap_left, cap_right = existing.caption_right, existing.caption_left
            evidence_lines = list(existing.match_evidence)
            similarity = existing.match_similarity
        else:
            cap_left, cap_right = None, None
            evidence_lines = ["Manually paired by user"]
            similarity = None
    else:
        pair_id = f"pair-{left_id}-{right_id}"
        used_pair_ids = {pair.id for pair in state.pairs}
        suffix = 2
        while pair_id in used_pair_ids:
            pair_id = f"pair-{left_id}-{right_id}-{suffix}"
            suffix += 1
        cap_left, cap_right = None, None
        evidence_lines = ["Manually paired by user"]
        similarity = None

    _lo, hi = pair_offset_bounds(left, right)
    divergence = compute_divergence(left, right)
    if action.offset_ms is not None:
        if action.offset_ms < 0 or action.offset_ms > hi:
            raise EditError(
                f"offset_ms {action.offset_ms} is outside the shared range 0..{hi} ms "
                f"for attempts '{left.id}' and '{right.id}'",
                code="invalid_offset",
            )
        offset = action.offset_ms
    else:
        if divergence is not None and divergence.resolved and divergence.offset_ms <= hi:
            offset = divergence.offset_ms
        elif divergence is not None and divergence.resolved:
            offset = hi
        elif divergence is not None:
            base = existing.offset_ms if existing is not None else 0
            offset = min(max(0, base), hi)
        else:
            base = existing.offset_ms if existing is not None else 0
            offset = min(max(0, base), hi)

    confirmed = action.confirmed if action.confirmed is not None else True
    pair = pair_attempts(
        left,
        right,
        explicit=True,
        pair_id=pair_id,
        origin=Origin.MANUAL,
        confirmed=confirmed,
        offset_ms=offset,
        force_offset=True,
        allow_same_outcome=True,
        allow_unresolved=True,
        allow_task_mismatch=True,
        caption_left=cap_left,
        caption_right=cap_right,
        similarity=similarity,
        matched_frames=2,
        match_evidence=evidence_lines,
    )
    if pair is None:  # pragma: no cover - defensive
        raise EditError("could not build the requested pair", code="invalid_pair")
    if (
        action.offset_ms is None
        and divergence is not None
        and divergence.resolved
        and divergence.offset_ms > hi
    ):
        pair = pair.model_copy(
            update={
                "offset_ms": hi,
                "resolved": False,
                "difference_start_ms": None,
                "difference_end_ms": None,
                "explanation": (
                    f"{pair.explanation or ''} Offset exceeds the available shared range; "
                    "needs review."
                ).strip(),
            }
        )
    if existing is not None:
        state.pairs = [pair if item.id == existing.id else item for item in state.pairs]
    else:
        state.pairs = list(state.pairs) + [pair]
    _update_recommended(state)


# ---------------------------------------------------------------------------
# Public apply / patch API
# ---------------------------------------------------------------------------


def apply_edit(
    state: ReviewState,
    action: EditAction | Mapping[str, Any] | BaseModel,
    *,
    policy: OutcomePolicy = DEFAULT_POLICY,
    previous_state: ReviewState | None = None,
) -> ReviewState:
    """Apply one edit action to ``state`` and return a new effective state.

    ``revision``, ``edits`` and ``can_undo`` are managed by
    :func:`patch_document`; they are left unchanged here. Raises ``EditError``
    for invalid edits and ``StaleRevisionError`` never (that belongs to
    document/store patching). ``UndoAction`` requires ``previous_state`` (the
    exact state to restore); otherwise prefer :func:`patch_document`.
    """
    policy.validate()
    coerced = coerce_action(action)
    if isinstance(coerced, UndoAction):
        if previous_state is None:
            raise EditError(
                "undo requires the previous state snapshot; use patch_document",
                code="undo_requires_history",
            )
        return previous_state.model_copy(deep=True)

    new_state = state.model_copy(deep=True)
    if isinstance(coerced, UseForDemoAction):
        _apply_use_for_demo(new_state, coerced)
    elif isinstance(coerced, SaveAsEvidenceAction):
        _apply_save_as_evidence(new_state, coerced)
    elif isinstance(coerced, RemoveOutputAction):
        _apply_remove_output(new_state, coerced)
    elif isinstance(coerced, NeedsReviewAction):
        _apply_needs_review(new_state, coerced)
    elif isinstance(coerced, IgnoreAction):
        _apply_ignore(new_state, coerced)
    elif isinstance(coerced, SplitAction):
        _apply_split(new_state, coerced, policy)
    elif isinstance(coerced, MergeAction):
        _apply_merge(new_state, coerced, policy)
    elif isinstance(coerced, MoveAnchorAction):
        _apply_move_anchor(new_state, coerced, policy)
    elif isinstance(coerced, SetRangeAction):
        _apply_set_range(new_state, coerced, policy)
    elif isinstance(coerced, MarkOutcomeAction):
        _apply_mark_outcome(new_state, coerced, policy)
    elif isinstance(coerced, CreateAttemptAction):
        _apply_create_attempt(new_state, coerced, policy)
    elif isinstance(coerced, UpdatePairAction):
        _apply_update_pair(new_state, coerced)
    else:  # pragma: no cover - exhaustive over EditAction union
        raise EditError(f"unsupported edit action '{getattr(coerced, 'kind', '?')}'")
    return new_state


def summarize_action(
    action: EditAction,
    before: ReviewState | None = None,
    after: ReviewState | None = None,
) -> str:
    """Human-readable one-line summary for edit history / UI."""
    if isinstance(action, UseForDemoAction):
        return f"Use attempt {action.attempt_id} for demo"
    if isinstance(action, SaveAsEvidenceAction):
        return f"Save evidence for attempt {action.attempt_id}"
    if isinstance(action, RemoveOutputAction):
        return f"Remove output {action.output_id}"
    if isinstance(action, NeedsReviewAction):
        if action.needs_review:
            suffix = f": {action.reason}" if action.reason else ""
            return f"Mark attempt {action.attempt_id} as needs review{suffix}"
        return f"Clear needs review on attempt {action.attempt_id}"
    if isinstance(action, IgnoreAction):
        return (
            f"Ignore attempt {action.attempt_id}"
            if action.ignored
            else f"Unignore attempt {action.attempt_id}"
        )
    if isinstance(action, SplitAction):
        return f"Split attempt {action.attempt_id} at {action.at_ms} ms"
    if isinstance(action, MergeAction):
        return f"Merge attempts {action.attempt_ids[0]} and {action.attempt_ids[1]}"
    if isinstance(action, MoveAnchorAction):
        return f"Move action anchor of attempt {action.attempt_id} to {action.anchor_ms} ms"
    if isinstance(action, SetRangeAction):
        return (
            f"Set range of attempt {action.attempt_id} to "
            f"{action.start_ms}-{action.end_ms} ms"
        )
    if isinstance(action, MarkOutcomeAction):
        if action.outcome_ms is not None:
            return (
                f"Mark attempt {action.attempt_id} outcome as {action.outcome.value} "
                f"at {action.outcome_ms} ms"
            )
        return f"Mark attempt {action.attempt_id} outcome as {action.outcome.value}"
    if isinstance(action, CreateAttemptAction):
        return (
            f"Create attempt {action.start_ms}-{action.end_ms} ms "
            f"({action.outcome.value})"
        )
    if isinstance(action, UpdatePairAction):
        if action.unpair:
            return f"Unpair attempts in {action.pair_id or 'pair'}"
        if action.pair_id:
            parts = [f"Update pair {action.pair_id}"]
            if action.left is not None or action.right is not None:
                parts.append(f"to {action.left or '?'}/{action.right or '?'}")
            if action.offset_ms is not None:
                parts.append(f"offset {action.offset_ms} ms")
            return " ".join(parts)
        return f"Pair attempts {action.left} and {action.right}"
    if isinstance(action, UndoAction):
        return "Undo previous edit"
    return "Edit"  # pragma: no cover


def create_document(
    project_id: str,
    baseline: ReviewState,
    *,
    warnings: Sequence[str] = (),
    coverage: Mapping[str, Any] | None = None,
) -> ReviewDocument:
    """Create an empty-edit review document at revision 0 from a baseline."""
    baseline_copy = baseline.model_copy(deep=True)
    state = baseline_copy.model_copy(deep=True)
    state.revision = 0
    state.edits = []
    state.can_undo = False
    baseline_copy.revision = 0
    baseline_copy.edits = []
    baseline_copy.can_undo = False
    return ReviewDocument(
        project_id=project_id,
        revision=0,
        baseline=baseline_copy,
        state=state,
        edits=[],
        snapshots=[],
        warnings=list(warnings),
        coverage=dict(coverage) if coverage is not None else None,
        can_undo=False,
    )


def _next_edit_id(existing: Sequence[EditEvent], revision: int) -> str:
    used = {event.id for event in existing}
    candidate = f"edit-{revision}"
    if candidate not in used:
        return candidate
    counter = 2
    while f"edit-{revision}-{counter}" in used:
        counter += 1
    return f"edit-{revision}-{counter}"


def patch_document(
    document: ReviewDocument,
    revision: int,
    action: EditAction | Mapping[str, Any] | BaseModel,
    *,
    actor: str = "user",
    now: str | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> ReviewDocument:
    """Apply one edit with optimistic concurrency and reversible history.

    Raises ``StaleRevisionError`` when ``revision != document.revision`` and
    ``EditError`` when the action is invalid. The input document is never
    mutated. A successful call increments the revision by exactly 1, appends
    one ``EditEvent`` (including undo events), and updates ``can_undo``.
    """
    policy.validate()
    if revision != document.revision:
        raise StaleRevisionError(revision, document.revision)
    coerced = coerce_action(action)
    created_at = now or _now_iso()
    new_revision = document.revision + 1

    if isinstance(coerced, UndoAction):
        candidates = [
            event
            for event in document.edits
            if not event.undone and event.action.kind != "undo"
        ]
        if not candidates:
            raise EditError("nothing to undo", code="nothing_to_undo")
        target = candidates[-1]
        snapshot = next(
            (item for item in document.snapshots if item.edit_id == target.id), None
        )
        if snapshot is None:
            raise EditError(
                f"undo history is unavailable for edit '{target.id}'",
                code="undo_requires_history",
            )
        restored = snapshot.previous_state.model_copy(deep=True)
        new_edits = [
            event.model_copy(update={"undone": True}) if event.id == target.id else event
            for event in document.edits
        ]
        edit_id = _next_edit_id(new_edits, new_revision)
        undo_event = EditEvent(
            id=edit_id,
            revision=new_revision,
            actor=actor or "user",
            action=UndoAction(),
            summary=f"Undo: {target.summary}",
            created_at=created_at,
            undone=False,
        )
        new_edits.append(undo_event)
        can_undo = any(
            not event.undone and event.action.kind != "undo" for event in new_edits
        )
        final_state = restored.model_copy(
            update={"revision": new_revision, "edits": new_edits, "can_undo": can_undo}
        )
        new_snapshots = [
            item.model_copy(update={"undone": True})
            if item.edit_id == target.id
            else item
            for item in document.snapshots
        ]
        new_snapshots.append(
            EditSnapshot(
                edit_id=edit_id,
                revision=new_revision,
                previous_state=document.state,
                new_state=final_state,
                undone=False,
            )
        )
        return ReviewDocument(
            project_id=document.project_id,
            revision=new_revision,
            baseline=document.baseline,
            state=final_state,
            edits=new_edits,
            snapshots=new_snapshots,
            warnings=list(document.warnings),
            coverage=document.coverage,
            can_undo=can_undo,
        )

    previous_state = document.state
    new_state = apply_edit(previous_state, coerced, policy=policy)
    new_state = new_state.model_copy(update={"revision": new_revision})
    new_edits = list(document.edits)
    edit_id = _next_edit_id(new_edits, new_revision)
    event = EditEvent(
        id=edit_id,
        revision=new_revision,
        actor=actor or "user",
        action=coerced,
        summary=summarize_action(coerced, previous_state, new_state),
        created_at=created_at,
        undone=False,
    )
    new_edits.append(event)
    can_undo = any(
        not item.undone and item.action.kind != "undo" for item in new_edits
    )
    final_state = new_state.model_copy(update={"edits": new_edits, "can_undo": can_undo})
    new_snapshots = list(document.snapshots) + [
        EditSnapshot(
            edit_id=edit_id,
            revision=new_revision,
            previous_state=previous_state,
            new_state=final_state,
            undone=False,
        )
    ]
    return ReviewDocument(
        project_id=document.project_id,
        revision=new_revision,
        baseline=document.baseline,
        state=final_state,
        edits=new_edits,
        snapshots=new_snapshots,
        warnings=list(document.warnings),
        coverage=document.coverage,
        can_undo=can_undo,
    )


def patch_state(
    state: ReviewState,
    revision: int,
    action: EditAction | Mapping[str, Any] | BaseModel,
    *,
    actor: str = "user",
    now: str | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
) -> ReviewState:
    """Convenience: apply an edit without a document wrapper.

    Builds a one-step document from ``state`` so undo can restore the state
    before this call; returns the new effective state (revision + 1) with the
    edit event appended.
    """
    document = ReviewDocument(
        project_id=state.project.id,
        revision=state.revision,
        baseline=state,
        state=state,
        edits=list(state.edits),
        snapshots=[],
        can_undo=state.can_undo,
    )
    if isinstance(coerce_action(action), UndoAction):
        raise EditError(
            "patch_state has no stored history; use patch_document for undo",
            code="undo_requires_history",
        )
    patched = patch_document(document, revision, action, actor=actor, now=now, policy=policy)
    return patched.state


__all__ = [
    "EditSnapshot",
    "ReviewDocument",
    "apply_edit",
    "coerce_action",
    "compute_attempt_evidence_range",
    "create_document",
    "derive_demo_output",
    "derive_evidence_output",
    "effective_included_spans",
    "pair_offset_bounds",
    "patch_document",
    "patch_state",
    "point_in_included",
    "range_covered_by_included",
    "summarize_action",
]
