"""Pair matching and shared-offset semantics (PRD §4.4)."""

from __future__ import annotations

from takefork.core.models import Attempt, Origin, Outcome
from takefork.core.pairing import (
    PairMatchEvidence,
    compute_divergence,
    pair_attempts,
    propose_pairs,
)


def att(
    id: str,
    start: int,
    end: int,
    anchor: int | None,
    outcome: Outcome,
    outcome_ms: int | None,
    *,
    task_tag: str | None = "join",
    origin: Origin = Origin.LIVE_GEMINI,
) -> Attempt:
    return Attempt(
        id=id,
        start_ms=start,
        end_ms=end,
        anchor_ms=anchor,
        outcome=outcome,
        outcome_ms=outcome_ms,
        origin=origin,
        task_tag=task_tag,
    )


def sample_attempts() -> tuple[Attempt, Attempt]:
    a = att("a", 0, 14000, 8000, Outcome.ERROR, 10000)
    b = att("b", 18000, 32000, 26000, Outcome.SUCCESS, 28000)
    return a, b


def strong_evidence(
    left: str = "a",
    right: str = "b",
    *,
    sim: float = 0.9,
    frames: int = 2,
    lead: float | None = None,
) -> PairMatchEvidence:
    return PairMatchEvidence(
        left_id=left,
        right_id=right,
        similarity=sim,
        matched_frames=frames,
        lead=lead,
        evidence=["same form and submit action"],
    )


class TestPairCriteria:
    def test_accepts_similarity_frames_and_default_lead(self) -> None:
        a, b = sample_attempts()
        pair = pair_attempts(a, b, evidence=strong_evidence(sim=0.85, frames=2))
        assert pair is not None
        assert pair.id == "pair-a-b"
        assert pair.left == "a" and pair.right == "b"
        assert pair.match_similarity == 0.85
        assert pair.confirmed is True
        assert pair.resolved is True
        assert pair.origin is Origin.LIVE_GEMINI
        assert "same form and submit action" in pair.match_evidence
        assert pair.explanation and "First differing outcome" in pair.explanation

    def test_direct_similarity_kwargs_without_evidence_object(self) -> None:
        a, b = sample_attempts()
        pair = pair_attempts(a, b, similarity=0.91, matched_frames=2)
        assert pair is not None
        assert pair.match_similarity == 0.91
        assert "same form" not in (pair.explanation or "")  # no fabricated evidence
        assert pair_attempts(a, b, similarity=0.80, matched_frames=2) is None
        assert pair_attempts(a, b, similarity=0.91, matched_frames=1) is None

    def test_rejects_low_similarity_or_too_few_frames(self) -> None:
        a, b = sample_attempts()
        assert pair_attempts(a, b, evidence=strong_evidence(sim=0.849)) is None
        assert pair_attempts(a, b, evidence=strong_evidence(sim=0.99, frames=1)) is None
        assert pair_attempts(a, b, evidence=None) is None

    def test_lead_threshold_and_ignore_lead(self) -> None:
        a, b = sample_attempts()
        ev = strong_evidence(sim=0.9, lead=0.09)
        assert pair_attempts(a, b, evidence=ev) is None
        ev_ok = strong_evidence(sim=0.9, lead=0.10)
        assert pair_attempts(a, b, evidence=ev_ok) is not None
        pair = pair_attempts(a, b, evidence=ev, ignore_lead=True, confirmed=False)
        assert pair is not None and pair.confirmed is False
        pair2 = pair_attempts(
            a, b, evidence=strong_evidence(sim=0.9), next_candidate_similarity=0.85
        )
        assert pair2 is None
        pair3 = pair_attempts(
            a, b, evidence=strong_evidence(sim=0.9), next_candidate_similarity=0.8
        )
        assert pair3 is not None

    def test_explicit_match_bypasses_similarity_and_lead(self) -> None:
        a, b = sample_attempts()
        ev = PairMatchEvidence(
            left="a", right="b", explicit=True, evidence=["hand-labeled same action"]
        )
        pair = pair_attempts(a, b, evidence=ev)
        assert pair is not None
        assert pair.confirmed is True
        assert pair.origin is Origin.LIVE_GEMINI
        assert pair.match_similarity is None

    def test_rejects_conflicting_context_and_task_mismatch(self) -> None:
        a, b = sample_attempts()
        conflict = PairMatchEvidence(
            left_id="a",
            right_id="b",
            similarity=0.99,
            matched_frames=3,
            explicit=True,
            conflicting_context=True,
            context_reason="different browser window",
        )
        assert pair_attempts(a, b, evidence=conflict) is None
        reason_only = PairMatchEvidence(
            left_id="a",
            right_id="b",
            similarity=0.99,
            explicit=True,
            context_reason="different task",
        )
        assert pair_attempts(a, b, evidence=reason_only) is None
        b_other = b.model_copy(update={"task_tag": "delete_account"})
        assert pair_attempts(a, b_other, evidence=strong_evidence(sim=1.0)) is None

    def test_rejects_missing_anchor_same_attempt_and_ignored(self) -> None:
        a, b = sample_attempts()
        ev = strong_evidence(sim=0.99)
        assert pair_attempts(a, a, evidence=ev) is None
        no_anchor = b.model_copy(update={"anchor_ms": None})
        assert pair_attempts(a, no_anchor, evidence=ev) is None
        ignored = b.model_copy(update={"review_status": "ignored"})
        assert pair_attempts(a, ignored, evidence=ev) is None

    def test_short_key_mapping_accepted(self) -> None:
        ev = PairMatchEvidence.model_validate(
            {"left": "a", "right": "b", "similarity": 0.95, "frame_matches": 3}
        )
        assert ev.left_id == "a" and ev.right_id == "b"
        assert ev.matched_frames == 3


class TestOffsetSemantics:
    def test_canonical_offset_and_difference(self) -> None:
        a, b = sample_attempts()
        pair = pair_attempts(a, b, explicit=True)
        assert pair is not None
        assert pair.offset_ms == 2000
        assert pair.difference_start_ms == 2000 and pair.difference_end_ms == 2000
        assert pair.resolved is True
        # Shared offset semantics: at o, left = left.anchor + o, right = right.anchor + o.
        assert a.anchor_ms + pair.offset_ms == 10000  # error
        assert b.anchor_ms + pair.offset_ms == 28000  # success

    def test_asymmetric_relative_outcomes(self) -> None:
        left = att("a", 0, 14000, 8000, Outcome.ERROR, 11000)  # rel +3000
        right = att("b", 18000, 32000, 26000, Outcome.SUCCESS, 28000)  # rel +2000
        div = compute_divergence(left, right)
        assert div is not None
        assert div.offset_ms == 3000
        assert div.difference_start_ms == 2000
        assert div.difference_end_ms == 3000
        assert div.resolved is True
        # at offset 3000: left is at its error (11000), right is 1000 ms past success.
        assert left.anchor_ms + div.offset_ms == 11000
        assert right.anchor_ms + div.offset_ms == 29000

    def test_same_confirmed_outcome_has_no_divergence_pair(self) -> None:
        a = att("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        b = att("b", 18000, 32000, 26000, Outcome.ERROR, 28000)
        assert compute_divergence(a, b) is None
        assert pair_attempts(a, b, explicit=True) is None
        assert pair_attempts(a, b, evidence=strong_evidence(sim=0.99)) is None

    def test_slower_without_terminal_is_unresolved(self) -> None:
        left = att("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        pending = att("b", 18000, 32000, 26000, Outcome.UNKNOWN, None)
        pair = pair_attempts(left, pending, evidence=strong_evidence(sim=0.95))
        assert pair is not None
        assert pair.resolved is False
        assert pair.confirmed is False
        assert pair.difference_start_ms is None and pair.difference_end_ms is None
        assert pair.offset_ms == 2000  # known terminal relative offset
        # Explicit match keeps confirmed=True even though divergence is unresolved.
        explicit = pair_attempts(left, pending, explicit=True)
        assert explicit is not None and explicit.resolved is False and explicit.confirmed is True

    def test_neither_terminal_unresolved(self) -> None:
        a = att("a", 0, 10000, 5000, Outcome.UNKNOWN, None)
        b = att("b", 12000, 22000, 17000, Outcome.UNKNOWN, None)
        pair = pair_attempts(a, b, explicit=True)
        assert pair is not None
        assert pair.resolved is False
        assert pair.offset_ms == 0

    def test_manual_force_offset(self) -> None:
        a, b = sample_attempts()
        pair = pair_attempts(
            a, b, explicit=True, offset_ms=1500, force_offset=True, allow_same_outcome=True
        )
        assert pair is not None
        assert pair.offset_ms == 1500
        assert pair.difference_start_ms == 2000 and pair.difference_end_ms == 2000


class TestProposePairs:
    def test_proposes_chronological_orientation_and_captions(self) -> None:
        a, b = sample_attempts()
        ev = PairMatchEvidence(
            left_id="b",
            right_id="a",
            similarity=0.93,
            matched_frames=2,
            caption_left="Should attach to a?",
            caption_right="Should attach to b?",
            evidence=["same action"],
        )
        result = propose_pairs([b, a], [ev])
        assert len(result.pairs) == 1
        pair = result.pairs[0]
        # Proposals orient left/right chronologically (a earlier than b).
        assert pair.left == "a" and pair.right == "b"
        assert pair.offset_ms == 2000
        assert pair.caption_left == "Should attach to a?"
        assert pair.caption_right == "Should attach to b?"
        assert result.rejected == []

    def test_ambiguous_lead_returns_suggestions_not_pairs(self) -> None:
        a = att("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        b = att("b", 16000, 30000, 24000, Outcome.ERROR, 26000)
        c = att("c", 32000, 48000, 40000, Outcome.SUCCESS, 42000)
        ev_a = PairMatchEvidence(left_id="a", right_id="c", similarity=0.91, matched_frames=2)
        ev_b = PairMatchEvidence(left_id="b", right_id="c", similarity=0.89, matched_frames=2)
        result = propose_pairs([a, b, c], [ev_a, ev_b])
        assert result.pairs == []
        assert {p.left for p in result.suggestions} == {"a", "b"}
        assert all(p.confirmed is False and p.resolved is True for p in result.suggestions)

    def test_near_below_threshold_competitor_still_reduces_lead(self) -> None:
        a = att("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        b = att("b", 16000, 30000, 24000, Outcome.ERROR, 26000)
        c = att("c", 32000, 48000, 40000, Outcome.SUCCESS, 42000)
        # C-A 0.90 vs C-B 0.84: B is below threshold but still the next candidate,
        # so the lead is only 0.06 (< 0.10) and nothing is auto-paired.
        ev_a = PairMatchEvidence(left_id="a", right_id="c", similarity=0.90, matched_frames=2)
        ev_b = PairMatchEvidence(left_id="b", right_id="c", similarity=0.84, matched_frames=2)
        result = propose_pairs([a, b, c], [ev_a, ev_b])
        assert result.pairs == []
        assert any(p.left == "a" and p.right == "c" for p in result.suggestions)

    def test_same_outcome_candidates_rejected_and_not_paired(self) -> None:
        a = att("a", 0, 14000, 8000, Outcome.ERROR, 10000)
        b = att("b", 16000, 30000, 24000, Outcome.ERROR, 26000)
        ev = PairMatchEvidence(left_id="a", right_id="b", similarity=0.99, matched_frames=2)
        result = propose_pairs([a, b], [ev])
        assert result.pairs == []
        assert result.suggestions == []
        assert any("same confirmed terminal outcome" in r["reason"] for r in result.rejected)

    def test_conflicting_context_rejected(self) -> None:
        a, b = sample_attempts()
        ev = PairMatchEvidence(
            left_id="a",
            right_id="b",
            similarity=0.99,
            matched_frames=2,
            conflicting_context=True,
            context_reason="different dialog",
        )
        result = propose_pairs([a, b], [ev])
        assert result.pairs == [] and result.suggestions == []
        assert result.rejected[0]["reason"] == "different dialog"

    def test_explicit_evidence_pairs_without_similarity(self) -> None:
        a, b = sample_attempts()
        ev = PairMatchEvidence(left_id="a", right_id="b", explicit=True, evidence=["hand-labeled"])
        result = propose_pairs([a, b], [ev])
        assert len(result.pairs) == 1
        assert result.pairs[0].confirmed is True

    def test_no_evidence_no_invented_pair(self) -> None:
        a, b = sample_attempts()
        assert propose_pairs([a, b], []).pairs == []
