"""Attempt segmentation, confirmation rules and ranking (T03/T04, PRD §4.4)."""

from __future__ import annotations

import pytest

from takefork.core.attempts import (
    collapse_samples,
    confirm_events,
    derive_attempts,
    failure_evidence_range,
    short_context_detail,
)
from takefork.core.models import (
    Attempt,
    Mode,
    Observation,
    Origin,
    Outcome,
    ProjectSummary,
    ReviewStatus,
    TimeRange,
)
from takefork.core.pairing import PairMatchEvidence, pair_attempts, propose_pairs
from takefork.core.policy import DEFAULT_POLICY, EvidenceLabel
from takefork.core.review import derive_review
from takefork.core.scoring import compute_breakdown, derive_idle_fraction, rank_attempts

ALL = [TimeRange(start_ms=0, end_ms=100000)]


def mk_obs(
    rows: list[tuple[str, int, float | None]],
    *,
    run: str = "run-1",
    origin: Origin = Origin.LIVE_GEMINI,
) -> list[Observation]:
    return [
        Observation(
            id=f"obs-{index:03d}",
            run_id=run,
            pts_ms=pts,
            question_id=question,
            probability=prob,
            origin=origin,
        )
        for index, (question, pts, prob) in enumerate(rows, start=1)
    ]


def derive(
    rows: list[tuple[str, int, float | None]],
    *,
    duration: int = 60000,
    spans: list[TimeRange] | None = None,
    **kwargs: object,
):
    return derive_attempts(
        mk_obs(rows),
        duration_ms=duration,
        included_spans=spans if spans is not None else [TimeRange(start_ms=0, end_ms=duration)],
        **kwargs,
    )


def mk_project(duration: int = 60000) -> ProjectSummary:
    return ProjectSummary(
        id="p1",
        title="Test",
        mode=Mode.LIVE,
        source_name="clip.mp4",
        duration_ms=duration,
    )


def mk_attempt(
    id: str,
    start: int,
    end: int,
    anchor: int | None,
    outcome: Outcome,
    outcome_ms: int | None,
    **kwargs: object,
) -> Attempt:
    return Attempt(
        id=id,
        start_ms=start,
        end_ms=end,
        anchor_ms=anchor,
        outcome=outcome,
        outcome_ms=outcome_ms,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Evidence thresholds and confirmation rules
# ---------------------------------------------------------------------------


class TestEvidenceThresholds:
    def test_boundaries(self) -> None:
        assert DEFAULT_POLICY.evidence_label(0.80) is EvidenceLabel.YES
        assert DEFAULT_POLICY.evidence_label(0.95) is EvidenceLabel.YES
        assert DEFAULT_POLICY.evidence_label(0.7999) is EvidenceLabel.UNCERTAIN
        assert DEFAULT_POLICY.evidence_label(0.201) is EvidenceLabel.UNCERTAIN
        assert DEFAULT_POLICY.evidence_label(0.20) is EvidenceLabel.NO
        assert DEFAULT_POLICY.evidence_label(0.0) is EvidenceLabel.NO
        assert DEFAULT_POLICY.evidence_label(None) is EvidenceLabel.UNKNOWN
        assert DEFAULT_POLICY.evidence_label(float("nan")) is EvidenceLabel.UNKNOWN

    def test_duplicate_same_pts_counts_once(self) -> None:
        rows = [
            Observation(id="1", pts_ms=8000, question_id="action", probability=0.96),
            Observation(id="2", pts_ms=8000, question_id="action", probability=0.97),
        ]
        samples = collapse_samples(rows, "action")
        assert len(samples) == 1
        assert samples[0].probability == pytest.approx(0.965)
        # One PTS only, even though it is strong: no confirmation by itself.
        assert confirm_events(samples, detector="action") == []

    def test_two_agreeing_samples_within_window(self) -> None:
        rows = mk_obs(
            [
                ("error", 10000, 0.82),
                ("error", 11250, 0.85),
                ("error", 15000, 0.84),
            ]
        )
        events = confirm_events(collapse_samples(rows, "error"), detector="error")
        assert len(events) == 1
        assert events[0].onset_ms == 10000
        assert events[0].confirmed_ms == 11250
        assert events[0].mean_probability == pytest.approx((0.82 + 0.85) / 2)

    def test_strong_single_needs_distinct_observation_or_user(self) -> None:
        rows = mk_obs([("success", 28000, 0.98)])
        samples = collapse_samples(rows, "success")
        assert confirm_events(samples, detector="success") == []
        user_events = confirm_events(samples, detector="success", user_confirmed=True)
        assert len(user_events) == 1 and user_events[0].onset_ms == 28000
        # Strong single plus an agreeing distinct observation confirms.
        rows2 = mk_obs([("success", 28000, 0.98), ("success", 28500, 0.85)])
        events = confirm_events(collapse_samples(rows2, "success"), detector="success")
        assert len(events) == 1 and events[0].onset_ms == 28000

    def test_persistent_outcome_confirmed_at_later_pts(self) -> None:
        rows = mk_obs([("error", 10000, 0.85), ("error", 13000, 0.86)])
        events = confirm_events(collapse_samples(rows, "error"), detector="error")
        assert len(events) == 1
        assert events[0].onset_ms == 10000
        assert events[0].confirmed_ms == 13000
        # An explicit "no" between separates the samples: neither single confirms.
        rows2 = mk_obs(
            [
                ("error", 10000, 0.85),
                ("error", 11500, 0.10),
                ("error", 13500, 0.86),
            ]
        )
        assert confirm_events(collapse_samples(rows2, "error"), detector="error") == []

    def test_action_accepts_single_strong_transition(self) -> None:
        rows = mk_obs([("action", 8000, 0.96), ("action", 8250, 0.05)])
        samples = collapse_samples(rows, "action")
        assert confirm_events(samples, detector="action") == []
        events = confirm_events(samples, detector="action", accept_strong_single=True)
        assert len(events) == 1 and events[0].onset_ms == 8000
        # A weak single is still not an anchor.
        weak = collapse_samples(mk_obs([("action", 8000, 0.90)]), "action")
        assert confirm_events(weak, detector="action", accept_strong_single=True) == []


# ---------------------------------------------------------------------------
# Segmentation
# ---------------------------------------------------------------------------


class TestSegmentation:
    def test_basic_error_then_success_with_reset(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 8000, 0.96),
            ("action", 8250, 0.97),
            ("waiting", 9000, 0.96),
            ("error", 10000, 0.97),
            ("error", 10250, 0.98),
            ("reset", 14000, 0.95),
            ("reset", 14250, 0.96),
            ("task_start", 18000, 0.97),
            ("task_start", 18250, 0.97),
            ("action", 26000, 0.96),
            ("action", 26250, 0.97),
            ("success", 28000, 0.97),
            ("success", 28250, 0.98),
        ]
        result = derive(rows, duration=36000, origin=Origin.SAMPLE_HAND_LABELED)
        assert [a.id for a in result.attempts] == ["a", "b"]
        a, b = result.attempts
        assert (a.start_ms, a.end_ms, a.anchor_ms, a.outcome, a.outcome_ms) == (
            0,
            14000,
            8000,
            Outcome.ERROR,
            10000,
        )
        assert a.evidence_range == TimeRange(start_ms=3000, end_ms=13000)
        assert a.origin is Origin.SAMPLE_HAND_LABELED and a.manual is False
        assert (b.start_ms, b.end_ms, b.anchor_ms, b.outcome, b.outcome_ms) == (
            18000,
            32000,
            26000,
            Outcome.SUCCESS,
            28000,
        )
        assert a.evidence_observation_ids and b.evidence_observation_ids
        assert result.warnings == []

    def test_t03_slow_spinner_stays_success(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.97),
            ("action", 2250, 0.98),
            # Long pending indicator; a lingering task_start must not split it.
            ("waiting", 3000, 0.95),
            ("waiting", 6000, 0.95),
            ("waiting", 9000, 0.95),
            ("task_start", 9000, 0.90),
            ("waiting", 12000, 0.96),
            ("waiting", 15000, 0.95),
            ("success", 18000, 0.97),
            ("success", 18250, 0.98),
            ("clear", 19000, 0.95),
        ]
        result = derive(rows, duration=26000)
        assert len(result.attempts) == 1
        attempt = result.attempts[0]
        assert attempt.outcome is Outcome.SUCCESS
        assert attempt.outcome_ms == 18000
        assert attempt.anchor_ms == 2000
        assert attempt.start_ms == 0
        assert attempt.end_ms == 22000
        assert attempt.review_status is ReviewStatus.OK
        assert attempt.evidence_range is None

    def test_t03_false_positive_signals_do_not_fail_or_succeed(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("waiting", 2500, 0.94),
            # Red branding / neutral colors and an unrelated toast.
            ("error", 3000, 0.12),
            ("error", 3500, 0.35),
            ("error", 4000, 0.05),
            # Tutorial describing success or low-confidence hint.
            ("success", 5000, 0.45),
            ("success", 5500, 0.30),
            # Hovering over the button.
            ("action", 6000, 0.40),
            # Real confirmed success.
            ("success", 9000, 0.97),
            ("success", 9250, 0.98),
            ("clear", 9500, 0.95),
            ("error", 9500, 0.15),
        ]
        result = derive(rows, duration=14000)
        assert len(result.attempts) == 1
        attempt = result.attempts[0]
        assert attempt.outcome is Outcome.SUCCESS
        assert attempt.outcome_ms == 9000
        assert attempt.anchor_ms == 2000
        assert attempt.review_status is ReviewStatus.OK
        review = derive_review(project=mk_project(14000), observations=mk_obs(rows))
        assert review.demo is not None and review.demo.attempt_id == attempt.id
        assert review.evidence == []
        assert any("No confirmed failed take" in w for w in review.warnings)

    def test_outcome_without_reliable_action_anchor_needs_review(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("error", 4000, 0.96),
            ("error", 4250, 0.97),
        ]
        result = derive(rows, duration=10000)
        assert len(result.attempts) == 1
        attempt = result.attempts[0]
        assert attempt.outcome is Outcome.ERROR
        assert attempt.anchor_ms is None
        assert attempt.review_status is ReviewStatus.NEEDS_REVIEW
        assert "reliable action anchor" in (attempt.review_reason or "")
        assert attempt.evidence_range is None
        review = derive_review(project=mk_project(10000), observations=mk_obs(rows))
        assert review.demo is None
        assert review.evidence == []

    def test_t04_no_success(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("error", 4000, 0.97),
            ("error", 4250, 0.98),
            ("reset", 6000, 0.95),
            ("reset", 6250, 0.96),
        ]
        review = derive_review(project=mk_project(12000), observations=mk_obs(rows))
        assert len(review.attempts) == 1
        assert review.attempts[0].outcome is Outcome.ERROR
        assert review.demo is None
        assert len(review.evidence) == 1
        assert review.evidence[0].filename == "evidence/attempt-a.mp4"
        assert any("No confirmed complete success" in w for w in review.warnings)
        assert review.recommended_pair_id is None

    def test_t04_no_failure(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("success", 4000, 0.97),
            ("success", 4250, 0.98),
            ("clear", 4500, 0.95),
        ]
        review = derive_review(project=mk_project(10000), observations=mk_obs(rows))
        assert len(review.attempts) == 1
        assert review.attempts[0].outcome is Outcome.SUCCESS
        assert review.demo is not None and review.demo.attempt_id == "a"
        assert review.evidence == []
        assert any("No confirmed failed take" in w for w in review.warnings)

    def test_t04_no_repeated_action(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("success", 4000, 0.97),
            ("success", 4250, 0.98),
        ]
        review = derive_review(project=mk_project(10000), observations=mk_obs(rows))
        assert review.pairs == []
        assert review.recommended_pair_id is None

    def test_t04_two_similar_forms_do_not_pair(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("error", 4000, 0.97),
            ("error", 4250, 0.98),
            ("reset", 6000, 0.95),
            ("reset", 6250, 0.96),
            ("task_start", 8000, 0.97),
            ("task_start", 8250, 0.96),
            ("action", 10000, 0.96),
            ("action", 10250, 0.97),
            ("success", 12000, 0.97),
            ("success", 12250, 0.98),
            ("clear", 12500, 0.95),
        ]
        spans = [
            (TimeRange(start_ms=0, end_ms=6000), "signup_form"),
            (TimeRange(start_ms=8000, end_ms=24000), "login_form"),
        ]
        result = derive(rows, duration=24000, task_tag_spans=spans)
        assert [a.task_tag for a in result.attempts] == ["signup_form", "login_form"]
        # Even near-identical local evidence must not pair different task tags.
        evidence = PairMatchEvidence(
            left_id="a",
            right_id="b",
            similarity=0.99,
            matched_frames=4,
            evidence=["Looks similar"],
        )
        proposal = propose_pairs(result.attempts, [evidence])
        assert proposal.pairs == []
        assert pair_attempts(result.attempts[0], result.attempts[1], evidence=evidence) is None
        review = derive_review(
            project=mk_project(24000),
            observations=mk_obs(rows),
            task_tag_spans=spans,
            match_evidence=[evidence],
        )
        assert review.pairs == []

    def test_t04_reversed_order(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("success", 4000, 0.97),
            ("success", 4250, 0.98),
            ("clear", 4500, 0.95),
            ("reset", 6000, 0.95),
            ("reset", 6250, 0.96),
            ("task_start", 8000, 0.97),
            ("task_start", 8250, 0.96),
            ("action", 10000, 0.96),
            ("action", 10250, 0.97),
            ("error", 12000, 0.97),
            ("error", 12250, 0.98),
        ]
        result = derive(rows, duration=18000)
        assert [a.outcome for a in result.attempts] == [Outcome.SUCCESS, Outcome.ERROR]
        a, b = result.attempts
        review = derive_review(project=mk_project(18000), observations=mk_obs(rows))
        assert review.demo is not None and review.demo.attempt_id == "a"
        assert [e.attempt_id for e in review.evidence] == ["b"]
        pair = pair_attempts(a, b, explicit=True, origin=Origin.LIVE_GEMINI)
        assert pair is not None
        assert (pair.left, pair.right) == ("a", "b")
        assert pair.offset_ms == 2000  # both relative outcome offsets are 2000
        assert pair.difference_start_ms == 2000 and pair.difference_end_ms == 2000
        assert pair.resolved is True
        # At shared +2000: earlier success at 4000 ms, later error at 12000 ms.
        assert a.anchor_ms + pair.offset_ms == 4000
        assert b.anchor_ms + pair.offset_ms == 12000

    def test_t04_three_retries(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("error", 4000, 0.97),
            ("error", 4250, 0.98),
            ("reset", 6000, 0.95),
            ("reset", 6250, 0.96),
            ("task_start", 8000, 0.97),
            ("task_start", 8250, 0.96),
            ("action", 10000, 0.96),
            ("action", 10250, 0.97),
            ("error", 12000, 0.97),
            ("error", 12250, 0.98),
            ("reset", 14000, 0.95),
            ("reset", 14250, 0.96),
            ("task_start", 16000, 0.97),
            ("task_start", 16250, 0.96),
            ("action", 18000, 0.96),
            ("action", 18250, 0.97),
            ("success", 20000, 0.97),
            ("success", 20250, 0.98),
            ("clear", 20500, 0.95),
        ]
        result = derive(rows, duration=26000)
        assert [
            (a.id, a.outcome, a.start_ms, a.end_ms, a.anchor_ms, a.outcome_ms)
            for a in result.attempts
        ] == [
            ("a", Outcome.ERROR, 0, 6000, 2000, 4000),
            ("b", Outcome.ERROR, 8000, 14000, 10000, 12000),
            ("c", Outcome.SUCCESS, 16000, 24000, 18000, 20000),
        ]
        review = derive_review(project=mk_project(26000), observations=mk_obs(rows))
        assert review.demo is not None and review.demo.attempt_id == "c"
        assert [e.attempt_id for e in review.evidence] == ["a", "b"]
        assert review.pairs == []
        # Evidence ranges never include another attempt.
        rng_a = next(e for e in review.evidence if e.attempt_id == "a")
        rng_b = next(e for e in review.evidence if e.attempt_id == "b")
        assert (rng_a.start_ms, rng_a.end_ms) == (0, 6000)
        assert (rng_b.start_ms, rng_b.end_ms) == (8000, 14000)
        assert rng_a.end_ms <= 8000 and rng_b.start_ms >= 6000

        # Strong match to one failure pairs automatically.
        strong = PairMatchEvidence(
            left_id="a", right_id="c", similarity=0.95, matched_frames=3, evidence=["same action"]
        )
        weak = PairMatchEvidence(
            left_id="b", right_id="c", similarity=0.80, matched_frames=3, evidence=["other failure"]
        )
        proposal = propose_pairs(result.attempts, [strong, weak])
        assert [p.id for p in proposal.pairs] == ["pair-a-c"]
        assert proposal.pairs[0].confirmed is True
        assert proposal.suggestions == []

        # Two strong competing failures (lead < 0.10) -> suggestions, never auto-pair.
        strong_b = PairMatchEvidence(
            left_id="b", right_id="c", similarity=0.90, matched_frames=3, evidence=["also similar"]
        )
        close_a = PairMatchEvidence(
            left_id="a", right_id="c", similarity=0.92, matched_frames=3, evidence=["similar"]
        )
        ambiguous = propose_pairs(result.attempts, [close_a, strong_b])
        assert ambiguous.pairs == []
        assert len(ambiguous.suggestions) == 2
        assert all(p.confirmed is False for p in ambiguous.suggestions)
        review_amb = derive_review(
            project=mk_project(26000),
            observations=mk_obs(rows),
            match_evidence=[close_a, strong_b],
        )
        assert review_amb.pairs == []
        assert any("ambiguous pair suggestion" in w for w in review_amb.warnings)

    def test_t04_ambiguous_cut_conflicting_outcomes(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("success", 4000, 0.97),
            ("success", 4250, 0.97),
            ("error", 4500, 0.96),
            ("error", 4750, 0.97),
        ]
        review = derive_review(project=mk_project(10000), observations=mk_obs(rows))
        assert len(review.attempts) == 1
        attempt = review.attempts[0]
        assert attempt.outcome is Outcome.UNKNOWN
        assert attempt.outcome_ms is None
        assert attempt.review_status is ReviewStatus.NEEDS_REVIEW
        assert "Conflicting" in (attempt.review_reason or "")
        assert review.demo is None
        assert review.evidence == []
        assert review.pairs == []

    def test_excluded_spans_ignore_observations_and_clamp_attempts(self) -> None:
        spans = [TimeRange(start_ms=0, end_ms=6000), TimeRange(start_ms=8000, end_ms=20000)]
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("error", 4000, 0.97),
            ("error", 4250, 0.98),
            ("reset", 6000, 0.95),
            ("reset", 6250, 0.96),
            # Observations in the excluded 6000..8000 gap must be ignored.
            ("action", 7000, 0.99),
            ("success", 7500, 0.99),
            ("success", 7600, 0.99),
            ("task_start", 9000, 0.97),
            ("task_start", 9250, 0.96),
            ("action", 11000, 0.96),
            ("action", 11250, 0.97),
            ("success", 13000, 0.97),
            ("success", 13250, 0.98),
        ]
        result = derive(rows, duration=20000, spans=spans)
        assert [(a.id, a.start_ms, a.end_ms, a.outcome) for a in result.attempts] == [
            ("a", 0, 6000, Outcome.ERROR),
            ("b", 9000, 17000, Outcome.SUCCESS),
        ]

    def test_task_start_in_next_included_span_does_not_merge_attempts(self) -> None:
        spans = [TimeRange(start_ms=0, end_ms=6000), TimeRange(start_ms=8000, end_ms=20000)]
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            # No action happened in the first span; next span starts fresh.
            ("task_start", 9000, 0.97),
            ("task_start", 9250, 0.96),
            ("action", 11000, 0.96),
            ("action", 11250, 0.97),
            ("success", 13000, 0.97),
            ("success", 13250, 0.98),
        ]
        result = derive(rows, duration=20000, spans=spans)
        assert len(result.attempts) == 2
        first, second = result.attempts
        assert first.start_ms == 0 and first.end_ms == 6000
        assert first.outcome is Outcome.UNKNOWN
        assert second.start_ms == 9000 and second.outcome is Outcome.SUCCESS

    def test_multiple_actions_without_outcome_flagged_not_merged(self) -> None:
        rows = [
            ("task_start", 0, 0.97),
            ("task_start", 250, 0.96),
            ("action", 2000, 0.96),
            ("action", 2250, 0.97),
            ("action", 6000, 0.96),
            ("action", 6250, 0.97),
        ]
        result = derive(rows, duration=10000)
        assert len(result.attempts) == 1
        attempt = result.attempts[0]
        assert attempt.review_status is ReviewStatus.NEEDS_REVIEW
        assert attempt.outcome is Outcome.UNKNOWN
        assert "Multiple action anchors" in (attempt.review_reason or "")


# ---------------------------------------------------------------------------
# Failure evidence ranges
# ---------------------------------------------------------------------------


class TestFailureEvidenceRange:
    def test_basic_formula_and_short_context(self) -> None:
        attempt = mk_attempt("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        rng = failure_evidence_range(attempt, included_spans=[TimeRange(start_ms=0, end_ms=36000)])
        assert rng == TimeRange(start_ms=3000, end_ms=13000)
        assert short_context_detail(rng, attempt) is None

        short = mk_attempt("a", 8000, 14000, 10000, Outcome.ERROR, 11000)
        short_rng = failure_evidence_range(
            short, included_spans=[TimeRange(start_ms=0, end_ms=20000)]
        )
        assert (short_rng.start_ms, short_rng.end_ms) == (8000, 14000)
        detail = short_context_detail(short_rng, short)
        assert detail is not None and "Short context" in detail
        assert "pre-action context" in detail

    def test_clamps_to_included_spans_and_keeps_outcome(self) -> None:
        attempt = mk_attempt("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        spans = [TimeRange(start_ms=0, end_ms=8000), TimeRange(start_ms=9000, end_ms=14000)]
        rng = failure_evidence_range(attempt, included_spans=spans)
        assert rng == TimeRange(start_ms=9000, end_ms=13000)
        assert any(s.start_ms <= rng.start_ms and rng.end_ms <= s.end_ms for s in spans)

    def test_never_includes_another_attempt(self) -> None:
        attempt = mk_attempt("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        other_after = mk_attempt("b", 11000, 13000, 11500, Outcome.ERROR, 12000)
        rng = failure_evidence_range(
            attempt,
            other_attempts=[other_after],
            included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        )
        assert rng is not None
        assert rng.end_ms <= 11000
        other_before = mk_attempt("c", 1000, 5000, 2000, Outcome.ERROR, 3000)
        rng2 = failure_evidence_range(
            attempt,
            other_attempts=[other_before],
            included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        )
        assert rng2 is not None
        assert rng2.start_ms >= 5000
        # Ignored attempts are not treated as blocking.
        ignored = other_after.model_copy(update={"review_status": ReviewStatus.IGNORED})
        rng3 = failure_evidence_range(
            attempt,
            other_attempts=[ignored],
            included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        )
        assert rng3 == TimeRange(start_ms=3000, end_ms=13000)

    def test_non_error_has_no_failure_range(self) -> None:
        success = mk_attempt("b", 18000, 32000, 26000, Outcome.SUCCESS, 28000)
        assert failure_evidence_range(success) is None


# ---------------------------------------------------------------------------
# Ranking / scoring
# ---------------------------------------------------------------------------


class TestScoring:
    def test_formula_uses_documented_weights(self) -> None:
        attempt = mk_attempt("b", 18000, 32000, 26000, Outcome.SUCCESS, 28000)
        rows = mk_obs(
            [
                ("success", 28000, 0.90),
                ("success", 28250, 0.90),
                ("clear", 28500, 0.80),
                ("clear", 29500, 1.00),
            ]
        )
        activity = [
            TimeRange(start_ms=18000, end_ms=24000),
            TimeRange(start_ms=26000, end_ms=32000),
        ]
        breakdown = compute_breakdown(attempt, rows, activity=activity)
        assert breakdown.eligible is True
        assert breakdown.success_mean == pytest.approx(0.90)
        assert breakdown.clear_mean == pytest.approx(0.90)
        assert breakdown.idle_fraction == pytest.approx(2 / 14, abs=1e-6)
        expected = 0.55 * 0.90 + 0.30 * 0.90 + 0.15 * (1 - 2 / 14)
        assert breakdown.rank_score == pytest.approx(round(expected, 6))

    def test_idle_fraction_derived_from_observations(self) -> None:
        attempt = mk_attempt("a", 0, 2000, 500, Outcome.SUCCESS, 1500)
        rows = mk_obs(
            [
                ("action", 500, 0.95),
                ("success", 1500, 0.95),
                ("success", 1525, 0.96),
                ("clear", 1600, 0.95),
            ]
        )
        # Active windows ±250: [250,750] and [1250,2000] plus hold [1500,2000].
        # Covered = 500 + 750 = 1250 ms; idle = 750/2000 = 0.375.
        idle, source = derive_idle_fraction(attempt, rows)
        assert source == "observations"
        assert idle == pytest.approx(0.375)
        # Duplicate low-probability observations are not meaningful activity.
        low_rows = mk_obs([("action", 500, 0.2), ("error", 1000, 0.1)])
        idle_low, _ = derive_idle_fraction(attempt, low_rows)
        assert idle_low == pytest.approx(0.75)  # only the required 500 ms hold active

    def test_clarity_prefers_readable_hold(self) -> None:
        attempt = mk_attempt("b", 18000, 32000, 26000, Outcome.SUCCESS, 28000)
        rows = mk_obs(
            [
                ("success", 28000, 0.95),
                ("success", 28250, 0.96),
                ("clear", 19000, 0.1),  # setup clarity not used if hold clarity exists
                ("clear", 29000, 0.9),
            ]
        )
        breakdown = compute_breakdown(
            attempt, rows, activity=[TimeRange(start_ms=18000, end_ms=32000)]
        )
        assert breakdown.clear_mean == pytest.approx(0.9)

    def test_rank_order_tie_earlier_start_and_recommended_top(self) -> None:
        rows = mk_obs(
            [
                ("success", 4000, 0.95),
                ("success", 4250, 0.95),
                ("clear", 4500, 0.9),
                ("success", 14000, 0.95),
                ("success", 14250, 0.95),
                ("clear", 14500, 0.9),
            ]
        )
        later = mk_attempt("b", 10000, 16000, 12000, Outcome.SUCCESS, 14000)
        earlier = mk_attempt("a", 0, 8000, 2000, Outcome.SUCCESS, 4000)
        activity = [TimeRange(start_ms=0, end_ms=20000)]
        result = rank_attempts([later, earlier], rows, activity=activity)
        ranked = {a.id: a for a in result.attempts}
        assert ranked["a"].rank == 1 and ranked["b"].rank == 2
        assert ranked["a"].rank_score == pytest.approx(ranked["b"].rank_score)
        assert ranked["a"].recommended is True and ranked["b"].recommended is False
        assert result.recommended_id == "a"
        assert ranked["a"].origin is Origin.LIVE_GEMINI and ranked["a"].manual is False
        assert "Rank 1" in (ranked["a"].explanation or "")
        assert "do not certify" in (ranked["a"].uncertainty or "")
        assert ranked["a"].evidence_label == "Success confirmed at 4000 ms"

    def test_missing_required_inputs_force_review(self) -> None:
        attempt = mk_attempt("a", 0, 8000, 2000, Outcome.SUCCESS, 4000)
        # Success observations present but no clarity observations.
        rows = mk_obs([("success", 4000, 0.95), ("success", 4250, 0.96)])
        result = rank_attempts([attempt], rows, activity=[TimeRange(start_ms=0, end_ms=8000)])
        flagged = result.attempts[0]
        assert flagged.review_status is ReviewStatus.NEEDS_REVIEW
        assert "clarity_observations" in (flagged.review_reason or "")
        assert flagged.rank is None and flagged.rank_score is None and flagged.recommended is False
        assert result.recommended_id is None
        assert any("Insufficient inputs" in w for w in result.warnings)

    def test_only_complete_unambiguous_successes_are_ranked(self) -> None:
        rows = mk_obs(
            [
                ("success", 4000, 0.95),
                ("success", 4250, 0.96),
                ("clear", 4500, 0.9),
            ]
        )
        success = mk_attempt("a", 0, 8000, 2000, Outcome.SUCCESS, 4000)
        error = mk_attempt("b", 10000, 16000, 12000, Outcome.ERROR, 14000)
        needs_review = mk_attempt(
            "c",
            20000,
            28000,
            22000,
            Outcome.SUCCESS,
            24000,
            review_status=ReviewStatus.NEEDS_REVIEW,
        )
        missing_anchor = mk_attempt("d", 30000, 38000, None, Outcome.SUCCESS, 34000)
        ignored = mk_attempt(
            "e",
            40000,
            48000,
            42000,
            Outcome.SUCCESS,
            44000,
            review_status=ReviewStatus.IGNORED,
        )
        result = rank_attempts(
            [success, error, needs_review, missing_anchor, ignored],
            rows,
            activity=[TimeRange(start_ms=0, end_ms=48000)],
        )
        by_id = {a.id: a for a in result.attempts}
        assert by_id["a"].rank == 1 and by_id["a"].recommended is True
        for other_id in ("b", "c", "e"):
            assert by_id[other_id].rank is None
            assert by_id[other_id].recommended is False
        assert by_id["d"].review_status is ReviewStatus.NEEDS_REVIEW
        assert by_id["d"].rank is None
        assert by_id["e"].review_status is ReviewStatus.IGNORED

    def test_hand_labeled_fallback_does_not_fabricate_score(self) -> None:
        success = mk_attempt(
            "b",
            18000,
            32000,
            26000,
            Outcome.SUCCESS,
            28000,
            origin=Origin.SAMPLE_HAND_LABELED,
        )
        result = rank_attempts([success], [], activity=[TimeRange(start_ms=18000, end_ms=32000)])
        ranked = result.attempts[0]
        assert ranked.rank == 1
        assert ranked.recommended is True
        assert ranked.rank_score is None
        assert ranked.review_status is ReviewStatus.OK
        assert "no numeric rank score" in (ranked.explanation or "")
        assert result.recommended_id == "b"

    def test_unrankable_hand_labeled_with_partial_observations_goes_to_review(self) -> None:
        success = mk_attempt(
            "b",
            18000,
            32000,
            26000,
            Outcome.SUCCESS,
            28000,
            origin=Origin.SAMPLE_HAND_LABELED,
        )
        rows = mk_obs([("success", 28000, 0.95)])  # missing clear + idle not empty
        result = rank_attempts([success], rows)
        ranked = result.attempts[0]
        assert ranked.review_status is ReviewStatus.NEEDS_REVIEW
        assert "clarity_observations" in (ranked.review_reason or "")
