"""Assemble review baselines from observations/labels and reconcile rescans.

``derive_review(...)`` builds an immutable baseline review state: attempts
(from observations with optional hand-label overlays), confirmed pairs (from
explicit hints or local match evidence), the recommended demo and evidence
outputs, analysis/coverage metadata and warnings. It never mutates
observations and leaves manual flags false.

Canonical sample helpers read A's fixture files from
``paths.sample_data_dir()`` when present (``fixture_observations.json``,
``sample_meta.json``) and otherwise fall back to equivalent built-in data so
tests and offline replay remain deterministic. Pair ids/captions/similarity are
seeded from ``sample_meta.json``; no provider is ever called.

``reconcile_after_rescan(baseline, previous)`` applies a fresh baseline while
preserving manual decisions whose source ranges remain valid. Invalidated
manual attempts become preserved conflicts marked ``needs_review``; invalidated
manual outputs mark their attempt as a conflict and are not silently dropped.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import Field

from takefork import paths as tf_paths
from takefork.core.attempts import (
    derive_attempts,
    failure_evidence_range,
    next_attempt_id,
)
from takefork.core.edits import (
    ReviewDocument,
    _recompute_recommended_pair_id,
    _sort_evidence,
    create_document,
    derive_demo_output,
    derive_evidence_output,
    effective_included_spans,
    range_covered_by_included,
)
from takefork.core.errors import EditError
from takefork.core.models import (
    DEFAULT_ADAPTER_VERSION,
    DEFAULT_DETECTOR_PACK_VERSION,
    DEFAULT_SAMPLER_VERSION,
    DEFAULT_SCHEMA_VERSION,
    GEMINI_MODEL,
    AnalysisInfo,
    AnalysisStatus,
    Attempt,
    DetectorDef,
    Mode,
    Observation,
    Origin,
    Outcome,
    OutputSpec,
    Pair,
    ProjectSummary,
    ReviewState,
    ReviewStatus,
    TFModel,
    TimeRange,
)
from takefork.core.pairing import (
    PairMatchEvidence,
    compute_divergence,
    pair_attempts,
    propose_pairs,
)
from takefork.core.policy import DEFAULT_POLICY, POLICY_VERSION, OutcomePolicy
from takefork.core.scoring import rank_attempts


class ReviewCoverage(TFModel):
    """Coverage/count metadata attached to a derived baseline."""

    included_spans: list[TimeRange] = Field(default_factory=list)
    excluded_spans: list[TimeRange] = Field(default_factory=list)
    scanned_spans: list[TimeRange] = Field(default_factory=list)
    unscanned_spans: list[TimeRange] = Field(default_factory=list)
    skipped_intervals: list[TimeRange] = Field(default_factory=list)
    observation_count: int = 0
    attempt_count: int = 0
    confirmed_success_count: int = 0
    confirmed_error_count: int = 0
    needs_review_count: int = 0
    pair_count: int = 0
    warnings: list[str] = Field(default_factory=list)


class BaselineReview(ReviewState):
    """``ReviewState`` baseline with warnings and coverage metadata."""

    warnings: list[str] = Field(default_factory=list)
    coverage: ReviewCoverage = Field(default_factory=ReviewCoverage)


# ---------------------------------------------------------------------------
# Span helpers
# ---------------------------------------------------------------------------


def _normalize_spans(spans: Iterable[TimeRange], duration_ms: int) -> list[TimeRange]:
    cleaned: list[tuple[int, int]] = []
    for span in spans:
        start = max(0, span.start_ms)
        end = span.end_ms if duration_ms <= 0 else min(span.end_ms, duration_ms)
        if end > start:
            cleaned.append((start, end))
    cleaned.sort()
    merged: list[tuple[int, int]] = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return [TimeRange(start_ms=start, end_ms=end) for start, end in merged]


def _subtract_spans(
    base: Sequence[TimeRange], remove: Sequence[TimeRange]
) -> list[TimeRange]:
    pieces = [(span.start_ms, span.end_ms) for span in base]
    for cut in remove:
        next_pieces: list[tuple[int, int]] = []
        for start, end in pieces:
            if cut.end_ms <= start or cut.start_ms >= end:
                next_pieces.append((start, end))
                continue
            if cut.start_ms > start:
                next_pieces.append((start, cut.start_ms))
            if cut.end_ms < end:
                next_pieces.append((cut.end_ms, end))
        pieces = next_pieces
    return [TimeRange(start_ms=start, end_ms=end) for start, end in pieces if end > start]


def _complement_spans(included: Sequence[TimeRange], duration_ms: int) -> list[TimeRange]:
    if duration_ms <= 0:
        return []
    pieces = [(0, duration_ms)]
    for cut in _normalize_spans(included, duration_ms):
        next_pieces: list[tuple[int, int]] = []
        for start, end in pieces:
            if cut.end_ms <= start or cut.start_ms >= end:
                next_pieces.append((start, end))
                continue
            if cut.start_ms > start:
                next_pieces.append((start, cut.start_ms))
            if cut.end_ms < end:
                next_pieces.append((cut.end_ms, end))
        pieces = next_pieces
    return [TimeRange(start_ms=start, end_ms=end) for start, end in pieces if end > start]


def _intersect_spans(spans: Sequence[TimeRange], included: Sequence[TimeRange]) -> list[TimeRange]:
    result: list[TimeRange] = []
    for span in spans:
        for inc in included:
            start = max(span.start_ms, inc.start_ms)
            end = min(span.end_ms, inc.end_ms)
            if end > start:
                result.append(TimeRange(start_ms=start, end_ms=end))
    result.sort(key=lambda item: (item.start_ms, item.end_ms))
    merged: list[TimeRange] = []
    for span in result:
        if merged and span.start_ms <= merged[-1].end_ms:
            if span.end_ms > merged[-1].end_ms:
                merged[-1] = TimeRange(start_ms=merged[-1].start_ms, end_ms=span.end_ms)
        else:
            merged.append(span)
    return merged


# ---------------------------------------------------------------------------
# Canonical sample data
# ---------------------------------------------------------------------------


def _fallback_fixture_observations() -> list[dict[str, Any]]:
    """Deterministic 4 Hz hand-labeled observations if A's fixture is absent."""
    run_id = "sample-fixture"
    rows: list[tuple[str, int, float]] = [
        ("task_start", 0, 0.98),
        ("task_start", 250, 0.97),
        ("action", 8000, 0.97),
        ("action", 8250, 0.98),
        ("waiting", 8500, 0.90),
        ("waiting", 9000, 0.90),
        ("error", 10000, 0.97),
        ("error", 10250, 0.98),
        ("reset", 14000, 0.95),
        ("reset", 14250, 0.96),
        ("task_start", 18000, 0.97),
        ("task_start", 18250, 0.97),
        ("action", 26000, 0.96),
        ("action", 26250, 0.97),
        ("waiting", 27000, 0.90),
        ("success", 28000, 0.97),
        ("success", 28250, 0.98),
        ("clear", 28500, 0.90),
        ("clear", 30500, 0.93),
        ("error", 6000, 0.10),
        ("success", 22000, 0.20),
    ]
    return [
        {
            "id": f"obs-{index:04d}",
            "run_id": run_id,
            "pts_ms": pts,
            "question_id": question_id,
            "probability": probability,
            "confidence": probability,
            "origin": Origin.SAMPLE_HAND_LABELED.value,
        }
        for index, (question_id, pts, probability) in enumerate(rows, start=1)
    ]


def canonical_sample_observations() -> list[Observation]:
    """Load A's fixture observations, falling back to equivalent built-in data."""
    path = tf_paths.sample_data_dir() / "fixture_observations.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            rows = data.get("observations") if isinstance(data, dict) else None
            if isinstance(rows, list) and rows:
                return [Observation.model_validate(row) for row in rows]
        except (OSError, ValueError, TypeError):
            pass
    return [Observation.model_validate(row) for row in _fallback_fixture_observations()]


def _fallback_sample_meta() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "origin": "sample_hand_labeled",
        "project_title": "Staged waitlist retry",
        "task": "Join the waitlist",
        "success_cue": "A confirmation says I joined",
        "pair": {
            "id": "pair-a-b",
            "left": "a",
            "right": "b",
            "offset_ms": 2000,
            "caption_left": "Couldn't join",
            "caption_right": "You're on the list.",
            "match_similarity": 0.96,
            "match_evidence": [
                "Both attempts show the same waitlist form and press the same 'Join the waitlist' button after typing demo@example.test (hand-labeled).",
                "Action anchors 8000 ms and 26000 ms differ by 18000 ms, matching the 18000 ms attempt-start spacing plus the shared 2000 ms offset.",
                "At shared +2000 ms, attempt A shows the error at 10000 ms and attempt B shows the success at 28000 ms.",
                "Hand-labeled fixture values for offline replay; no model was called.",
            ],
            "confirmed": True,
        },
        "attempts": {
            "a": {
                "evidence_label": "Couldn't join. Try again.",
                "explanation": (
                    'Attempt A enters demo@example.test, presses Join at about 8 s, shows a '
                    "pending progress indicator, then clearly displays \"Couldn't join. Try "
                    'again.\" at about 9.2 s. The form is reset at about 13.7 s.'
                ),
                "uncertainty": (
                    "Low: staged take with hand-labeled timings. The capture script logged the "
                    "Join click at 8043.5 ms; the error panel is measured on screen from 9233 ms "
                    "in the final video, 767 ms before the hand-labeled 10000 ms sample. "
                    "Screen-only footage cannot establish a backend cause."
                ),
            },
            "b": {
                "evidence_label": "You're on the list.",
                "explanation": (
                    "Attempt B repeats the same form entry from 18 s, presses Join at about 26 s, "
                    'shows the pending progress indicator, then clearly displays "You\'re on the '
                    'list." at about 27.2 s.'
                ),
                "uncertainty": (
                    "Low: staged take with hand-labeled timings. The capture script logged the "
                    "Join click at 26042.6 ms; the success panel is measured on screen from 27233 "
                    "ms in the final video, 767 ms before the hand-labeled 28000 ms sample."
                ),
            },
        },
    }


def canonical_sample_meta() -> dict[str, Any]:
    """Read ``sample_meta.json`` (pair/captions/labels) with a built-in fallback."""
    path = tf_paths.sample_data_dir() / "sample_meta.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return _fallback_sample_meta()


def canonical_sample_attempt_hints() -> dict[str, dict[str, Any]]:
    meta = canonical_sample_meta()
    attempts = meta.get("attempts")
    return dict(attempts) if isinstance(attempts, dict) else {}


def canonical_sample_pair_hints() -> list[dict[str, Any]]:
    meta = canonical_sample_meta()
    pair = meta.get("pair")
    return [dict(pair)] if isinstance(pair, dict) else []


def canonical_sample_baseline(
    project: ProjectSummary,
    *,
    included_spans: Sequence[TimeRange] | None = None,
    observations: Sequence[Observation | Mapping[str, Any]] | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
    **extra: Any,
) -> BaselineReview:
    """Derive the canonical sample baseline (hand-labeled, no provider calls)."""
    meta = canonical_sample_meta()
    duration = project.duration_ms if project.duration_ms > 0 else 36000
    if project.duration_ms != duration:
        project = project.model_copy(update={"duration_ms": duration})
    spans = list(included_spans) if included_spans is not None else [TimeRange(start_ms=0, end_ms=duration)]
    attempt_hints: list[dict[str, Any]] = []
    for attempt_id, overlay in canonical_sample_attempt_hints().items():
        if isinstance(overlay, dict):
            attempt_hints.append({"id": attempt_id, **overlay})
    return derive_review(
        project=project,
        observations=canonical_sample_observations() if observations is None else observations,
        included_spans=spans,
        task=extra.pop("task", meta.get("task") or getattr(project, "task", "") or ""),
        success_cue=extra.pop(
            "success_cue", meta.get("success_cue") or getattr(project, "success_cue", "") or ""
        ),
        task_tag=extra.pop("task_tag", None),
        origin=Origin.SAMPLE_HAND_LABELED,
        mode=Mode.SAMPLE,
        attempt_hints=extra.pop("attempt_hints", attempt_hints),
        pair_hints=extra.pop("pair_hints", canonical_sample_pair_hints()),
        analysis_status=extra.pop("analysis_status", AnalysisStatus.COMPLETE),
        policy=policy,
        **extra,
    )


# ---------------------------------------------------------------------------
# Attempt / pair hints
# ---------------------------------------------------------------------------


def _hint_data_and_fields(hint: Any) -> tuple[dict[str, Any], set[str]]:
    if isinstance(hint, Attempt):
        return hint.model_dump(mode="python"), set(hint.model_fields_set)
    if isinstance(hint, dict):
        return dict(hint), set(hint.keys())
    if isinstance(hint, Mapping):
        return dict(hint), set(hint.keys())
    raise EditError("attempt hint must be an Attempt or mapping", code="invalid_attempt_hint")


def _apply_attempt_hints(
    attempts: Sequence[Attempt],
    hints: Sequence[Attempt | Mapping[str, Any]] | None,
    *,
    origin: Origin,
    task_tag: str | None,
    spans: Sequence[TimeRange],
    policy: OutcomePolicy,
) -> tuple[list[Attempt], list[str]]:
    if not hints:
        return list(attempts), []
    warnings: list[str] = []
    by_id: dict[str, Attempt] = {attempt.id: attempt for attempt in attempts}
    order: list[str] = [attempt.id for attempt in attempts]
    used_ids = set(by_id)
    for hint in hints:
        data, provided = _hint_data_and_fields(hint)
        hint_id = data.get("id")
        if hint_id is not None and hint_id in by_id:
            current = by_id[hint_id]
            merged = current.model_dump(mode="python")
            geometry_changed = any(
                key in provided
                for key in ("start_ms", "end_ms", "anchor_ms", "outcome", "outcome_ms")
            )
            if geometry_changed and "evidence_range" not in provided:
                merged["evidence_range"] = None
            for key in (
                "start_ms",
                "end_ms",
                "anchor_ms",
                "outcome",
                "outcome_ms",
                "task_tag",
                "evidence_label",
                "explanation",
                "uncertainty",
                "evidence_range",
                "review_status",
                "review_reason",
            ):
                if key in provided and data.get(key) is not None:
                    merged[key] = data[key]
            if "origin" in provided and data.get("origin") is not None:
                merged["origin"] = data["origin"]
            if "manual" in provided:
                merged["manual"] = bool(data["manual"])
            try:
                updated = Attempt.model_validate(merged)
            except Exception as exc:
                raise EditError(
                    f"invalid attempt hint for '{hint_id}': {exc}",
                    code="invalid_attempt_hint",
                ) from exc
            by_id[hint_id] = updated
            continue
        # New attempt from a full hand-label hint.
        if "start_ms" not in data or "end_ms" not in data:
            warnings.append(
                f"attempt hint '{hint_id}' did not match a derived attempt and has no "
                "start/end range; skipped"
            )
            continue
        new_id = str(hint_id) if hint_id is not None else next_attempt_id(used_ids)
        if new_id in used_ids:
            raise EditError(
                f"duplicate attempt hint id '{new_id}'", code="invalid_attempt_hint"
            )
        payload: dict[str, Any] = {
            "id": new_id,
            "start_ms": data["start_ms"],
            "end_ms": data["end_ms"],
            "anchor_ms": data.get("anchor_ms"),
            "outcome": data.get("outcome", Outcome.UNKNOWN.value),
            "outcome_ms": data.get("outcome_ms"),
            "review_status": data.get("review_status", ReviewStatus.OK.value),
            "review_reason": data.get("review_reason"),
            "origin": data.get("origin", origin.value),
            "manual": bool(data.get("manual", False)),
            "task_tag": data.get("task_tag", task_tag),
            "evidence_label": data.get("evidence_label"),
            "explanation": data.get("explanation"),
            "uncertainty": data.get("uncertainty"),
            "evidence_range": data.get("evidence_range"),
            "rank": data.get("rank"),
            "rank_score": data.get("rank_score"),
            "recommended": data.get("recommended", False),
            "evidence_observation_ids": data.get("evidence_observation_ids", []),
        }
        try:
            new_attempt = Attempt.model_validate(payload)
        except Exception as exc:
            raise EditError(
                f"invalid attempt hint '{new_id}': {exc}", code="invalid_attempt_hint"
            ) from exc
        by_id[new_id] = new_attempt
        order.append(new_id)
        used_ids.add(new_id)

    merged_attempts = [by_id[oid] for oid in order if oid in by_id]
    merged_attempts.sort(key=lambda item: (item.start_ms, item.end_ms, item.id))

    # Fill evidence ranges derived from labels where absent.
    fixed: list[Attempt] = []
    for attempt in merged_attempts:
        update: dict[str, Any] = {}
        if (
            attempt.outcome is Outcome.ERROR
            and attempt.evidence_range is None
            and attempt.anchor_ms is not None
            and attempt.outcome_ms is not None
        ):
            others = [item for item in merged_attempts if item.id != attempt.id]
            ev_range = failure_evidence_range(
                attempt, other_attempts=others, included_spans=spans, policy=policy
            )
            if ev_range is not None:
                update["evidence_range"] = ev_range
        fixed.append(attempt.model_copy(update=update) if update else attempt)
    return fixed, warnings


def _hint_pair_dict(hint: Pair | Mapping[str, Any]) -> tuple[dict[str, Any], set[str]]:
    if isinstance(hint, Pair):
        return hint.model_dump(mode="python"), set(hint.model_fields_set)
    if isinstance(hint, Mapping):
        return dict(hint), set(hint.keys())
    raise EditError("pair hint must be a Pair or mapping", code="invalid_pair_hint")


def _build_hint_pairs(
    hints: Sequence[Pair | Mapping[str, Any]],
    by_id: Mapping[str, Attempt],
    *,
    origin: Origin,
    policy: OutcomePolicy,
    warnings: list[str],
) -> list[Pair]:
    pairs: list[Pair] = []
    for hint in hints:
        data, provided = _hint_pair_dict(hint)
        left_id = data.get("left")
        right_id = data.get("right")
        if not left_id or not right_id:
            raise EditError("pair hint requires left and right attempts", code="invalid_pair_hint")
        left = by_id.get(left_id)
        right = by_id.get(right_id)
        if left is None or right is None:
            warnings.append(
                f"pair hint references missing attempt(s) {left_id!r}/{right_id!r}; skipped"
            )
            continue
        pair_id = data.get("id") or data.get("pair_id") or f"pair-{left_id}-{right_id}"
        confirmed = data.get("confirmed", True)
        if confirmed is None:
            confirmed = True
        hint_origin = data.get("origin")
        pair_origin = Origin(hint_origin) if hint_origin else origin
        similarity = data.get("match_similarity")
        matched_frames = data.get("matched_frames", 2) or 2
        offset = data.get("offset_ms") if "offset_ms" in provided else data.get("offset_ms")
        caption_left = data.get("caption_left")
        caption_right = data.get("caption_right")
        evidence_lines = list(data.get("match_evidence") or [])
        explanation = data.get("explanation") if "explanation" in provided else None
        evidence = PairMatchEvidence(
            left_id=left_id,
            right_id=right_id,
            similarity=similarity,
            matched_frames=int(matched_frames),
            explicit=True,
            evidence=evidence_lines,
            caption_left=caption_left,
            caption_right=caption_right,
        )
        pair = pair_attempts(
            left,
            right,
            evidence=evidence,
            explicit=True,
            policy=policy,
            offset_ms=offset,
            force_offset=False,
            pair_id=str(pair_id),
            origin=pair_origin,
            confirmed=bool(confirmed),
            caption_left=caption_left,
            caption_right=caption_right,
            similarity=similarity,
            matched_frames=int(matched_frames),
            match_evidence=evidence_lines if evidence_lines else None,
            allow_unresolved=True,
            explanation=explanation,
        )
        if pair is None:
            warnings.append(
                f"pair hint '{pair_id}' rejected: same confirmed outcome, missing anchor, "
                "mismatched task tag or conflicting context"
            )
            continue
        if "resolved" in provided and data.get("resolved") is False:
            pair = pair.model_copy(
                update={
                    "resolved": False,
                    "difference_start_ms": None,
                    "difference_end_ms": None,
                }
            )
        pairs.append(pair)
    return pairs


def _pair_key(pair: Pair) -> frozenset[str]:
    return frozenset((pair.left, pair.right))


# ---------------------------------------------------------------------------
# derive_review
# ---------------------------------------------------------------------------


def derive_review(
    *,
    project: ProjectSummary,
    observations: Sequence[Observation | Mapping[str, Any]] | None = None,
    included_spans: Sequence[TimeRange] | None = None,
    excluded_spans: Sequence[TimeRange] | None = None,
    unscanned_spans: Sequence[TimeRange] = (),
    skipped_intervals: Sequence[TimeRange] = (),
    run_id: str | None = None,
    task: str | None = None,
    success_cue: str | None = None,
    task_tag: str | None = None,
    task_tag_spans: Sequence[tuple[TimeRange, str]] = (),
    origin: Origin | str | None = None,
    mode: Mode | str | None = None,
    detectors: Sequence[DetectorDef] | None = None,
    attempt_hints: Sequence[Attempt | Mapping[str, Any]] | None = None,
    pair_hints: Sequence[Pair | Mapping[str, Any]] | None = None,
    match_evidence: Sequence[PairMatchEvidence | Mapping[str, Any]] = (),
    demo_attempt_id: str | None = None,
    activity: Sequence[TimeRange] | Mapping[str, Sequence[TimeRange]] | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
    analysis: AnalysisInfo | None = None,
    analysis_status: AnalysisStatus | str | None = None,
    duration_ms: int | None = None,
    source_url: str | None = None,
    thumbnail_url: str | None = None,
    title: str | None = None,
    user_confirmed_pts: Mapping[str, Iterable[int]] | None = None,
) -> BaselineReview:
    """Derive a baseline ``ReviewState`` (with warnings/coverage) from inputs.

    Inputs
    ------
    project
        Project summary (id, title, duration, mode). The duration is inferred
        from included spans/observations if missing.
    observations
        Stored ``Observation`` rows for one run. Excluded-span rows are ignored.
        May be empty when explicit ``attempt_hints`` supply hand labels.
    included_spans / excluded_spans
        Authoritative included half-open spans. ``None`` means the whole
        source ``[0, duration_ms)``; explicit ``[]`` means nothing is included.
        Excluded spans default to the complement of included spans.
    origin / mode
        Baseline origin (``sample_hand_labeled`` or ``live_gemini``). Inferred
        from mode/project/observations when omitted.
    attempt_hints
        Optional hand-label overlay/override list. A hint matching a derived
        attempt id overlays only provided fields (e.g. evidence_label,
        explanation, uncertainty or range/anchor/outcome); a new hint with an
        unmatched id needs ``start_ms`` and ``end_ms``. Manual flags stay
        false unless explicitly provided.
    pair_hints
        Explicit pair hints (canonical sample pulls ``pair-a-b`` and captions
        from ``sample_meta.json``). Hints are validated through
        ``pair_attempts``; equal confirmed terminal outcomes yield no pair.
    match_evidence
        Optional local pHash/model match evidence used by ``propose_pairs``
        when no explicit hint covers those attempts. Without it, no pair is
        invented.
    activity
        Optional explicit activity spans used for idle-fraction scoring.
    """
    policy.validate()
    obs = [
        item if isinstance(item, Observation) else Observation.model_validate(item)
        for item in (observations or [])
    ]
    dur = duration_ms if duration_ms is not None else project.duration_ms
    if dur <= 0:
        candidates = [span.end_ms for span in (included_spans or [])]
        candidates += [item.pts_ms + 1 for item in obs]
        dur = max(candidates) if candidates else 0
    if dur < 0:
        raise ValueError("duration_ms must be non-negative")

    if included_spans is None:
        spans = [TimeRange(start_ms=0, end_ms=dur)] if dur > 0 else []
    else:
        spans = _normalize_spans(included_spans, dur)
    if excluded_spans is None:
        excluded = _complement_spans(spans, dur)
    else:
        excluded = _normalize_spans(excluded_spans, dur)
    unscanned = _intersect_spans(spans, _normalize_spans(unscanned_spans, dur))
    skipped = _intersect_spans(spans, _normalize_spans(skipped_intervals, dur))

    if origin is None:
        proj_mode = Mode(mode) if mode is not None else project.mode
        if proj_mode is Mode.SAMPLE or project.mode is Mode.SAMPLE or obs and all(item.origin is Origin.SAMPLE_HAND_LABELED for item in obs):
            resolved_origin = Origin.SAMPLE_HAND_LABELED
        else:
            resolved_origin = Origin.LIVE_GEMINI
    else:
        resolved_origin = origin if isinstance(origin, Origin) else Origin(origin)
    resolved_mode = (
        project.mode
        if mode is None
        else (mode if isinstance(mode, Mode) else Mode(mode))
    )

    resolved_task = task if task is not None else (getattr(project, "task", "") or "")
    resolved_task_tag = task_tag if task_tag is not None else (resolved_task.strip().lower() or None)
    project_base = {
        name: getattr(project, name)
        for name in ProjectSummary.model_fields
        if hasattr(project, name)
    }
    project_copy = ProjectSummary.model_validate(
        {
            **project_base,
            "duration_ms": dur,
            "title": title if title is not None else project.title,
        }
    )

    warnings: list[str] = []
    derivation = derive_attempts(
        obs,
        duration_ms=dur,
        included_spans=spans,
        task_tag=resolved_task_tag,
        task_tag_spans=task_tag_spans,
        origin=resolved_origin,
        policy=policy,
        user_confirmed_pts=user_confirmed_pts,
    )
    warnings.extend(derivation.warnings)
    attempts, hint_warnings = _apply_attempt_hints(
        derivation.attempts,
        attempt_hints,
        origin=resolved_origin,
        task_tag=resolved_task_tag,
        spans=spans,
        policy=policy,
    )
    warnings.extend(hint_warnings)

    ranking = rank_attempts(attempts, obs, policy=policy, activity=activity)
    attempts = ranking.attempts
    warnings.extend(ranking.warnings)
    recommended_id = ranking.recommended_id
    by_id = {attempt.id: attempt for attempt in attempts}

    pairs: list[Pair] = []
    if pair_hints:
        pairs.extend(
            _build_hint_pairs(
                pair_hints, by_id, origin=resolved_origin, policy=policy, warnings=warnings
            )
        )
    if match_evidence:
        proposal = propose_pairs(
            attempts, match_evidence, policy=policy, origin=resolved_origin
        )
        existing_ids = {pair.id for pair in pairs}
        existing_keys = {_pair_key(pair) for pair in pairs}
        for pair in proposal.pairs:
            if _pair_key(pair) in existing_keys:
                continue
            candidate = pair
            if candidate.id in existing_ids:
                candidate = candidate.model_copy(update={"id": f"{candidate.id}-2"})
            pairs.append(candidate)
            existing_ids.add(candidate.id)
            existing_keys.add(_pair_key(candidate))
        for suggestion in proposal.suggestions:
            warnings.append(
                "ambiguous pair suggestion (not auto-paired): "
                f"{suggestion.left}/{suggestion.right}: {suggestion.explanation}"
            )
    recommended_pair_id = _recompute_recommended_pair_id(pairs, attempts)

    output_spans = spans if spans else ([TimeRange(start_ms=0, end_ms=dur)] if dur > 0 else [])
    demo: OutputSpec | None = None
    demo_target = demo_attempt_id if demo_attempt_id is not None else recommended_id
    if demo_target is not None and demo_target in by_id:
        target = by_id[demo_target]
        if target.review_status is not ReviewStatus.IGNORED:
            try:
                demo = derive_demo_output(
                    target, spans=output_spans, origin=resolved_origin
                )
            except EditError as exc:
                warnings.append(f"could not derive demo output: {exc}")

    evidence: list[OutputSpec] = []
    for attempt in attempts:
        if (
            attempt.outcome is not Outcome.ERROR
            or attempt.review_status is not ReviewStatus.OK
            or attempt.anchor_ms is None
            or attempt.outcome_ms is None
        ):
            continue
        if attempt.evidence_range is None:
            ev_range = failure_evidence_range(
                attempt,
                other_attempts=attempts,
                included_spans=output_spans,
                policy=policy,
            )
            if ev_range is not None:
                attempts = [
                    attempt.model_copy(update={"evidence_range": ev_range})
                    if item.id == attempt.id
                    else item
                    for item in attempts
                ]
                by_id[attempt.id] = next(item for item in attempts if item.id == attempt.id)
                attempt = by_id[attempt.id]
        if attempt.evidence_range is None:
            warnings.append(
                f"attempt {attempt.id}: no valid failure evidence range after clamping"
            )
            continue
        try:
            output = derive_evidence_output(
                attempt,
                other_attempts=attempts,
                spans=output_spans,
                origin=resolved_origin,
                policy=policy,
                all_evidence=evidence,
            )
        except EditError as exc:
            warnings.append(f"attempt {attempt.id}: could not derive evidence output: {exc}")
            continue
        evidence.append(output)
    evidence = _sort_evidence(evidence, attempts)

    successes = [item for item in attempts if item.outcome is Outcome.SUCCESS]
    failures = [item for item in attempts if item.outcome is Outcome.ERROR]
    if not attempts:
        warnings.append("No attempts detected in the selected footage.")
    else:
        if not successes:
            warnings.append("No confirmed complete success found; no demo was auto-selected.")
        elif demo is None:
            warnings.append("Success candidates need review; no demo was auto-selected.")
        if not failures:
            warnings.append("No confirmed failed take found in the analysed footage.")
        elif not evidence:
            warnings.append("Failed take(s) need review; no evidence clip was auto-selected.")

    scanned = _subtract_spans(spans, _normalize_spans(list(unscanned) + list(skipped), dur))
    obs_run_id = run_id or next((item.run_id for item in obs if item.run_id), None)
    if analysis is not None:
        analysis_info = analysis
        if analysis_info.run_id is None and obs_run_id is not None:
            analysis_info = analysis_info.model_copy(update={"run_id": obs_run_id})
    else:
        if analysis_status is not None:
            status = (
                analysis_status
                if isinstance(analysis_status, AnalysisStatus)
                else AnalysisStatus(analysis_status)
            )
        elif obs or attempt_hints or pair_hints:
            status = AnalysisStatus.COMPLETE
        else:
            status = AnalysisStatus.NOT_STARTED
        summary = (
            f"{len(attempts)} attempt(s), {len(pairs)} pair(s), "
            f"demo {'selected' if demo else 'none'}, evidence {len(evidence)}."
        )
        analysis_info = AnalysisInfo(
            run_id=obs_run_id,
            status=status,
            model=GEMINI_MODEL if resolved_origin is Origin.LIVE_GEMINI else None,
            adapter_version=(
                DEFAULT_ADAPTER_VERSION if resolved_origin is Origin.LIVE_GEMINI else None
            ),
            sampler_version=DEFAULT_SAMPLER_VERSION if obs else None,
            policy_version=POLICY_VERSION,
            detector_pack_version=DEFAULT_DETECTOR_PACK_VERSION,
            usage=None,
            scanned_spans=scanned,
            unscanned_spans=unscanned,
            skipped_intervals=skipped,
            error=None,
            summary=summary,
        )

    deduped_warnings = list(dict.fromkeys(warnings))
    coverage = ReviewCoverage(
        included_spans=list(spans),
        excluded_spans=list(excluded),
        scanned_spans=scanned,
        unscanned_spans=list(unscanned),
        skipped_intervals=list(skipped),
        observation_count=len(obs),
        attempt_count=len(attempts),
        confirmed_success_count=len(successes),
        confirmed_error_count=len(failures),
        needs_review_count=sum(
            1 for item in attempts if item.review_status is ReviewStatus.NEEDS_REVIEW
        ),
        pair_count=len(pairs),
        warnings=deduped_warnings,
    )
    resolved_source_url = source_url or f"/v1/projects/{project.id}/source"
    resolved_thumb = (
        thumbnail_url if thumbnail_url is not None else f"/v1/projects/{project.id}/thumbnail"
    )
    state_payload = {
        "schema_version": DEFAULT_SCHEMA_VERSION,
        "project": project_copy.model_dump(mode="python"),
        "origin": resolved_origin.value,
        "revision": 0,
        "mode": resolved_mode.value,
        "analysis": analysis_info.model_dump(mode="python"),
        "included_spans": [span.model_dump(mode="python") for span in spans],
        "excluded_spans": [span.model_dump(mode="python") for span in excluded],
        "unscanned_spans": [span.model_dump(mode="python") for span in unscanned],
        "attempts": [item.model_dump(mode="python") for item in attempts],
        "pairs": [item.model_dump(mode="python") for item in pairs],
        "recommended_pair_id": recommended_pair_id,
        "demo": demo.model_dump(mode="python") if demo is not None else None,
        "evidence": [item.model_dump(mode="python") for item in evidence],
        "edits": [],
        "can_undo": False,
        "exports": [],
        "source_url": resolved_source_url,
        "thumbnail_url": resolved_thumb,
        "warnings": deduped_warnings,
        "coverage": coverage.model_dump(mode="python"),
    }
    return BaselineReview.model_validate(state_payload)


def baseline_document(
    baseline: ReviewState | BaselineReview,
    *,
    project_id: str | None = None,
) -> ReviewDocument:
    """Create a revision-0 ``ReviewDocument`` from a derived baseline."""
    warnings = list(getattr(baseline, "warnings", []) or [])
    coverage_obj = getattr(baseline, "coverage", None)
    coverage = (
        coverage_obj.model_dump(mode="json")
        if isinstance(coverage_obj, TFModel)
        else (dict(coverage_obj) if isinstance(coverage_obj, Mapping) else None)
    )
    pid = project_id or baseline.project.id
    return create_document(pid, baseline, warnings=warnings, coverage=coverage)


def document_from_review_state(
    state: ReviewState,
    *,
    baseline: ReviewState | None = None,
    project_id: str | None = None,
) -> ReviewDocument:
    """Wrap an existing ``ReviewState`` (e.g. loaded from storage) as a document."""
    return create_document(
        project_id or state.project.id,
        baseline if baseline is not None else state,
        warnings=list(getattr(state, "warnings", []) or []),
        coverage=None,
    ).model_copy(update={"state": state, "revision": state.revision})


# ---------------------------------------------------------------------------
# Rescan reconciliation
# ---------------------------------------------------------------------------


def _range_valid_for_reconcile(
    spans: Sequence[TimeRange], duration_ms: int, start_ms: int, end_ms: int
) -> bool:
    if start_ms < 0 or end_ms <= start_ms:
        return False
    if duration_ms > 0 and end_ms > duration_ms:
        return False
    if not spans:
        return False
    return range_covered_by_included(start_ms, end_ms, spans)


def reconcile_after_rescan(
    baseline: ReviewState,
    previous: ReviewDocument | ReviewState,
    *,
    policy: OutcomePolicy = DEFAULT_POLICY,
    now: str | None = None,
) -> ReviewDocument:
    """Reconcile a fresh baseline with previously manual review decisions.

    * Manual attempts whose source ranges remain valid survive (they replace
      same-id/new-baseline attempts they contain).
    * Invalidated manual attempts are preserved as ``needs_review`` conflicts
      with an explanatory reason.
    * Manual demo/evidence outputs survive when their attempt and range remain
      valid; invalidated ones become preserved attempt conflicts (the attempt
      is marked needs_review) and are dropped from exportable outputs.
    * Manual pairs survive and are recomputed; removed pairs stay removed;
      pairs touching invalidated attempts become unresolved conflicts.
    * Pairs/outputs whose attempt no longer exists are dropped with a warning.
    * The revision increments by one, snapshots are cleared and ``can_undo``
      is false because the baseline changed; edit history is retained.
    """
    policy.validate()
    new_baseline = baseline.model_copy(deep=True)
    new_baseline.revision = 0
    new_baseline.edits = []
    new_baseline.can_undo = False

    if isinstance(previous, ReviewDocument):
        prev_doc = previous
    else:
        prev_state = previous
        prev_doc = ReviewDocument(
            project_id=prev_state.project.id,
            revision=prev_state.revision,
            baseline=prev_state,
            state=prev_state,
            edits=list(prev_state.edits),
            snapshots=[],
            warnings=[],
            coverage=None,
            can_undo=prev_state.can_undo,
        )
    prev_state = prev_doc.state
    prev_baseline = prev_doc.baseline
    spans = effective_included_spans(new_baseline)
    duration = new_baseline.project.duration_ms
    if duration <= 0 and spans:
        duration = max(span.end_ms for span in spans)

    warnings: list[str] = list(getattr(baseline, "warnings", []) or [])
    changed = False
    conflicts: set[str] = set()

    def warn(message: str) -> None:
        if message not in warnings:
            warnings.append(message)

    manual_attempts = [
        attempt.model_copy(deep=True) for attempt in prev_state.attempts if attempt.manual
    ]
    manual_ids = {attempt.id for attempt in manual_attempts}
    attempts_final: list[Attempt] = []

    def conflictify(attempt_id: str, reason: str) -> None:
        nonlocal changed
        changed = True
        conflicts.add(attempt_id)
        warn(f"preserved conflict after rescan for attempt '{attempt_id}': {reason}")
        for index, attempt in enumerate(attempts_final):
            if attempt.id == attempt_id:
                existing_reason = attempt.review_reason or ""
                new_reason = f"Conflict after rescan: {reason}"
                if new_reason not in existing_reason:
                    combined = (
                        f"{existing_reason}; {new_reason}" if existing_reason else new_reason
                    )
                else:
                    combined = existing_reason
                attempts_final[index] = attempt.model_copy(
                    update={
                        "review_status": ReviewStatus.NEEDS_REVIEW,
                        "review_reason": combined,
                        "recommended": False,
                        "rank": None,
                        "rank_score": None,
                        "manual": True,
                    }
                )
                break

    for manual in manual_attempts:
        if _range_valid_for_reconcile(spans, duration, manual.start_ms, manual.end_ms):
            attempts_final.append(manual)
        else:
            conflict = manual.model_copy(
                update={
                    "review_status": ReviewStatus.NEEDS_REVIEW,
                    "review_reason": "Conflict after rescan: manual source range is no longer valid",
                    "recommended": False,
                    "rank": None,
                    "rank_score": None,
                }
            )
            conflicts.add(conflict.id)
            changed = True
            warn(
                f"preserved conflict after rescan for attempt '{conflict.id}': "
                "manual source range is no longer valid"
            )
            attempts_final.append(conflict)

    valid_manual_attempts = [a for a in attempts_final if a.id not in conflicts]
    for base_attempt in new_baseline.attempts:
        if base_attempt.id in manual_ids:
            changed = True
            continue
        covered = any(
            manual.start_ms <= base_attempt.start_ms
            and base_attempt.end_ms <= manual.end_ms
            for manual in valid_manual_attempts
            if manual.review_status is not ReviewStatus.IGNORED
        )
        if covered:
            changed = True
            continue
        attempts_final.append(base_attempt.model_copy(deep=True))

    attempts_final.sort(key=lambda item: (item.start_ms, item.end_ms, item.id))
    by_id_final = {attempt.id: attempt for attempt in attempts_final}

    # ---- pairs ---------------------------------------------------------
    manual_pairs = [
        pair.model_copy(deep=True) for pair in prev_state.pairs if pair.origin is Origin.MANUAL
    ]
    manual_pair_ids = {pair.id for pair in manual_pairs}
    manual_pair_keys = {_pair_key(pair) for pair in manual_pairs}
    prev_base_pairs = {pair.id: pair for pair in prev_baseline.pairs}
    prev_state_pairs = {pair.id: pair for pair in prev_state.pairs}
    removed_pair_ids = set(prev_base_pairs) - set(prev_state_pairs)
    removed_pair_keys = {
        _pair_key(prev_base_pairs[pid])
        for pid in removed_pair_ids
        if pid in prev_base_pairs
    }
    pairs_final: list[Pair] = []

    for pair in manual_pairs:
        left = by_id_final.get(pair.left)
        right = by_id_final.get(pair.right)
        if left is None or right is None:
            changed = True
            warn(
                f"preserved conflict: manual pair '{pair.id}' references missing attempt(s) "
                f"{pair.left}/{pair.right}"
            )
            continue
        if (
            left.id in conflicts
            or right.id in conflicts
            or left.review_status is ReviewStatus.IGNORED
            or right.review_status is ReviewStatus.IGNORED
            or left.anchor_ms is None
            or right.anchor_ms is None
            or left.task_tag != right.task_tag
        ):
            changed = True
            pairs_final.append(
                pair.model_copy(
                    update={
                        "resolved": False,
                        "difference_start_ms": None,
                        "difference_end_ms": None,
                        "confirmed": False,
                        "explanation": (
                            "Conflict after rescan: pair references an invalidated or "
                            f"incompatible attempt. {pair.explanation or ''}"
                        ).strip(),
                    }
                )
            )
            continue
        divergence = compute_divergence(left, right)
        hi = max(
            0,
            min(
                left.end_ms - (left.anchor_ms or 0),
                right.end_ms - (right.anchor_ms or 0),
            ),
        )
        if divergence is None:
            updated = pair.model_copy(
                update={
                    "offset_ms": min(max(0, pair.offset_ms), hi),
                    "resolved": False,
                    "difference_start_ms": None,
                    "difference_end_ms": None,
                }
            )
        elif divergence.offset_ms > hi:
            updated = pair.model_copy(
                update={
                    "offset_ms": hi,
                    "resolved": False,
                    "difference_start_ms": None,
                    "difference_end_ms": None,
                }
            )
        else:
            updated = pair.model_copy(
                update={
                    "offset_ms": divergence.offset_ms,
                    "difference_start_ms": (
                        divergence.difference_start_ms if divergence.resolved else None
                    ),
                    "difference_end_ms": (
                        divergence.difference_end_ms if divergence.resolved else None
                    ),
                    "resolved": divergence.resolved,
                }
            )
        if updated != pair:
            changed = True
        pairs_final.append(updated)

    for base_pair in new_baseline.pairs:
        if base_pair.id in manual_pair_ids:
            changed = True
            continue
        key = _pair_key(base_pair)
        if key in manual_pair_keys:
            changed = True
            continue
        if base_pair.id in removed_pair_ids or key in removed_pair_keys:
            changed = True
            continue
        left = by_id_final.get(base_pair.left)
        right = by_id_final.get(base_pair.right)
        if left is None or right is None:
            continue
        if (
            left.id in conflicts
            or right.id in conflicts
            or left.review_status is ReviewStatus.IGNORED
            or right.review_status is ReviewStatus.IGNORED
            or left.task_tag != right.task_tag
            or left.anchor_ms is None
            or right.anchor_ms is None
        ):
            continue
        base_divergence = compute_divergence(left, right)
        if base_divergence is None:
            continue
        base_hi = max(
            0,
            min(
                left.end_ms - (left.anchor_ms or 0),
                right.end_ms - (right.anchor_ms or 0),
            ),
        )
        if base_divergence.offset_ms > base_hi:
            pairs_final.append(
                base_pair.model_copy(
                    update={
                        "offset_ms": base_hi,
                        "resolved": False,
                        "difference_start_ms": None,
                        "difference_end_ms": None,
                        "confirmed": False,
                    }
                )
            )
        else:
            pairs_final.append(
                base_pair.model_copy(
                    update={
                        "offset_ms": base_divergence.offset_ms,
                        "difference_start_ms": (
                            base_divergence.difference_start_ms
                            if base_divergence.resolved
                            else None
                        ),
                        "difference_end_ms": (
                            base_divergence.difference_end_ms
                            if base_divergence.resolved
                            else None
                        ),
                        "resolved": base_divergence.resolved,
                        "confirmed": base_pair.confirmed and base_divergence.resolved,
                    }
                )
            )

    # ---- demo ----------------------------------------------------------
    prev_demo = prev_state.demo
    prev_base_demo = prev_baseline.demo
    new_demo: OutputSpec | None = None
    prev_demo_manual = prev_demo is not None and (
        prev_base_demo is None
        or prev_demo.origin is Origin.MANUAL
        or prev_demo.attempt_id != prev_base_demo.attempt_id
        or prev_demo.start_ms != prev_base_demo.start_ms
        or prev_demo.end_ms != prev_base_demo.end_ms
    )
    if prev_demo is not None and prev_demo_manual:
        attempt = by_id_final.get(prev_demo.attempt_id)
        if attempt is None or attempt.review_status is ReviewStatus.IGNORED:
            changed = True
            warn(
                f"manual demo output dropped: attempt '{prev_demo.attempt_id}' no longer exists"
            )
        elif not _range_valid_for_reconcile(
            spans, duration, prev_demo.start_ms, prev_demo.end_ms
        ) or prev_demo.start_ms < attempt.start_ms or prev_demo.end_ms > attempt.end_ms:
            conflictify(attempt.id, "manual demo output range is no longer valid")
        else:
            new_demo = prev_demo.model_copy(deep=True)
    elif prev_base_demo is not None and prev_demo is None:
        # User removed the baseline demo: keep it removed after rescan.
        if new_baseline.demo is not None:
            changed = True
        new_demo = None
    elif new_baseline.demo is not None:
        candidate = new_baseline.demo.model_copy(deep=True)
        attempt = by_id_final.get(candidate.attempt_id)
        if (
            attempt is not None
            and attempt.review_status is not ReviewStatus.IGNORED
            and attempt.id not in conflicts
            and _range_valid_for_reconcile(
                spans, duration, candidate.start_ms, candidate.end_ms
            )
            and attempt.start_ms <= candidate.start_ms
            and candidate.end_ms <= attempt.end_ms
        ):
            new_demo = candidate
        else:
            changed = True

    # ---- evidence ------------------------------------------------------
    prev_base_ev = {output.id: output for output in prev_baseline.evidence}
    prev_state_ev = {output.id: output for output in prev_state.evidence}
    removed_ev_ids = set(prev_base_ev) - set(prev_state_ev)
    removed_ev_attempts = {
        prev_base_ev[oid].attempt_id for oid in removed_ev_ids if oid in prev_base_ev
    }
    removed_ev_filenames = {
        prev_base_ev[oid].filename for oid in removed_ev_ids if oid in prev_base_ev
    }
    manual_evidence: list[OutputSpec] = []
    for output in prev_state.evidence:
        base = prev_base_ev.get(output.id)
        is_manual = (
            output.origin is Origin.MANUAL
            or base is None
            or base.attempt_id != output.attempt_id
            or base.start_ms != output.start_ms
            or base.end_ms != output.end_ms
            or base.filename != output.filename
            or base.enabled != output.enabled
        )
        if is_manual:
            manual_evidence.append(output.model_copy(deep=True))
    manual_ev_ids = {output.id for output in manual_evidence}
    manual_ev_attempts = {output.attempt_id for output in manual_evidence}

    evidence_final: list[OutputSpec] = []
    used_ev_ids: set[str] = set()
    for output in manual_evidence:
        attempt = by_id_final.get(output.attempt_id)
        if attempt is None or attempt.review_status is ReviewStatus.IGNORED:
            changed = True
            warn(
                f"manual evidence output '{output.id}' dropped: attempt "
                f"'{output.attempt_id}' no longer exists"
            )
            continue
        valid = (
            _range_valid_for_reconcile(spans, duration, output.start_ms, output.end_ms)
            and attempt.start_ms <= output.start_ms
            and output.end_ms <= attempt.end_ms
        )
        if not valid:
            conflictify(attempt.id, "manual evidence output range is no longer valid")
            continue
        candidate = output
        if candidate.id in used_ev_ids:
            suffix = 2
            new_id = f"{candidate.id}-{suffix}"
            while new_id in used_ev_ids:
                suffix += 1
                new_id = f"{candidate.id}-{suffix}"
            candidate = candidate.model_copy(update={"id": new_id})
        used_ev_ids.add(candidate.id)
        evidence_final.append(candidate)

    for output in new_baseline.evidence:
        if output.id in manual_ev_ids or output.attempt_id in manual_ev_attempts:
            continue
        if (
            output.id in removed_ev_ids
            or output.attempt_id in removed_ev_attempts
            or output.filename in removed_ev_filenames
        ):
            continue
        attempt = by_id_final.get(output.attempt_id)
        if (
            attempt is None
            or attempt.review_status is ReviewStatus.IGNORED
            or attempt.id in conflicts
        ):
            continue
        if not _range_valid_for_reconcile(
            spans, duration, output.start_ms, output.end_ms
        ):
            continue
        if output.id in used_ev_ids:
            continue
        used_ev_ids.add(output.id)
        evidence_final.append(output.model_copy(deep=True))

    # ---- final conflict propagation ------------------------------------
    if new_demo is not None and new_demo.attempt_id in conflicts:
        new_demo = None
    evidence_final = [
        output for output in evidence_final if output.attempt_id not in conflicts
    ]
    evidence_final = _sort_evidence(evidence_final, attempts_final)

    final_pairs: list[Pair] = []
    for pair in pairs_final:
        if pair.left in conflicts or pair.right in conflicts:
            final_pairs.append(
                pair.model_copy(
                    update={
                        "resolved": False,
                        "difference_start_ms": None,
                        "difference_end_ms": None,
                        "confirmed": False,
                        "explanation": (
                            "Conflict after rescan: pair references an invalidated attempt. "
                            f"{pair.explanation or ''}"
                        ).strip(),
                    }
                )
            )
        else:
            final_pairs.append(pair)
    # Deduplicate by pair id, keeping the first (manual pairs come first).
    seen_pair_ids: set[str] = set()
    unique_pairs: list[Pair] = []
    for pair in final_pairs:
        if pair.id in seen_pair_ids:
            continue
        seen_pair_ids.add(pair.id)
        unique_pairs.append(pair)
    pairs_final = unique_pairs

    recommended_pair_id = _recompute_recommended_pair_id(pairs_final, attempts_final)
    new_revision = prev_doc.revision + 1
    edits = [event.model_copy(deep=True) for event in prev_doc.edits]
    state = new_baseline.model_copy(deep=True)
    state.revision = new_revision
    state.attempts = attempts_final
    state.pairs = pairs_final
    state.recommended_pair_id = recommended_pair_id
    state.demo = new_demo
    state.evidence = evidence_final
    state.edits = edits
    state.can_undo = False
    # Keep project fields from the fresh baseline.
    final_baseline = new_baseline.model_copy(deep=True)
    final_baseline.revision = 0
    final_baseline.edits = []
    final_baseline.can_undo = False
    coverage = prev_doc.coverage
    baseline_coverage = getattr(baseline, "coverage", None)
    if isinstance(baseline_coverage, TFModel):
        coverage = baseline_coverage.model_dump(mode="json")
    elif isinstance(baseline_coverage, Mapping):
        coverage = dict(baseline_coverage)
    return ReviewDocument(
        project_id=new_baseline.project.id,
        revision=new_revision,
        baseline=final_baseline,
        state=state,
        edits=edits,
        snapshots=[],
        warnings=warnings,
        coverage=coverage,
        can_undo=False,
    )


__all__ = [
    "BaselineReview",
    "ReviewCoverage",
    "baseline_document",
    "canonical_sample_attempt_hints",
    "canonical_sample_baseline",
    "canonical_sample_meta",
    "canonical_sample_observations",
    "canonical_sample_pair_hints",
    "derive_review",
    "document_from_review_state",
    "reconcile_after_rescan",
]
