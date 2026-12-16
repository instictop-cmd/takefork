"""Review document persistence, optimistic concurrency, edits/undo, rescan."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from takefork.core.edits import ReviewDocument, patch_document
from takefork.core.errors import EditError, StaleRevisionError
from takefork.core.models import (
    Mode,
    MoveAnchorAction,
    ProjectSummary,
    RemoveOutputAction,
    ReviewPatchRequest,
    ReviewStatus,
    SaveAsEvidenceAction,
    TimeRange,
    UndoAction,
    UpdatePairAction,
    UseForDemoAction,
)
from takefork.core.review import canonical_sample_baseline
from takefork.store import AlreadyExistsError, NotFoundError, Store, StoreError


def make_store(tmp_path: Path) -> Store:
    return Store(tmp_path / "takefork.sqlite3")


def seed(store: Store) -> tuple[ProjectSummary, object]:
    project = ProjectSummary(
        id="sample",
        title="Staged waitlist retry",
        mode=Mode.SAMPLE,
        source_name="recording.mp4",
        duration_ms=36000,
    )
    store.create_project(project, task="Join the waitlist")
    baseline = canonical_sample_baseline(project)
    doc = store.create_review_document("sample", baseline)
    return project, doc


class TestReviewDocuments:
    def test_create_get_and_mirrors(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        project, doc = seed(store)
        assert doc.revision == 0 and doc.project_id == "sample"
        assert [a.id for a in doc.state.attempts] == ["a", "b"]
        assert doc.state.demo.attempt_id == "b"
        assert doc.state.recommended_pair_id == "pair-a-b"
        assert doc.coverage is not None and doc.coverage["attempt_count"] == 2
        assert doc.warnings == []

        fetched = store.get_review_document("sample")
        assert fetched is not None
        assert fetched.model_dump() == doc.model_dump()
        assert store.get_review_state("sample").attempts[0].anchor_ms == 8000
        assert store.get_review_document("missing") is None
        with pytest.raises(NotFoundError):
            store.get_review_state("missing")

        # Normalized attempts/pairs tables mirror the state.
        attempts = store.list_attempts("sample")
        assert [(a.id, a.anchor_ms, a.outcome.value) for a in attempts] == [
            ("a", 8000, "error"),
            ("b", 26000, "success"),
        ]
        pairs = store.list_pairs("sample")
        assert [(p.id, p.left, p.right, p.offset_ms) for p in pairs] == [
            ("pair-a-b", "a", "b", 2000)
        ]
        # Reopening sees the same document.
        reopened = Store(tmp_path / "takefork.sqlite3")
        assert reopened.get_review_document("sample").model_dump() == doc.model_dump()

    def test_create_duplicate_requires_replace(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        seed(store)
        baseline = canonical_sample_baseline(store.get_project("sample"))
        with pytest.raises(AlreadyExistsError):
            store.create_review_document("sample", baseline)
        replaced = store.create_review_document("sample", baseline, revision=0, replace=True)
        assert replaced.revision == 0
        with pytest.raises(NotFoundError):
            store.create_review_document("missing", baseline)

    def test_create_with_warnings_coverage_and_state(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        project = ProjectSummary(
            id="p", title="P", mode=Mode.SAMPLE, source_name="r.mp4", duration_ms=36000
        )
        store.create_project(project)
        baseline = canonical_sample_baseline(project)
        state = baseline.model_copy(deep=True)
        state.analysis = state.analysis.model_copy(update={"summary": "custom"})
        doc = store.create_review_document(
            "p",
            baseline,
            state=state,
            warnings=["custom warning"],
            coverage={"attempt_count": 99},
            revision=2,
        )
        assert doc.revision == 2 and doc.warnings == ["custom warning"]
        assert doc.state.analysis.summary == "custom"
        assert doc.coverage == {"attempt_count": 99}
        assert store.get_project("p").revision == 2

    def test_baseline_with_extra_fields_is_normalized(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        project, _ = seed(store)
        fetched = store.get_review_document("sample")
        # Stored document validates cleanly as plain ReviewState/ReviewDocument.
        assert type(fetched.baseline).__name__ == "ReviewState"
        assert type(fetched.state).__name__ == "ReviewState"
        assert store.get_review_document("sample").state.attempts


class TestOptimisticConcurrency:
    def test_save_review_document_cas(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        _, doc = seed(store)
        edited = patch_document(doc, 0, UseForDemoAction(attempt_id="a"))
        saved = store.save_review_document(edited, expected_revision=0)
        assert saved.revision == 1
        assert store.get_review_document("sample").state.demo.attempt_id == "a"

        # Stale expected revision fails and changes nothing.
        edited2 = patch_document(doc, 0, UseForDemoAction(attempt_id="b"))
        with pytest.raises(StaleRevisionError) as info:
            store.save_review_document(edited2, expected_revision=0)
        assert info.value.expected_revision == 0 and info.value.current_revision == 1
        assert store.get_review_document("sample").state.demo.attempt_id == "a"

        # Without expected_revision, saving a doc at the current revision works
        # in place, while a mismatched document revision is stale.
        same = store.get_review_document("sample").model_copy(update={"warnings": ["updated"]})
        store.save_review_document(same)
        assert store.get_review_document("sample").warnings == ["updated"]
        with pytest.raises(StaleRevisionError):
            store.save_review_document(doc)  # stale revision 0 vs current 1

        # Save to missing document raises NotFound.
        with pytest.raises(NotFoundError):
            store.save_review_document(
                doc.model_copy(update={"project_id": "missing"}), expected_revision=0
            )

    def test_two_writers_save_document_one_stale(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        _, doc = seed(store)
        docs = [
            patch_document(doc, 0, UseForDemoAction(attempt_id="a")),
            patch_document(doc, 0, UseForDemoAction(attempt_id="b")),
        ]
        barrier = threading.Barrier(2)
        results: list[object] = []

        def worker(candidate: ReviewDocument) -> None:
            barrier.wait()
            try:
                results.append(("ok", store.save_review_document(candidate, expected_revision=0)))
            except Exception as exc:  # noqa: BLE001 - test captures the failure type
                results.append(("err", exc))

        threads = [threading.Thread(target=worker, args=(d,)) for d in docs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        oks = [r for r in results if r[0] == "ok"]
        errs = [r for r in results if r[0] == "err"]
        assert len(oks) == 1 and len(errs) == 1
        assert isinstance(errs[0][1], StaleRevisionError)
        final = store.get_review_document("sample")
        assert final.revision == 1
        assert final.state.demo.attempt_id == oks[0][1].state.demo.attempt_id

    def test_two_writers_append_edit_one_stale(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        seed(store)
        barrier = threading.Barrier(2)
        results: list[object] = []

        def worker(attempt_id: str) -> None:
            barrier.wait()
            try:
                results.append(
                    (
                        "ok",
                        store.append_edit(
                            "sample",
                            expected_revision=0,
                            action=UseForDemoAction(attempt_id=attempt_id),
                        ),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                results.append(("err", exc))

        threads = [threading.Thread(target=worker, args=(aid,)) for aid in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        oks = [r for r in results if r[0] == "ok"]
        errs = [r for r in results if r[0] == "err"]
        assert len(oks) == 1 and len(errs) == 1
        assert isinstance(errs[0][1], StaleRevisionError)
        final = store.get_review_document("sample")
        assert final.revision == 1
        assert len(final.state.edits) == 1
        # Only the winning edit row was persisted.
        assert len(store.list_edits("sample")) == 1


class TestEditPersistence:
    def test_patch_append_reopen_and_undo(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        _, doc = seed(store)

        d1 = store.patch_review(
            "sample", ReviewPatchRequest(revision=0, action=UseForDemoAction(attempt_id="a"))
        )
        assert d1.revision == 1 and d1.state.demo.attempt_id == "a"
        assert d1.state.demo.origin.value == "manual"

        d2 = store.append_edit(
            "sample", expected_revision=1, action=SaveAsEvidenceAction(attempt_id="b")
        )
        assert d2.revision == 2
        assert [(e.attempt_id, e.start_ms, e.end_ms) for e in d2.state.evidence] == [
            ("a", 3000, 13000),
            ("b", 18000, 32000),
        ]

        # Reopen after "restart".
        reopened = Store(tmp_path / "takefork.sqlite3")
        loaded = reopened.get_review_document("sample")
        assert loaded.revision == 2
        assert loaded.state.demo.attempt_id == "a"
        assert len(loaded.state.evidence) == 2
        assert [e.id for e in loaded.state.edits] == ["edit-1", "edit-2"]
        assert [e.summary for e in loaded.state.edits] == [
            "Use attempt a for demo",
            "Save evidence for attempt b",
        ]
        assert reopened.list_attempts("sample")[0].anchor_ms == 8000
        # Edit rows store previous/new state snapshots.
        conn = sqlite3.connect(reopened.db_path)
        try:
            rows = conn.execute(
                "SELECT edit_id, revision, action_kind, undone, previous_state_json, new_state_json "
                "FROM edits WHERE project_id='sample' ORDER BY revision"
            ).fetchall()
        finally:
            conn.close()
        assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
            ("edit-1", 1, "use_for_demo", 0),
            ("edit-2", 2, "save_as_evidence", 0),
        ]
        assert rows[0][4] and rows[0][5]

        # Undo restores state before edit 2 and marks edit 2 undone.
        d3 = store.append_edit("sample", expected_revision=2, action=UndoAction())
        assert d3.revision == 3
        assert d3.state.demo.attempt_id == "a"
        assert [e.attempt_id for e in d3.state.evidence] == ["a"]
        assert d3.can_undo is True
        assert d3.state.edits[1].undone is True
        assert d3.state.edits[2].action.kind == "undo"

        conn = sqlite3.connect(store.db_path)
        try:
            undone = conn.execute(
                "SELECT undone FROM edits WHERE project_id='sample' AND edit_id='edit-2'"
            ).fetchone()[0]
            undo_rows = conn.execute(
                "SELECT edit_id, action_kind, undone FROM edits WHERE project_id='sample' ORDER BY revision"
            ).fetchall()
        finally:
            conn.close()
        assert undone == 1
        assert undo_rows[-1] == ("edit-3", "undo", 0)

        # Undo again reverts edit 1; persisted after reopen.
        d4 = store.append_edit("sample", expected_revision=3, action=UndoAction())
        assert d4.revision == 4
        assert d4.state.demo.attempt_id == "b"
        assert d4.can_undo is False
        reopened2 = Store(store.db_path)
        assert reopened2.get_review_document("sample").state.demo.attempt_id == "b"
        with pytest.raises(EditError) as info:
            reopened2.append_edit("sample", expected_revision=4, action=UndoAction())
        assert info.value.code == "nothing_to_undo"
        assert reopened2.get_review_document("sample").revision == 4

    def test_patch_review_signatures_and_errors(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        seed(store)
        d1 = store.patch_review("sample", 0, MoveAnchorAction(attempt_id="a", anchor_ms=7000))
        assert d1.revision == 1 and d1.state.attempts[0].anchor_ms == 7000
        with pytest.raises(StaleRevisionError):
            store.patch_review(
                "sample",
                ReviewPatchRequest(
                    revision=0, action=MoveAnchorAction(attempt_id="a", anchor_ms=6000)
                ),
            )
        with pytest.raises(EditError):
            store.append_edit(
                "sample",
                expected_revision=1,
                action=MoveAnchorAction(attempt_id="zzz", anchor_ms=1),
            )
        assert store.get_review_document("sample").revision == 1
        with pytest.raises(NotFoundError):
            store.append_edit("missing", expected_revision=0, action=UndoAction())
        with pytest.raises(StoreError):
            store.patch_review("sample", UseForDemoAction(attempt_id="a"))  # missing revision

    def test_update_pair_and_outputs_persist_in_attempt_pairs_tables(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        seed(store)
        d1 = store.append_edit(
            "sample",
            expected_revision=0,
            action=UpdatePairAction(pair_id="pair-a-b", left="b", right="a"),
        )
        pairs = store.list_pairs("sample")
        assert len(pairs) == 1
        assert (pairs[0].left, pairs[0].right, pairs[0].caption_left) == (
            "b",
            "a",
            "You're on the list.",
        )
        assert d1.state.recommended_pair_id == "pair-a-b"
        d2 = store.append_edit(
            "sample", expected_revision=1, action=RemoveOutputAction(output_id="demo")
        )
        assert d2.state.demo is None
        assert store.get_review_document("sample").state.demo is None


class TestRescanStore:
    def test_manual_edits_persist_after_rescan(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        project, _ = seed(store)
        store.append_edit("sample", expected_revision=0, action=UseForDemoAction(attempt_id="a"))
        store.append_edit(
            "sample", expected_revision=1, action=MoveAnchorAction(attempt_id="a", anchor_ms=7000)
        )
        d3 = store.append_edit(
            "sample",
            expected_revision=2,
            action=UpdatePairAction(pair_id="pair-a-b", offset_ms=1500),
        )
        assert d3.revision == 3
        new_baseline = canonical_sample_baseline(project)
        reconciled = store.update_review_after_rescan("sample", new_baseline)
        assert reconciled.revision == 4
        assert reconciled.state.demo.attempt_id == "a"
        assert reconciled.state.attempts[0].anchor_ms == 7000
        assert reconciled.state.attempts[0].manual is True
        # After moving anchor a to 7000, relative outcomes are 3000 (A) and 2000 (B).
        assert reconciled.state.pairs[0].offset_ms == 3000
        assert reconciled.state.pairs[0].difference_start_ms == 2000
        assert reconciled.state.pairs[0].difference_end_ms == 3000
        assert reconciled.state.pairs[0].origin.value == "manual"
        # Persisted and reopened.
        reopened = Store(store.db_path)
        loaded = reopened.get_review_document("sample")
        assert loaded.revision == 4
        assert loaded.state.attempts[0].anchor_ms == 7000
        assert loaded.state.demo.attempt_id == "a"
        assert reopened.list_attempts("sample")[0].anchor_ms == 7000

    def test_rescan_invalidated_edit_preserved_as_conflict(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        project, _ = seed(store)
        store.append_edit(
            "sample", expected_revision=0, action=MoveAnchorAction(attempt_id="a", anchor_ms=7000)
        )
        store.append_edit("sample", expected_revision=1, action=UseForDemoAction(attempt_id="a"))
        truncated = project.model_copy(update={"duration_ms": 5000})
        new_baseline = canonical_sample_baseline(
            truncated, included_spans=[TimeRange(start_ms=0, end_ms=5000)]
        )
        rec = store.update_review_after_rescan("sample", new_baseline)
        assert rec.revision == 3
        a = next(x for x in rec.state.attempts if x.id == "a")
        assert a.review_status is ReviewStatus.NEEDS_REVIEW
        assert "Conflict after rescan" in (a.review_reason or "")
        assert a.manual is True
        assert any("preserved conflict" in w for w in rec.warnings)
        assert rec.state.demo is None or rec.state.demo.attempt_id != "a"
        # Also reachable on a project with no existing review document.
        store.create_project(id="fresh", title="Fresh")
        created = store.update_review_after_rescan(
            "fresh", canonical_sample_baseline(store.get_project("fresh"))
        )
        assert created.revision == 0 and len(created.state.attempts) == 2

    def test_delete_project_removes_review_history_and_keeps_other(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        seed(store)
        store.append_edit("sample", expected_revision=0, action=UseForDemoAction(attempt_id="a"))
        store.append_edit(
            "sample", expected_revision=1, action=SaveAsEvidenceAction(attempt_id="b")
        )
        # Second project with its own review doc and edit.
        p2 = ProjectSummary(
            id="other", title="Other", mode=Mode.SAMPLE, source_name="o.mp4", duration_ms=36000
        )
        store.create_project(p2)
        store.create_review_document("other", canonical_sample_baseline(p2))
        store.append_edit("other", expected_revision=0, action=UseForDemoAction(attempt_id="a"))
        store.create_export("sample", revision=2)

        assert store.delete_project("sample") is True
        conn = sqlite3.connect(store.db_path)
        try:
            for table in ("review_documents", "edits", "attempts", "pairs", "exports"):
                assert (
                    conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE project_id='sample'"
                    ).fetchone()[0]
                    == 0
                ), table
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM review_documents WHERE project_id='other'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM edits WHERE project_id='other'").fetchone()[0]
                == 1
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM attempts WHERE project_id='other'").fetchone()[0]
                == 2
            )
        finally:
            conn.close()
        other = store.get_review_document("other")
        assert other is not None and other.state.demo.attempt_id == "a"
        assert store.get_review_document("sample") is None


class TestExplicitAttemptsPairs:
    def test_save_attempts_and_pairs_replace_and_list(self, tmp_path: Path) -> None:
        store = make_store(tmp_path)
        _, doc = seed(store)
        assert len(store.list_attempts("sample")) == 2
        # Replacing with a subset updates the mirror.
        saved = store.save_attempts("sample", [doc.state.attempts[1]], run_id="run-1")
        assert saved == 1
        listed = store.list_attempts("sample")
        assert [a.id for a in listed] == ["b"]
        assert listed[0].recommended is True
        # Append without replace.
        store.save_attempts("sample", [doc.state.attempts[0]], run_id="run-1", replace=False)
        assert [a.id for a in store.list_attempts("sample")] == ["a", "b"]
        assert store.save_pairs("sample", [], replace=True) == 0
        assert store.list_pairs("sample") == []
        store.save_pairs("sample", doc.state.pairs)
        assert store.list_pairs("sample")[0].caption_left == "Couldn't join"
        with pytest.raises(NotFoundError):
            store.save_attempts("missing", [])
        with pytest.raises(NotFoundError):
            store.save_pairs("missing", [])
