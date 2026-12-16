"""Review derivation edge cases and rescan reconciliation (T09)."""

from __future__ import annotations

from takefork.core.edits import patch_document
from takefork.core.models import (
    CreateAttemptAction,
    MergeAction,
    Mode,
    MoveAnchorAction,
    NeedsReviewAction,
    Observation,
    Origin,
    ProjectSummary,
    RemoveOutputAction,
    ReviewStatus,
    SaveAsEvidenceAction,
    SplitAction,
    TimeRange,
    UndoAction,
    UpdatePairAction,
    UseForDemoAction,
)
from takefork.core.review import (
    baseline_document,
    canonical_sample_baseline,
    derive_review,
    document_from_review_state,
    reconcile_after_rescan,
)


def project(duration: int = 36000, mode: Mode = Mode.SAMPLE) -> ProjectSummary:
    return ProjectSummary(
        id="sample",
        title="Staged waitlist retry",
        mode=mode,
        source_name="recording.mp4",
        duration_ms=duration,
    )


def base_doc():
    return baseline_document(canonical_sample_baseline(project()))


def step(doc, action):
    return patch_document(doc, doc.revision, action)


def attempt(doc, attempt_id: str):
    return next(a for a in doc.state.attempts if a.id == attempt_id)


class TestDeriveReviewEdgeCases:
    def test_no_observations_no_hints(self) -> None:
        baseline = derive_review(project=project(10000, Mode.LIVE), observations=[])
        assert baseline.attempts == []
        assert baseline.pairs == []
        assert baseline.demo is None
        assert baseline.evidence == []
        assert any("No attempts detected" in w for w in baseline.warnings)
        assert baseline.analysis.status.value == "not_started"
        assert baseline.coverage.observation_count == 0

    def test_excluded_spans_complement_and_unscanned_coverage(self) -> None:
        obs = [
            Observation(
                id="o1",
                run_id="run-9",
                pts_ms=1000,
                question_id="error",
                probability=0.95,
            ),
            Observation(
                id="o2",
                run_id="run-9",
                pts_ms=1250,
                question_id="error",
                probability=0.96,
            ),
            Observation(
                id="o3",
                run_id="run-9",
                pts_ms=5000,
                question_id="error",
                probability=0.95,
            ),
        ]
        baseline = derive_review(
            project=project(10000, Mode.LIVE),
            observations=obs,
            included_spans=[
                TimeRange(start_ms=0, end_ms=4000),
                TimeRange(start_ms=6000, end_ms=10000),
            ],
            unscanned_spans=[TimeRange(start_ms=6000, end_ms=8000)],
            skipped_intervals=[TimeRange(start_ms=2000, end_ms=2500)],
        )
        assert [(s.start_ms, s.end_ms) for s in baseline.excluded_spans] == [(4000, 6000)]
        assert [(s.start_ms, s.end_ms) for s in baseline.unscanned_spans] == [(6000, 8000)]
        # scanned = included minus unscanned and skipped.
        assert [(s.start_ms, s.end_ms) for s in baseline.analysis.scanned_spans] == [
            (0, 2000),
            (2500, 4000),
            (8000, 10000),
        ]
        # No start/action anchors -> outcome-only attempt needs review, no outputs.
        assert len(baseline.attempts) == 1
        assert baseline.attempts[0].review_status is ReviewStatus.NEEDS_REVIEW
        assert baseline.demo is None and baseline.evidence == []
        assert baseline.analysis.run_id == "run-9"

    def test_auto_pair_from_match_evidence(self) -> None:
        # Minimal error + success attempts with clear observations.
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
        obs = [
            Observation(
                id=f"o{i}",
                run_id="r",
                pts_ms=pts,
                question_id=q,
                probability=p,
            )
            for i, (q, pts, p) in enumerate(rows)
        ]
        from takefork.core.pairing import PairMatchEvidence

        evidence = PairMatchEvidence(
            left_id="a", right_id="b", similarity=0.91, matched_frames=2, evidence=["same action"]
        )
        baseline = derive_review(
            project=project(24000, Mode.LIVE),
            observations=obs,
            task_tag="submit",
            match_evidence=[evidence],
        )
        assert len(baseline.pairs) == 1
        pair = baseline.pairs[0]
        assert (pair.id, pair.left, pair.right, pair.offset_ms) == ("pair-a-b", "a", "b", 2000)
        assert pair.confirmed is True and pair.resolved is True
        assert baseline.recommended_pair_id == "pair-a-b"
        assert baseline.demo is not None and baseline.demo.attempt_id == "b"
        assert [e.attempt_id for e in baseline.evidence] == ["a"]

    def test_document_from_review_state(self) -> None:
        baseline = canonical_sample_baseline(project())
        doc = document_from_review_state(baseline, project_id="sample")
        assert doc.project_id == "sample"
        assert doc.revision == 0
        assert len(doc.state.attempts) == 2


class TestReconcileValid:
    def test_rescan_preserves_manual_decisions(self) -> None:
        doc = base_doc()
        doc = step(doc, UseForDemoAction(attempt_id="a"))
        doc = step(doc, MoveAnchorAction(attempt_id="a", anchor_ms=7000))
        doc = step(
            doc,
            CreateAttemptAction(start_ms=33000, end_ms=35500, anchor_ms=34000, outcome="success"),
        )
        doc = step(doc, SplitAction(attempt_id="b", at_ms=25000))
        doc = step(doc, NeedsReviewAction(attempt_id="b", needs_review=True, reason="check cut"))
        doc = step(doc, UpdatePairAction(left="a", right="c", offset_ms=1000))

        new_baseline = canonical_sample_baseline(project())
        reconciled = reconcile_after_rescan(new_baseline, doc)
        assert reconciled.revision == doc.revision + 1
        assert reconciled.state.revision == reconciled.revision
        assert reconciled.can_undo is False
        assert reconciled.snapshots == []
        assert len(reconciled.edits) == len(doc.edits)  # history retained
        # Effective state matches manual decisions.
        assert [
            (a.id, a.start_ms, a.end_ms, a.anchor_ms, a.outcome.value)
            for a in reconciled.state.attempts
        ] == [
            ("a", 0, 14000, 7000, "error"),
            ("b", 18000, 25000, None, "unknown"),
            ("d", 25000, 32000, 26000, "success"),
            ("c", 33000, 35500, 34000, "success"),
        ]
        assert attempt(reconciled, "a").manual is True
        assert attempt(reconciled, "c").manual is True
        assert attempt(reconciled, "b").review_status is ReviewStatus.NEEDS_REVIEW
        assert attempt(reconciled, "b").review_reason == "check cut"
        assert reconciled.state.demo is not None
        assert (
            reconciled.state.demo.attempt_id,
            reconciled.state.demo.start_ms,
            reconciled.state.demo.end_ms,
        ) == (
            "a",
            0,
            14000,
        )
        assert [(e.id, e.attempt_id, e.start_ms, e.end_ms) for e in reconciled.state.evidence] == [
            ("evidence-a", "a", 2000, 13000)
        ]
        pair = reconciled.state.pairs[0]
        assert (pair.id, pair.left, pair.right) == ("pair-a-c", "a", "c")
        assert pair.origin is Origin.MANUAL
        assert reconciled.warnings == []
        # Undo is disabled after a rescan (baseline changed).
        assert reconciled.state.can_undo is False

    def test_rescan_suppresses_removed_demo_evidence_and_unpaired(self) -> None:
        doc = base_doc()
        doc = step(doc, RemoveOutputAction(output_id="demo"))
        doc = step(doc, RemoveOutputAction(output_id="evidence-a"))
        doc = step(doc, UpdatePairAction(pair_id="pair-a-b", unpair=True))
        reconciled = reconcile_after_rescan(canonical_sample_baseline(project()), doc)
        assert reconciled.state.demo is None  # user removed demo
        assert reconciled.state.evidence == []  # user removed evidence
        assert reconciled.state.pairs == []  # user unpaired
        assert reconciled.state.recommended_pair_id is None

    def test_manual_pair_survives_and_is_recomputed(self) -> None:
        doc = base_doc()
        doc = step(doc, UpdatePairAction(pair_id="pair-a-b", offset_ms=1500))
        rec = reconcile_after_rescan(canonical_sample_baseline(project()), doc)
        pair = rec.state.pairs[0]
        assert pair.id == "pair-a-b" and pair.origin is Origin.MANUAL
        # Recompute from outcome anchors: 2000 (canonical) after rescan.
        assert pair.offset_ms == 2000
        assert pair.resolved is True and pair.confirmed is True
        assert pair.caption_left == "Couldn't join"
        assert pair.caption_right == "You're on the list."


class TestReconcileConflicts:
    def test_invalidated_manual_attempt_becomes_preserved_conflict(self) -> None:
        doc = base_doc()
        doc = step(
            doc,
            CreateAttemptAction(start_ms=33000, end_ms=35500, anchor_ms=34000, outcome="success"),
        )
        # Read-only manual split produces a second manual attempt beyond 30s too.
        doc = step(doc, SplitAction(attempt_id="b", at_ms=25000))
        doc = step(doc, UpdatePairAction(left="a", right="c"))
        truncated_project = project(30000)
        new_baseline = canonical_sample_baseline(
            truncated_project, included_spans=[TimeRange(start_ms=0, end_ms=30000)]
        )
        rec = reconcile_after_rescan(new_baseline, doc)
        by_id = {a.id: a for a in rec.state.attempts}
        # d (25000..32000) and c (33000..35500) are outside the new included span.
        assert by_id["d"].review_status is ReviewStatus.NEEDS_REVIEW
        assert "Conflict after rescan" in (by_id["d"].review_reason or "")
        assert by_id["c"].review_status is ReviewStatus.NEEDS_REVIEW
        assert "Conflict after rescan" in (by_id["c"].review_reason or "")
        assert by_id["c"].manual is True
        assert any("preserved conflict after rescan for attempt 'c'" in w for w in rec.warnings)
        # Conflicting manual pair is preserved but unresolved.
        assert rec.state.pairs
        for pair in rec.state.pairs:
            if "c" in (pair.left, pair.right) or "d" in (pair.left, pair.right):
                assert pair.resolved is False and pair.confirmed is False
                assert "Conflict after rescan" in (pair.explanation or "")
        # No output may reference a conflict attempt.
        conflict_ids = {"c", "d"}
        if rec.state.demo is not None:
            assert rec.state.demo.attempt_id not in conflict_ids
        assert all(e.attempt_id not in conflict_ids for e in rec.state.evidence)

    def test_invalidated_manual_output_marks_attempt_conflict(self) -> None:
        doc = base_doc()
        doc = step(doc, RemoveOutputAction(output_id="demo"))
        doc = step(doc, SaveAsEvidenceAction(attempt_id="b"))
        output = next(e for e in doc.state.evidence if e.attempt_id == "b")
        assert (output.start_ms, output.end_ms) == (18000, 32000)
        assert output.origin is Origin.MANUAL
        # New baseline clips b at 30 s, invalidating the saved 32 s evidence range.
        new_baseline = canonical_sample_baseline(
            project(30000), included_spans=[TimeRange(start_ms=0, end_ms=30000)]
        )
        rec = reconcile_after_rescan(new_baseline, doc)
        b = attempt(rec, "b")
        assert b.review_status is ReviewStatus.NEEDS_REVIEW
        assert "manual evidence output range is no longer valid" in (b.review_reason or "")
        assert all(e.attempt_id != "b" for e in rec.state.evidence)
        assert any("preserved conflict after rescan for attempt 'b'" in w for w in rec.warnings)

    def test_conflicting_manual_split_and_merge_range_preserved(self) -> None:
        doc = base_doc()
        # Manual attempt whose range spans an excluded gap in the new baseline.
        doc = step(
            doc,
            CreateAttemptAction(
                start_ms=13000, end_ms=19000, anchor_ms=14000, outcome="error", outcome_ms=15000
            ),
        )
        new_baseline = canonical_sample_baseline(
            project(36000),
            included_spans=[
                TimeRange(start_ms=0, end_ms=14000),
                TimeRange(start_ms=18000, end_ms=36000),
            ],
        )
        rec = reconcile_after_rescan(new_baseline, doc)
        conflict = attempt(rec, "c")
        assert conflict.review_status is ReviewStatus.NEEDS_REVIEW
        assert "Conflict after rescan" in (conflict.review_reason or "")
        assert (conflict.start_ms, conflict.end_ms) == (13000, 19000)


class TestReconcileManualAttemptsReplacement:
    def test_same_id_manual_attempt_overrides_rescanned_attempt(self) -> None:
        doc = base_doc()
        doc = step(doc, MoveAnchorAction(attempt_id="a", anchor_ms=7000))
        doc = step(doc, NeedsReviewAction(attempt_id="b", needs_review=True, reason="manual hold"))
        rec = reconcile_after_rescan(canonical_sample_baseline(project()), doc)
        by_id = {a.id: a for a in rec.state.attempts}
        assert by_id["a"].anchor_ms == 7000
        assert by_id["a"].manual is True
        assert by_id["b"].review_status is ReviewStatus.NEEDS_REVIEW
        assert by_id["b"].review_reason == "manual hold"
        assert len(rec.state.attempts) == 2

    def test_manual_merge_supersedes_contained_baseline_attempt(self) -> None:
        doc = base_doc()
        doc = step(doc, MergeAction(attempt_ids=["a", "b"]))
        rec = reconcile_after_rescan(canonical_sample_baseline(project()), doc)
        assert [a.id for a in rec.state.attempts] == ["a"]
        merged = rec.state.attempts[0]
        assert (merged.start_ms, merged.end_ms) == (0, 32000)
        assert merged.manual is True

    def test_reconcile_with_plain_review_state(self) -> None:
        doc = base_doc()
        state = step(doc, UseForDemoAction(attempt_id="a")).state
        rec = reconcile_after_rescan(canonical_sample_baseline(project()), state)
        assert rec.state.demo is not None and rec.state.demo.attempt_id == "a"

    def test_undo_not_available_after_rescan_until_new_edit(self) -> None:
        doc = base_doc()
        rec = reconcile_after_rescan(canonical_sample_baseline(project()), doc)
        assert rec.can_undo is False
        assert rec.state.revision == rec.revision
        # A new edit after rescan establishes a fresh undo stack.
        d2 = patch_document(rec, rec.revision, UseForDemoAction(attempt_id="a"))
        assert d2.can_undo is True
        d3 = patch_document(d2, d2.revision, UndoAction())
        assert d3.state.demo.attempt_id == "b"
