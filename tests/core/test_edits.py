"""Reversible edit semantics: state transitions, validation, undo, revision."""

from __future__ import annotations

import pytest

from takefork.core.edits import (
    ReviewDocument,
    apply_edit,
    patch_document,
    summarize_action,
)
from takefork.core.errors import EditError, StaleRevisionError
from takefork.core.models import (
    CreateAttemptAction,
    IgnoreAction,
    MarkOutcomeAction,
    MergeAction,
    Mode,
    MoveAnchorAction,
    NeedsReviewAction,
    Origin,
    Outcome,
    ProjectSummary,
    RemoveOutputAction,
    ReviewStatus,
    SaveAsEvidenceAction,
    SetRangeAction,
    SplitAction,
    TimeRange,
    UndoAction,
    UpdatePairAction,
    UseForDemoAction,
)
from takefork.core.review import baseline_document, canonical_sample_baseline


def base_doc() -> ReviewDocument:
    project = ProjectSummary(
        id="sample",
        title="Staged waitlist retry",
        mode=Mode.SAMPLE,
        source_name="recording.mp4",
        duration_ms=36000,
    )
    return baseline_document(canonical_sample_baseline(project))


def apply(doc: ReviewDocument, action: object) -> ReviewDocument:
    return patch_document(doc, doc.revision, action)  # type: ignore[arg-type]


def attempt(doc: ReviewDocument, attempt_id: str):
    return next(a for a in doc.state.attempts if a.id == attempt_id)


class TestRevisionAndStale:
    def test_each_patch_increments_revision_and_stale_fails(self) -> None:
        doc = base_doc()
        assert doc.revision == 0
        d1 = apply(doc, UseForDemoAction(attempt_id="a"))
        assert d1.revision == 1
        assert d1.state.revision == 1
        assert len(d1.state.edits) == 1 and d1.state.edits[0].revision == 1
        # Original document is not mutated.
        assert doc.revision == 0 and doc.state.demo.attempt_id == "b"

    def test_stale_revision_raises_and_changes_nothing(self) -> None:
        doc = apply(base_doc(), UseForDemoAction(attempt_id="a"))
        before = doc.model_dump()
        with pytest.raises(StaleRevisionError) as info:
            patch_document(doc, 0, UseForDemoAction(attempt_id="b"))
        assert info.value.code == "stale_revision"
        assert info.value.expected_revision == 0 and info.value.current_revision == 1
        assert doc.model_dump() == before

    def test_invalid_action_dict_raises_edit_error(self) -> None:
        doc = base_doc()
        with pytest.raises(EditError):
            patch_document(doc, 0, {"kind": "use_for_demo"})  # missing attempt_id
        with pytest.raises(EditError):
            patch_document(doc, 0, {"kind": "not_a_real_action", "attempt_id": "a"})

    def test_unknown_attempt_raises_typed_error(self) -> None:
        doc = base_doc()
        with pytest.raises(EditError) as info:
            apply(doc, UseForDemoAction(attempt_id="zzz"))
        assert info.value.code == "unknown_attempt"

    def test_apply_edit_alone_keeps_revision_and_history(self) -> None:
        doc = base_doc()
        state = apply_edit(doc.state, UseForDemoAction(attempt_id="a"))
        assert state.revision == 0
        assert state.demo.attempt_id == "a"
        assert state.edits == []


class TestOutputEdits:
    def test_use_for_demo_sets_manual_output_and_unchanged_preserves_origin(self) -> None:
        doc = base_doc()
        d1 = apply(doc, UseForDemoAction(attempt_id="a"))
        demo = d1.state.demo
        assert demo is not None
        assert (demo.id, demo.attempt_id, demo.start_ms, demo.end_ms) == ("demo", "a", 0, 14000)
        assert demo.filename == "demo.mp4" and demo.label == "Clean demo"
        assert demo.origin is Origin.MANUAL
        # Re-selecting the same attempt/range keeps the existing output origin.
        d2 = apply(d1, UseForDemoAction(attempt_id="a"))
        assert d2.state.demo.origin is Origin.MANUAL
        # Selecting b when demo already b (baseline origin) is unchanged.
        d3 = apply(base_doc(), UseForDemoAction(attempt_id="b"))
        assert d3.state.demo.origin is Origin.SAMPLE_HAND_LABELED

    def test_save_as_evidence_error_range_and_canonical_filename(self) -> None:
        doc = base_doc()
        # Canonical evidence for a already exists with baseline origin; saving
        # it manually keeps filename/range and marks origin manual.
        d1 = apply(doc, SaveAsEvidenceAction(attempt_id="a"))
        ev_a = next(e for e in d1.state.evidence if e.attempt_id == "a")
        assert (ev_a.filename, ev_a.start_ms, ev_a.end_ms) == (
            "evidence/attempt-a.mp4",
            3000,
            13000,
        )
        assert ev_a.origin is Origin.MANUAL
        # Saving evidence for success attempt b uses its full clamped range.
        d2 = apply(d1, SaveAsEvidenceAction(attempt_id="b"))
        assert [(e.attempt_id, e.start_ms, e.end_ms, e.filename) for e in d2.state.evidence] == [
            ("a", 3000, 13000, "evidence/attempt-a.mp4"),
            ("b", 18000, 32000, "evidence/attempt-b.mp4"),
        ]
        ev_b = next(e for e in d2.state.evidence if e.attempt_id == "b")
        assert ev_b.origin is Origin.MANUAL and ev_b.label == "Bug clip"

    def test_save_as_evidence_replaces_existing_for_attempt(self) -> None:
        doc = apply(base_doc(), SaveAsEvidenceAction(attempt_id="a"))
        d2 = apply(doc, SaveAsEvidenceAction(attempt_id="a"))
        assert len([e for e in d2.state.evidence if e.attempt_id == "a"]) == 1

    def test_remove_output(self) -> None:
        doc = base_doc()
        d1 = apply(doc, RemoveOutputAction(output_id="demo"))
        assert d1.state.demo is None
        d2 = apply(d1, RemoveOutputAction(output_id="evidence-a"))
        assert d2.state.evidence == []
        with pytest.raises(EditError) as info:
            apply(d2, RemoveOutputAction(output_id="evidence-a"))
        assert info.value.code == "unknown_output"

    def test_use_for_demo_on_ignored_rejected(self) -> None:
        doc = apply(base_doc(), IgnoreAction(attempt_id="a"))
        with pytest.raises(EditError) as info:
            apply(doc, UseForDemoAction(attempt_id="a"))
        assert info.value.code == "attempt_ignored"


class TestReviewFlags:
    def test_needs_review_toggle(self) -> None:
        doc = base_doc()
        d1 = apply(doc, NeedsReviewAction(attempt_id="b", needs_review=True, reason="check"))
        b = attempt(d1, "b")
        assert b.review_status is ReviewStatus.NEEDS_REVIEW
        assert b.review_reason == "check"
        assert b.manual is True and b.recommended is False
        assert b.rank is None and b.rank_score is None
        # Demo output is not silently removed by a review flag.
        assert d1.state.demo.attempt_id == "b"
        d2 = apply(d1, NeedsReviewAction(attempt_id="b", needs_review=False))
        b2 = attempt(d2, "b")
        assert b2.review_status is ReviewStatus.OK and b2.review_reason is None
        assert b2.manual is True

    def test_needs_review_default_reason(self) -> None:
        d1 = apply(base_doc(), NeedsReviewAction(attempt_id="a", needs_review=True))
        a = attempt(d1, "a")
        assert a.review_status is ReviewStatus.NEEDS_REVIEW
        assert a.review_reason == "Marked needs review by user"

    def test_ignore_removes_pairs_demo_evidence_and_unignore(self) -> None:
        doc = base_doc()
        d1 = apply(doc, IgnoreAction(attempt_id="a", ignored=True))
        a = attempt(d1, "a")
        assert a.review_status is ReviewStatus.IGNORED
        assert a.manual is True
        assert d1.state.pairs == []
        assert d1.state.recommended_pair_id is None
        assert [e.attempt_id for e in d1.state.evidence] == []
        assert d1.state.demo is not None and d1.state.demo.attempt_id == "b"
        # Ignoring the demo attempt removes the demo output too.
        d2 = apply(doc, IgnoreAction(attempt_id="b", ignored=True))
        assert d2.state.demo is None
        assert [e.attempt_id for e in d2.state.evidence] == ["a"]
        assert d2.state.pairs == []
        # Unignore restores status but not outputs/pairs (undo does that).
        d3 = apply(d1, IgnoreAction(attempt_id="a", ignored=False))
        a3 = attempt(d3, "a")
        assert a3.review_status is ReviewStatus.OK and a3.review_reason is None
        assert d3.state.pairs == []


class TestSplit:
    def test_split_at_anchor_moves_anchor_outcome_to_right(self) -> None:
        doc = base_doc()
        d = apply(doc, SplitAction(attempt_id="a", at_ms=8000))
        by_id = {a.id: a for a in d.state.attempts}
        assert [a.id for a in d.state.attempts] == ["a", "c", "b"]
        left, right = by_id["a"], by_id["c"]
        assert (left.start_ms, left.end_ms, left.anchor_ms, left.outcome, left.outcome_ms) == (
            0,
            8000,
            None,
            Outcome.UNKNOWN,
            None,
        )
        assert left.review_status is ReviewStatus.NEEDS_REVIEW
        assert left.manual is True and left.origin is Origin.MANUAL
        assert (right.start_ms, right.end_ms, right.anchor_ms, right.outcome, right.outcome_ms) == (
            8000,
            14000,
            8000,
            Outcome.ERROR,
            10000,
        )
        assert right.evidence_range == TimeRange(start_ms=8000, end_ms=13000)
        assert right.manual is True and right.origin is Origin.MANUAL
        # Pairs touching the split id are invalidated; evidence spanning the
        # split point is dropped; the demo on b is untouched.
        assert d.state.pairs == []
        assert d.state.recommended_pair_id is None
        assert d.state.evidence == []
        assert d.state.demo is not None and d.state.demo.attempt_id == "b"

    def test_split_outside_anchor_keeps_left_complete(self) -> None:
        doc = base_doc()
        d = apply(doc, SplitAction(attempt_id="a", at_ms=13000))
        left, right = attempt(d, "a"), attempt(d, "c")
        assert (left.start_ms, left.end_ms, left.anchor_ms, left.outcome, left.outcome_ms) == (
            0,
            13000,
            8000,
            Outcome.ERROR,
            10000,
        )
        assert left.review_status is ReviewStatus.OK
        assert left.evidence_range == TimeRange(start_ms=3000, end_ms=13000)
        assert (right.start_ms, right.end_ms, right.outcome, right.anchor_ms) == (
            13000,
            14000,
            Outcome.UNKNOWN,
            None,
        )
        assert right.review_status is ReviewStatus.NEEDS_REVIEW
        # Evidence output range still fits inside the left part and survives.
        ev = next(e for e in d.state.evidence if e.attempt_id == "a")
        assert (ev.start_ms, ev.end_ms) == (3000, 13000)

    def test_split_validations(self) -> None:
        doc = base_doc()
        for bad in (0, 14000, 15000):
            with pytest.raises(EditError):
                apply(doc, SplitAction(attempt_id="a", at_ms=bad))
        # Schema-invalid input passed as a payload still becomes typed EditError.
        with pytest.raises(EditError):
            patch_document(doc, 0, {"kind": "split", "attempt_id": "a", "at_ms": -1})
        with pytest.raises(EditError):
            apply(doc, SplitAction(attempt_id="zzz", at_ms=5000))

    def test_split_rejects_ranges_across_excluded_gap(self) -> None:
        doc = base_doc().model_copy(
            update={
                "state": base_doc().state.model_copy(
                    update={
                        "included_spans": [
                            TimeRange(start_ms=0, end_ms=5000),
                            TimeRange(start_ms=6000, end_ms=36000),
                        ]
                    }
                )
            }
        )
        # at_ms=5500 is inside the excluded gap -> new ranges invalid.
        with pytest.raises(EditError):
            apply(doc, SplitAction(attempt_id="a", at_ms=5500))


class TestMerge:
    def test_merge_adjacent_attempts(self) -> None:
        doc = base_doc()
        d = apply(doc, MergeAction(attempt_ids=["b", "a"]))
        assert [a.id for a in d.state.attempts] == ["a"]
        merged = d.state.attempts[0]
        assert (
            merged.start_ms,
            merged.end_ms,
            merged.anchor_ms,
            merged.outcome,
            merged.outcome_ms,
        ) == (
            0,
            32000,
            26000,
            Outcome.SUCCESS,
            28000,
        )
        assert merged.manual is True and merged.origin is Origin.MANUAL
        assert merged.review_status is ReviewStatus.OK
        assert merged.evidence_range is None
        assert d.state.pairs == []
        assert d.state.recommended_pair_id is None
        # Outputs referencing merged attempts are reassigned when still in range.
        assert d.state.demo is not None
        assert (d.state.demo.attempt_id, d.state.demo.start_ms, d.state.demo.end_ms) == (
            "a",
            18000,
            32000,
        )
        ev = next(e for e in d.state.evidence if e.id == "evidence-a")
        assert ev.attempt_id == "a" and (ev.start_ms, ev.end_ms) == (3000, 13000)

    def test_merge_validations(self) -> None:
        doc = base_doc()
        with pytest.raises(EditError):
            apply(doc, MergeAction(attempt_ids=["a", "a"]))
        with pytest.raises(EditError):
            apply(doc, MergeAction(attempt_ids=["a", "zzz"]))
        # Create a third attempt and place it chronologically between a and b
        # by shrinking? a ends at 14000; create c at 14000-15000 -> ordering a,c,b.
        d2 = apply(
            doc,
            CreateAttemptAction(
                start_ms=14000,
                end_ms=15000,
                anchor_ms=14500,
                outcome="error",
                outcome_ms=14700,
            ),
        )
        # c is after a and before b -> merging a and b is no longer adjacent.
        with pytest.raises(EditError) as info:
            apply(d2, MergeAction(attempt_ids=["a", "b"]))
        assert info.value.code == "not_adjacent"
        # Merging adjacent a and c is allowed.
        d3 = apply(d2, MergeAction(attempt_ids=["a", "c"]))
        assert [a.id for a in d3.state.attempts] == ["a", "b"]

    def test_merge_rejects_crossing_excluded_span(self) -> None:
        doc = base_doc()
        state = doc.state.model_copy(
            update={
                "included_spans": [
                    TimeRange(start_ms=0, end_ms=14000),
                    TimeRange(start_ms=18000, end_ms=36000),
                ]
            }
        )
        doc2 = doc.model_copy(update={"state": state})
        with pytest.raises(EditError) as info:
            apply(doc2, MergeAction(attempt_ids=["a", "b"]))
        assert info.value.code == "excluded_range"


class TestAnchorRangeOutcome:
    def test_move_anchor_updates_evidence_and_pair(self) -> None:
        doc = base_doc()
        d = apply(doc, MoveAnchorAction(attempt_id="a", anchor_ms=7000))
        a = attempt(d, "a")
        assert a.anchor_ms == 7000
        assert a.manual is True and a.origin is Origin.MANUAL
        assert a.evidence_range == TimeRange(start_ms=2000, end_ms=13000)
        ev = next(e for e in d.state.evidence if e.attempt_id == "a")
        assert (ev.start_ms, ev.end_ms) == (2000, 13000)
        # Pair divergence recomputed: A rel = 3000, B rel = 2000.
        pair = d.state.pairs[0]
        assert pair.offset_ms == 3000
        assert (pair.difference_start_ms, pair.difference_end_ms) == (2000, 3000)
        assert pair.resolved is True

    def test_move_anchor_validations(self) -> None:
        doc = base_doc()
        with pytest.raises(EditError):
            apply(doc, MoveAnchorAction(attempt_id="a", anchor_ms=14001))
        with pytest.raises(EditError):
            patch_document(doc, 0, {"kind": "move_anchor", "attempt_id": "a", "anchor_ms": -1})

    def test_set_range_updates_outputs_and_validation(self) -> None:
        doc = base_doc()
        d = apply(doc, SetRangeAction(attempt_id="a", start_ms=1000, end_ms=12000))
        a = attempt(d, "a")
        assert (a.start_ms, a.end_ms) == (1000, 12000)
        assert a.evidence_range == TimeRange(start_ms=3000, end_ms=12000)
        assert a.manual is True and a.origin is Origin.MANUAL
        ev = next(e for e in d.state.evidence if e.attempt_id == "a")
        assert (ev.start_ms, ev.end_ms) == (3000, 12000)
        # Demo follows its attempt range.
        d2 = apply(doc, SetRangeAction(attempt_id="b", start_ms=19000, end_ms=31000))
        assert d2.state.demo is not None
        assert (d2.state.demo.start_ms, d2.state.demo.end_ms) == (19000, 31000)
        assert d2.state.demo.origin is Origin.MANUAL
        # Invalid ranges: excludes anchor, excludes outcome, empty, bad order.
        with pytest.raises(EditError):
            apply(doc, SetRangeAction(attempt_id="a", start_ms=9000, end_ms=12000))
        with pytest.raises(EditError):
            apply(doc, SetRangeAction(attempt_id="a", start_ms=1000, end_ms=9000))
        with pytest.raises(EditError):
            apply(doc, SetRangeAction(attempt_id="a", start_ms=5000, end_ms=5000))
        with pytest.raises(EditError):
            patch_document(
                doc, 0, {"kind": "set_range", "attempt_id": "a", "start_ms": -10, "end_ms": 12000}
            )

    def test_set_range_rejects_excluded_span(self) -> None:
        doc = base_doc()
        state = doc.state.model_copy(
            update={"included_spans": [TimeRange(start_ms=0, end_ms=12000)]}
        )
        doc2 = doc.model_copy(update={"state": state})
        # 12000..14000 is outside included spans.
        with pytest.raises(EditError) as info:
            apply(doc2, SetRangeAction(attempt_id="a", start_ms=1000, end_ms=14000))
        assert info.value.code == "excluded_range"

    def test_mark_outcome_updates_review_pairs_and_evidence(self) -> None:
        doc = base_doc()
        # Mark a as success -> outcomes agree -> divergence pair removed.
        d = apply(doc, MarkOutcomeAction(attempt_id="a", outcome="success", outcome_ms=11000))
        a = attempt(d, "a")
        assert a.outcome is Outcome.SUCCESS and a.outcome_ms == 11000
        assert a.review_status is ReviewStatus.OK and a.review_reason is None
        assert a.manual is True and a.origin is Origin.MANUAL
        assert a.evidence_range is None
        assert d.state.pairs == [] and d.state.recommended_pair_id is None
        # Mark unknown -> needs review.
        d2 = apply(d, MarkOutcomeAction(attempt_id="a", outcome="unknown"))
        a2 = attempt(d2, "a")
        assert a2.outcome is Outcome.UNKNOWN and a2.outcome_ms is None
        assert a2.review_status is ReviewStatus.NEEDS_REVIEW
        # Mark error on b with explicit time inside range -> pair removed (both error).
        d3 = apply(doc, MarkOutcomeAction(attempt_id="b", outcome="error", outcome_ms=29000))
        b3 = attempt(d3, "b")
        assert b3.outcome is Outcome.ERROR and b3.outcome_ms == 29000
        assert d3.state.pairs == []
        # Invalid outcome time outside range raises.
        with pytest.raises(EditError):
            apply(doc, MarkOutcomeAction(attempt_id="a", outcome="error", outcome_ms=15000))
        # Changing outcome without a time clears the old outcome time and
        # forces review (existing b was success@28000).
        d4 = apply(doc, MarkOutcomeAction(attempt_id="b", outcome="error"))
        b4 = attempt(d4, "b")
        assert b4.outcome is Outcome.ERROR and b4.outcome_ms is None
        assert b4.review_status is ReviewStatus.NEEDS_REVIEW
        assert "Outcome time not set" in (b4.review_reason or "")
        # Marking the same outcome again without a time keeps the known time.
        d5 = apply(doc, MarkOutcomeAction(attempt_id="a", outcome="error"))
        a5 = attempt(d5, "a")
        assert a5.outcome_ms == 10000 and a5.review_status is ReviewStatus.OK

    def test_mark_outcome_on_unanchored_attempt_needs_review(self) -> None:
        doc = apply(base_doc(), CreateAttemptAction(start_ms=2000, end_ms=6000, outcome="success"))
        created = next(a for a in doc.state.attempts if a.manual)
        d = apply(
            doc,
            MarkOutcomeAction(attempt_id=created.id, outcome="error", outcome_ms=4000),
        )
        updated = attempt(d, created.id)
        assert updated.anchor_ms is None
        assert updated.review_status is ReviewStatus.NEEDS_REVIEW
        assert "without an action anchor" in (updated.review_reason or "")


class TestCreateAttempt:
    def test_create_manual_attempt(self) -> None:
        doc = base_doc()
        d = apply(
            doc,
            CreateAttemptAction(
                start_ms=33000,
                end_ms=35500,
                anchor_ms=34000,
                outcome="success",
                outcome_ms=34500,
                note="manual fallback",
            ),
        )
        assert [a.id for a in d.state.attempts] == ["a", "b", "c"]
        c = attempt(d, "c")
        assert (c.start_ms, c.end_ms, c.anchor_ms, c.outcome, c.outcome_ms) == (
            33000,
            35500,
            34000,
            Outcome.SUCCESS,
            34500,
        )
        assert c.manual is True and c.origin is Origin.MANUAL
        assert c.review_status is ReviewStatus.OK
        assert "manual fallback" in (c.explanation or "")
        # Task tag inherited from existing attempts; no outputs auto-created.
        assert c.task_tag == "join the waitlist"
        assert d.state.demo.attempt_id == "b"
        assert len(d.state.evidence) == 1

    def test_create_error_attempt_derives_evidence_range(self) -> None:
        doc = base_doc()
        d = apply(
            doc,
            CreateAttemptAction(
                start_ms=33000,
                end_ms=36000,
                anchor_ms=34000,
                outcome="error",
                outcome_ms=35000,
            ),
        )
        c = attempt(d, "c")
        assert c.evidence_range == TimeRange(start_ms=33000, end_ms=36000)

    def test_create_validations(self) -> None:
        doc = base_doc()
        with pytest.raises(EditError):
            apply(doc, CreateAttemptAction(start_ms=1000, end_ms=1000, outcome="success"))
        with pytest.raises(EditError):
            apply(doc, CreateAttemptAction(start_ms=35000, end_ms=37000, outcome="success"))
        with pytest.raises(EditError):
            apply(
                doc,
                CreateAttemptAction(start_ms=1000, end_ms=5000, anchor_ms=6000, outcome="success"),
            )
        with pytest.raises(EditError):
            apply(
                doc,
                CreateAttemptAction(
                    start_ms=1000, end_ms=5000, anchor_ms=2000, outcome="error", outcome_ms=9000
                ),
            )


class TestUpdatePair:
    def test_flip_sides_swaps_captions(self) -> None:
        d = apply(base_doc(), UpdatePairAction(pair_id="pair-a-b", left="b", right="a"))
        pair = d.state.pairs[0]
        assert (pair.id, pair.left, pair.right) == ("pair-a-b", "b", "a")
        assert pair.offset_ms == 2000
        assert pair.caption_left == "You're on the list."
        assert pair.caption_right == "Couldn't join"
        assert pair.origin is Origin.MANUAL
        assert pair.confirmed is True
        assert pair.resolved is True

    def test_offset_validation_and_bounds(self) -> None:
        doc = base_doc()
        d = apply(doc, UpdatePairAction(pair_id="pair-a-b", offset_ms=1000))
        pair = d.state.pairs[0]
        assert pair.offset_ms == 1000
        assert pair.difference_start_ms == 2000 and pair.difference_end_ms == 2000
        # Intersecting relative range upper bound = min(6000, 6000).
        d_hi = apply(doc, UpdatePairAction(pair_id="pair-a-b", offset_ms=6000))
        assert d_hi.state.pairs[0].offset_ms == 6000
        with pytest.raises(EditError) as info:
            apply(doc, UpdatePairAction(pair_id="pair-a-b", offset_ms=6001))
        assert info.value.code == "invalid_offset"
        with pytest.raises(EditError):
            patch_document(doc, 0, {"kind": "update_pair", "pair_id": "pair-a-b", "offset_ms": -1})

    def test_unpair(self) -> None:
        d = apply(base_doc(), UpdatePairAction(pair_id="pair-a-b", unpair=True))
        assert d.state.pairs == []
        assert d.state.recommended_pair_id is None
        with pytest.raises(EditError) as info:
            apply(d, UpdatePairAction(pair_id="pair-a-b", unpair=True))
        assert info.value.code == "unknown_pair"

    def test_create_new_pair_and_rejections(self) -> None:
        doc = apply(
            base_doc(),
            CreateAttemptAction(
                start_ms=32000,
                end_ms=36000,
                anchor_ms=33000,
                outcome="error",
                outcome_ms=34000,
            ),
        )
        # Default confirmed True for a user edit, origin manual.
        d = apply(doc, UpdatePairAction(left="b", right="c"))
        new_pair = next(p for p in d.state.pairs if {p.left, p.right} == {"b", "c"})
        assert new_pair.id == "pair-b-c"
        assert new_pair.origin is Origin.MANUAL
        assert new_pair.confirmed is True
        # b success, c error -> resolved differing outcomes.
        assert new_pair.resolved is True
        assert new_pair.offset_ms == 2000  # b rel 2000, c rel 1000 -> max 2000
        assert (new_pair.difference_start_ms, new_pair.difference_end_ms) == (1000, 2000)

        with pytest.raises(EditError):
            apply(doc, UpdatePairAction(left="a", right="a"))
        with pytest.raises(EditError):
            apply(doc, UpdatePairAction(left="a", right="zzz"))
        with pytest.raises(EditError):
            apply(doc, UpdatePairAction(pair_id="nope", offset_ms=0))
        with pytest.raises(EditError):
            apply(doc, UpdatePairAction())

        # Ignored attempt cannot be paired.
        ignored = apply(doc, IgnoreAction(attempt_id="c", ignored=True))
        with pytest.raises(EditError) as info:
            apply(ignored, UpdatePairAction(left="b", right="c"))
        assert info.value.code == "attempt_ignored"

        # Users may deliberately pair attempts from different task tags
        # ("keep separate, request pairing by the user"); automatic pairing
        # still refuses mismatched tags.
        tagged = apply(
            doc,
            CreateAttemptAction(
                start_ms=3000,
                end_ms=4000,
                anchor_ms=3200,
                outcome="error",
                outcome_ms=3300,
                task_tag="other",
            ),
        )
        other = next(a for a in tagged.state.attempts if a.task_tag == "other")
        manual_cross = apply(tagged, UpdatePairAction(left="b", right=other.id))
        cross_pair = next(
            p for p in manual_cross.state.pairs if {p.left, p.right} == {"b", other.id}
        )
        assert cross_pair.origin is Origin.MANUAL and cross_pair.confirmed is True

    def test_manual_pair_same_outcome_allowed_unresolved(self) -> None:
        doc = apply(
            base_doc(),
            CreateAttemptAction(
                start_ms=32000,
                end_ms=36000,
                anchor_ms=33000,
                outcome="error",
                outcome_ms=34000,
            ),
        )
        d = apply(doc, UpdatePairAction(left="a", right="c"))
        pair = next(p for p in d.state.pairs if {p.left, p.right} == {"a", "c"})
        # Both are errors: manual pair kept unresolved, no divergence interval.
        assert pair.resolved is False
        assert pair.difference_start_ms is None and pair.difference_end_ms is None
        assert pair.confirmed is True

    def test_pair_needs_anchors(self) -> None:
        doc = apply(
            base_doc(), CreateAttemptAction(start_ms=33000, end_ms=35500, outcome="success")
        )
        created = next(a for a in doc.state.attempts if a.manual)
        with pytest.raises(EditError) as info:
            apply(doc, UpdatePairAction(left="b", right=created.id))
        assert info.value.code == "missing_anchor"


class TestUndo:
    def test_undo_restores_exact_prior_state_and_increments_revision(self) -> None:
        doc = base_doc()
        d1 = apply(doc, UseForDemoAction(attempt_id="a"))
        d2 = apply(d1, MarkOutcomeAction(attempt_id="b", outcome="error", outcome_ms=29000))
        d3 = apply(d2, UndoAction())
        assert d3.revision == 3
        # Exact effective state before d2's edit (i.e. d1's state), except
        # revision/history bookkeeping.
        assert attempt(d3, "b").outcome is Outcome.SUCCESS
        assert d3.state.pairs and d3.state.pairs[0].id == "pair-a-b"
        assert d3.state.demo.attempt_id == "a"
        assert d3.state.evidence and d3.state.evidence[0].attempt_id == "a"
        assert d3.state.edits[-2].undone is True
        assert d3.state.edits[-1].action.kind == "undo"
        assert d3.state.edits[-1].undone is False
        assert d3.state.edits[-1].revision == 3
        assert d3.state.can_undo is True  # edit 1 remains undoable
        # Undo again restores state before edit 1 (original baseline).
        d4 = apply(d3, UndoAction())
        assert d4.revision == 4
        assert d4.state.demo.attempt_id == "b"
        assert attempt(d4, "b").outcome is Outcome.SUCCESS
        assert d4.state.can_undo is False
        assert all(event.undone for event in d4.state.edits if event.action.kind != "undo")

    def test_cannot_undo_an_undo(self) -> None:
        doc = base_doc()
        d1 = apply(doc, UseForDemoAction(attempt_id="a"))
        d2 = apply(d1, UndoAction())
        assert d2.state.can_undo is False
        with pytest.raises(EditError) as info:
            apply(d2, UndoAction())
        assert info.value.code == "nothing_to_undo"
        # A new edit after undo can itself be undone, restoring the post-undo state.
        d3 = apply(d2, SaveAsEvidenceAction(attempt_id="b"))
        d4 = apply(d3, UndoAction())
        assert d4.revision == 4
        assert attempt(d4, "a").manual is False  # the undone demo edit stays undone
        assert d4.state.can_undo is False
        assert d4.state.edits[-1].action.kind == "undo"

    def test_undo_from_fresh_document_raises(self) -> None:
        with pytest.raises(EditError) as info:
            apply(base_doc(), UndoAction())
        assert info.value.code == "nothing_to_undo"

    def test_edit_events_have_actor_timestamp_summary(self) -> None:
        doc = base_doc()
        d = patch_document(
            doc, 0, UseForDemoAction(attempt_id="a"), actor="alice", now="2026-12-16T10:00:00.000Z"
        )
        event = d.state.edits[0]
        assert event.id == "edit-1" and event.revision == 1
        assert event.actor == "alice"
        assert event.created_at == "2026-12-16T10:00:00.000Z"
        assert event.summary == "Use attempt a for demo"
        assert event.undone is False

    def test_summaries_cover_all_actions(self) -> None:
        assert "Split" in summarize_action(SplitAction(attempt_id="a", at_ms=4000))
        assert "Merge" in summarize_action(MergeAction(attempt_ids=["a", "b"]))
        assert "Unpair" in summarize_action(UpdatePairAction(pair_id="p", unpair=True))
        assert "Undo" in summarize_action(UndoAction())
        assert "Remove output" in summarize_action(RemoveOutputAction(output_id="demo"))

    def test_snapshot_previous_state_exact(self) -> None:
        doc = base_doc()
        d1 = apply(doc, SplitAction(attempt_id="a", at_ms=8000))
        snapshot = next(s for s in d1.snapshots if s.edit_id == "edit-1")
        assert snapshot.previous_state.model_dump() == doc.state.model_dump()
        assert snapshot.new_state.model_dump() == d1.state.model_dump()
        d2 = apply(d1, UndoAction())
        # Restored state matches the pre-split baseline except history fields.
        restored = d2.state.model_dump(exclude={"revision", "edits", "can_undo"})
        original = doc.state.model_dump(exclude={"revision", "edits", "can_undo"})
        assert restored == original


def test_apply_edit_undo_with_previous_state() -> None:
    doc = base_doc()
    d1 = apply(doc, UseForDemoAction(attempt_id="a"))
    restored = apply_edit(d1.state, UndoAction(), previous_state=doc.state)
    assert restored.demo.attempt_id == "b"
    assert restored.demo.origin is Origin.SAMPLE_HAND_LABELED
