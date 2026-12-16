"""Canonical sample baseline and T02 alignment checks."""

from __future__ import annotations

import json

import pytest

from takefork import paths as tf_paths
from takefork.core.models import (
    Mode,
    Observation,
    Origin,
    Outcome,
    ProjectSummary,
    TimeRange,
)
from takefork.core.review import (
    baseline_document,
    canonical_sample_attempt_hints,
    canonical_sample_baseline,
    canonical_sample_meta,
    canonical_sample_observations,
    canonical_sample_pair_hints,
    derive_review,
)


def sample_project(duration: int = 36000) -> ProjectSummary:
    return ProjectSummary(
        id="sample",
        title="Staged waitlist retry",
        mode=Mode.SAMPLE,
        source_name="recording.mp4",
        source_sha256="a" * 64,
        duration_ms=duration,
    )


def test_fixture_file_and_derived_attempts_match_contract() -> None:
    fixture = tf_paths.sample_data_dir() / "fixture_observations.json"
    if fixture.is_file():
        data = json.loads(fixture.read_text(encoding="utf-8"))
        assert data["origin"] == "sample_hand_labeled"
        assert len(data["observations"]) > 0
    obs = canonical_sample_observations()
    assert obs and all(o.origin is Origin.SAMPLE_HAND_LABELED for o in obs)


def test_canonical_sample_baseline_exact() -> None:
    baseline = canonical_sample_baseline(sample_project())
    assert baseline.origin is Origin.SAMPLE_HAND_LABELED
    assert baseline.mode is Mode.SAMPLE
    assert baseline.revision == 0
    assert [a.id for a in baseline.attempts] == ["a", "b"]
    a, b = baseline.attempts
    assert (a.start_ms, a.end_ms, a.anchor_ms, a.outcome, a.outcome_ms) == (
        0,
        14000,
        8000,
        Outcome.ERROR,
        10000,
    )
    assert a.evidence_range == TimeRange(start_ms=3000, end_ms=13000)
    assert (b.start_ms, b.end_ms, b.anchor_ms, b.outcome, b.outcome_ms) == (
        18000,
        32000,
        26000,
        Outcome.SUCCESS,
        28000,
    )
    assert all(
        att.origin is Origin.SAMPLE_HAND_LABELED and att.manual is False
        for att in baseline.attempts
    )
    assert all(att.review_status.value == "ok" for att in baseline.attempts)

    # Ranking: only b is a complete success and is rank 1 / recommended.
    assert a.rank is None and a.rank_score is None and a.recommended is False
    assert b.rank == 1 and b.recommended is True
    assert b.rank_score is not None and 0.0 <= b.rank_score <= 1.0
    assert "Rank 1" in (b.explanation or "")
    assert b.evidence_label

    # Demo and evidence outputs.
    assert baseline.demo is not None
    assert (
        baseline.demo.attempt_id,
        baseline.demo.start_ms,
        baseline.demo.end_ms,
        baseline.demo.filename,
        baseline.demo.label,
        baseline.demo.origin,
    ) == ("b", 18000, 32000, "demo.mp4", "Clean demo", Origin.SAMPLE_HAND_LABELED)
    assert len(baseline.evidence) == 1
    ev = baseline.evidence[0]
    assert (ev.attempt_id, ev.start_ms, ev.end_ms, ev.filename, ev.label) == (
        "a",
        3000,
        13000,
        "evidence/attempt-a.mp4",
        "Bug clip",
    )
    assert ev.origin is Origin.SAMPLE_HAND_LABELED

    # Pair: pair-a-b, offset semantics, captions and origin.
    assert [p.id for p in baseline.pairs] == ["pair-a-b"]
    pair = baseline.pairs[0]
    assert (pair.left, pair.right, pair.offset_ms) == ("a", "b", 2000)
    assert (pair.difference_start_ms, pair.difference_end_ms) == (2000, 2000)
    assert pair.confirmed is True and pair.resolved is True
    assert pair.origin is Origin.SAMPLE_HAND_LABELED
    assert pair.caption_left == "Couldn't join"
    assert pair.caption_right == "You're on the list."
    assert pair.match_similarity == pytest.approx(0.96)
    assert pair.match_evidence and pair.explanation
    assert baseline.recommended_pair_id == "pair-a-b"
    # At shared +2000 ms: A shows error at 10000, B shows success at 28000.
    assert a.anchor_ms + pair.offset_ms == 10000
    assert b.anchor_ms + pair.offset_ms == 28000

    assert baseline.warnings == []
    cov = baseline.coverage
    assert cov.attempt_count == 2 and cov.pair_count == 1
    assert cov.confirmed_success_count == 1 and cov.confirmed_error_count == 1
    assert cov.observation_count == len(canonical_sample_observations())
    assert baseline.analysis.status.value == "complete"
    assert baseline.analysis.policy_version


def test_canonical_metadata_helpers_match_meta_file() -> None:
    meta = canonical_sample_meta()
    pair_hints = canonical_sample_pair_hints()
    assert pair_hints[0]["id"] == "pair-a-b"
    assert pair_hints[0]["left"] == "a" and pair_hints[0]["right"] == "b"
    assert pair_hints[0]["offset_ms"] == 2000
    assert pair_hints[0]["caption_left"] == "Couldn't join"
    assert pair_hints[0]["caption_right"] == "You're on the list."
    hints = canonical_sample_attempt_hints()
    assert hints["a"]["evidence_label"] == "Couldn't join. Try again."
    assert hints["b"]["evidence_label"] == "You're on the list."
    assert meta["origin"] == "sample_hand_labeled"


def test_baseline_hand_labels_overlay_derived_attempts() -> None:
    obs = canonical_sample_observations()
    hints = [{"id": aid, **overlay} for aid, overlay in canonical_sample_attempt_hints().items()]
    baseline = derive_review(
        project=sample_project(),
        observations=obs,
        included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        origin=Origin.SAMPLE_HAND_LABELED,
        mode=Mode.SAMPLE,
        attempt_hints=hints,
        pair_hints=canonical_sample_pair_hints(),
    )
    by_id = {a.id: a for a in baseline.attempts}
    assert by_id["a"].evidence_label == "Couldn't join. Try again."
    assert by_id["b"].evidence_label == "You're on the list."
    assert by_id["a"].manual is False and by_id["a"].origin is Origin.SAMPLE_HAND_LABELED
    assert baseline.pairs[0].caption_left == "Couldn't join"
    assert baseline.demo.attempt_id == "b"
    assert baseline.evidence[0].filename == "evidence/attempt-a.mp4"
    assert baseline.recommended_pair_id == "pair-a-b"


def test_explicit_full_attempt_hints_without_observations() -> None:
    hints = [
        {
            "id": "a",
            "start_ms": 0,
            "end_ms": 14000,
            "anchor_ms": 8000,
            "outcome": "error",
            "outcome_ms": 10000,
            "evidence_label": "Couldn't join. Try again.",
        },
        {
            "id": "b",
            "start_ms": 18000,
            "end_ms": 32000,
            "anchor_ms": 26000,
            "outcome": "success",
            "outcome_ms": 28000,
            "evidence_label": "You're on the list.",
        },
    ]
    baseline = derive_review(
        project=sample_project(),
        observations=[],
        included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        origin=Origin.SAMPLE_HAND_LABELED,
        mode=Mode.SAMPLE,
        attempt_hints=hints,
        pair_hints=canonical_sample_pair_hints(),
    )
    a, b = baseline.attempts
    assert (a.start_ms, a.end_ms, a.anchor_ms, a.outcome, a.outcome_ms) == (
        0,
        14000,
        8000,
        Outcome.ERROR,
        10000,
    )
    assert a.evidence_range == TimeRange(start_ms=3000, end_ms=13000)
    assert (b.anchor_ms, b.outcome, b.outcome_ms, b.recommended, b.rank) == (
        26000,
        Outcome.SUCCESS,
        28000,
        True,
        1,
    )
    # No observations were supplied: never fabricate a numeric model score.
    assert b.rank_score is None
    assert baseline.demo is not None and baseline.demo.attempt_id == "b"
    assert baseline.evidence[0].filename == "evidence/attempt-a.mp4"
    pair = baseline.pairs[0]
    assert (pair.id, pair.left, pair.right, pair.offset_ms) == ("pair-a-b", "a", "b", 2000)
    assert pair.confirmed is True and pair.resolved is True


def test_t02_shift_b_by_seven_seconds_moves_alignment() -> None:
    # Move everything from B forward by 7s (task_start 18000.. -> 25000..).
    shifted: list[Observation] = []
    for item in canonical_sample_observations():
        if item.pts_ms >= 18000 and item.question_id != "reset":
            shifted.append(item.model_copy(update={"pts_ms": item.pts_ms + 7000}))
        else:
            shifted.append(item)
    duration = 43000
    baseline = derive_review(
        project=sample_project(duration),
        observations=shifted,
        included_spans=[TimeRange(start_ms=0, end_ms=duration)],
        origin=Origin.SAMPLE_HAND_LABELED,
        mode=Mode.SAMPLE,
        pair_hints=canonical_sample_pair_hints(),
    )
    a, b = baseline.attempts
    assert (a.start_ms, a.end_ms, a.anchor_ms, a.outcome_ms) == (0, 14000, 8000, 10000)
    assert (b.start_ms, b.end_ms, b.anchor_ms, b.outcome, b.outcome_ms) == (
        25000,
        39000,
        33000,
        Outcome.SUCCESS,
        35000,
    )
    pair = baseline.pairs[0]
    # Shared offset stays 2000 ms (relative outcome offset); source times move.
    assert pair.offset_ms == 2000
    assert a.anchor_ms + pair.offset_ms == 10000
    assert b.anchor_ms + pair.offset_ms == 35000  # was 28000, moved +7000
    assert (pair.difference_start_ms, pair.difference_end_ms) == (2000, 2000)
    assert baseline.demo is not None
    assert (baseline.demo.attempt_id, baseline.demo.start_ms, baseline.demo.end_ms) == (
        "b",
        25000,
        39000,
    )
    assert (baseline.evidence[0].start_ms, baseline.evidence[0].end_ms) == (3000, 13000)


def test_canonical_fallback_without_fixture_files(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAKEFORK_SAMPLE_DIR", str(tmp_path))
    observations = canonical_sample_observations()
    assert observations and all(o.origin is Origin.SAMPLE_HAND_LABELED for o in observations)
    baseline = canonical_sample_baseline(sample_project())
    a, b = baseline.attempts
    assert (a.start_ms, a.end_ms, a.anchor_ms, a.outcome_ms) == (
        0,
        14000,
        8000,
        10000,
    )
    assert (b.start_ms, b.end_ms, b.anchor_ms, b.outcome_ms) == (18000, 32000, 26000, 28000)
    assert baseline.demo.attempt_id == "b"
    assert (baseline.evidence[0].start_ms, baseline.evidence[0].end_ms) == (3000, 13000)
    assert baseline.pairs[0].caption_left == "Couldn't join"
    assert baseline.pairs[0].caption_right == "You're on the list."


def test_baseline_document_wraps_review_state() -> None:
    baseline = canonical_sample_baseline(sample_project())
    doc = baseline_document(baseline)
    assert doc.revision == 0
    assert doc.project_id == "sample"
    assert doc.state.revision == 0
    assert len(doc.state.attempts) == 2
    assert doc.warnings == []
    assert doc.coverage is not None and doc.coverage["attempt_count"] == 2
