from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from takefork import paths
from takefork.core.models import (
    GEMINI_MODEL,
    AnalysisInfo,
    AnalysisStatus,
    Attempt,
    EditEvent,
    ManifestOutput,
    MarkOutcomeAction,
    Mode,
    Origin,
    Outcome,
    OutputSpec,
    Pair,
    PortableManifest,
    ProjectSummary,
    ReviewState,
    ReviewStatus,
    TimeRange,
    Usage,
)
from takefork.media.errors import InvalidMediaRequestError, UnsafeOutputPathError
from takefork.media.manifest import (
    build_manifest,
    build_portable_manifest,
    manifest_from_review,
    manifest_to_json,
    validate_output_relpath,
)
from takefork.media.report import (
    build_report,
    format_offset,
    format_range,
    format_timecode,
    markdown_link,
    md_escape,
)


def _sample_meta() -> dict:
    meta_path = paths.sample_data_dir() / "sample_meta.json"
    if meta_path.is_file():
        return json.loads(meta_path.read_text(encoding="utf-8"))
    return {
        "project_title": "Staged waitlist retry",
        "task": "Join the waitlist",
        "success_cue": "A confirmation says I joined",
        "pair": {
            "id": "pair-a-b",
            "caption_left": "Couldn't join",
            "caption_right": "You're on the list.",
            "match_similarity": 0.96,
            "match_evidence": ["same waitlist submit action"],
        },
        "attempts": {
            "a": {
                "evidence_label": "Couldn't join. Try again.",
                "explanation": "",
                "uncertainty": "",
            },
            "b": {"evidence_label": "You're on the list.", "explanation": "", "uncertainty": ""},
        },
    }


def canonical_review(*, include_explanations: bool = True) -> ReviewState:
    meta = _sample_meta()
    pair_meta = meta["pair"]
    attempt_a_meta = meta["attempts"]["a"]
    attempt_b_meta = meta["attempts"]["b"]

    def attempt(
        attempt_id: str,
        start: int,
        end: int,
        anchor: int,
        outcome: Outcome,
        outcome_ms: int,
        meta_entry: dict,
        recommended: bool,
        rank: int,
    ) -> Attempt:
        return Attempt(
            id=attempt_id,
            start_ms=start,
            end_ms=end,
            anchor_ms=anchor,
            outcome=outcome,
            outcome_ms=outcome_ms,
            review_status=ReviewStatus.OK,
            recommended=recommended,
            origin=Origin.SAMPLE_HAND_LABELED,
            rank=rank,
            rank_score=0.92 if recommended else 0.4,
            evidence_label=meta_entry.get("evidence_label") if include_explanations else None,
            explanation=meta_entry.get("explanation") if include_explanations else None,
            uncertainty=meta_entry.get("uncertainty") if include_explanations else None,
        )

    pair = Pair(
        id=pair_meta.get("id", "pair-a-b"),
        left="a",
        right="b",
        offset_ms=2000,
        difference_start_ms=2000,
        difference_end_ms=2000,
        match_similarity=pair_meta.get("match_similarity"),
        match_evidence=list(pair_meta.get("match_evidence") or []),
        confirmed=True,
        origin=Origin.SAMPLE_HAND_LABELED,
        caption_left=pair_meta.get("caption_left"),
        caption_right=pair_meta.get("caption_right"),
    )
    return ReviewState(
        project=ProjectSummary(
            id="sample",
            title=meta.get("project_title", "Staged waitlist retry"),
            mode=Mode.SAMPLE,
            source_name="recording.mp4",
            duration_ms=36000,
            width=1280,
            height=720,
            fps=30.0,
            analysis_status=AnalysisStatus.COMPLETE,
            origin=Origin.SAMPLE_HAND_LABELED,
        ),
        origin=Origin.SAMPLE_HAND_LABELED,
        revision=0,
        mode=Mode.SAMPLE,
        analysis=AnalysisInfo(
            run_id="sample-fixture",
            status=AnalysisStatus.COMPLETE,
            model=GEMINI_MODEL,
            usage=Usage(requests=4, retries=1, input_tokens=12000, output_tokens=None),
            scanned_spans=[TimeRange(start_ms=0, end_ms=36000)],
        ),
        included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        excluded_spans=[],
        unscanned_spans=[],
        attempts=[
            attempt("a", 0, 14000, 8000, Outcome.ERROR, 10000, attempt_a_meta, False, 2),
            attempt("b", 18000, 32000, 26000, Outcome.SUCCESS, 28000, attempt_b_meta, True, 1),
        ],
        pairs=[pair],
        recommended_pair_id="pair-a-b",
        demo=OutputSpec(
            id="demo-b",
            kind="demo",
            attempt_id="b",
            start_ms=18000,
            end_ms=32000,
            filename="demo.mp4",
            label="Clean demo",
            origin=Origin.SAMPLE_HAND_LABELED,
        ),
        evidence=[
            OutputSpec(
                id="evidence-a",
                kind="evidence",
                attempt_id="a",
                start_ms=3000,
                end_ms=13000,
                filename="evidence/attempt-a.mp4",
                label="Bug clip",
                origin=Origin.SAMPLE_HAND_LABELED,
            )
        ],
        source_url="/v1/projects/sample/source",
    )


def test_canonical_manifest_matches_bundled_example():
    review = canonical_review()
    manifest = manifest_from_review(review)
    data = manifest.model_dump(mode="json")
    manifest_path = paths.sample_data_dir() / "manifest.json"
    if manifest_path.is_file():
        expected = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert data == expected
    assert list(data) == ["schema_version", "origin", "duration_ms", "attempts", "pair", "outputs"]
    assert data["origin"] == "sample_hand_labeled"
    assert data["duration_ms"] == 36000
    assert data["pair"] == {"left": "a", "right": "b", "offset_ms": 2000}
    assert data["outputs"] == [
        {"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]},
        {"file": "evidence/attempt-a.mp4", "source": "a", "range_ms": [3000, 13000]},
    ]
    text = manifest_to_json(manifest)
    assert text == manifest_to_json(manifest_from_review(review))
    assert text.endswith("\n")
    assert str(Path.cwd()) not in text
    assert "Join the waitlist" not in text  # task text is not included by default
    assert manifest_from_review(review) == manifest
    assert build_manifest is manifest_from_review
    assert build_portable_manifest is manifest_from_review


def test_manifest_multiple_evidence_and_custom_names():
    review = canonical_review()
    review.demo = OutputSpec(
        id="demo-b",
        kind="demo",
        attempt_id="b",
        start_ms=18000,
        end_ms=32000,
        filename="clean/demo-final.mp4",
        label="Clean demo",
    )
    review.evidence = [
        OutputSpec(
            id="ev-a",
            kind="evidence",
            attempt_id="a",
            start_ms=3000,
            end_ms=13000,
            filename="evidence/attempt-a.mp4",
            label="Bug clip",
        ),
        OutputSpec(
            id="ev-c",
            kind="evidence",
            attempt_id="c",
            start_ms=5000,
            end_ms=9000,
            filename="evidence/attempt-c extra.mp4",
            label="Second bug clip",
        ),
        OutputSpec(
            id="ev-disabled",
            kind="evidence",
            attempt_id="d",
            start_ms=0,
            end_ms=1000,
            filename="evidence/disabled.mp4",
            label="Disabled",
            enabled=False,
        ),
    ]
    manifest = manifest_from_review(review)
    assert [output.file for output in manifest.outputs] == [
        "clean/demo-final.mp4",
        "evidence/attempt-a.mp4",
        "evidence/attempt-c extra.mp4",
    ]
    assert [output.source for output in manifest.outputs] == ["b", "a", "c"]
    assert [output.range_ms for output in manifest.outputs] == [
        [18000, 32000],
        [3000, 13000],
        [5000, 9000],
    ]
    # Empty OutputSpec filename falls back to the canonical derived name.
    review.evidence = [
        OutputSpec(
            id="ev",
            kind="evidence",
            attempt_id="z",
            start_ms=1000,
            end_ms=2000,
            filename="",
            label="",
        )
    ]
    fallback = manifest_from_review(review)
    assert [output.file for output in fallback.outputs] == [
        "clean/demo-final.mp4",
        "evidence/attempt-z.mp4",
    ]


def test_manifest_pair_selection_and_no_pair():
    review = canonical_review()
    second = Pair(
        id="pair-alt",
        left="b",
        right="a",
        offset_ms=500,
        confirmed=True,
        origin=Origin.MANUAL,
    )
    review.pairs = [review.pairs[0], second]
    review.recommended_pair_id = "pair-alt"
    manifest = manifest_from_review(review)
    assert manifest.pair.model_dump() == {"left": "b", "right": "a", "offset_ms": 500}

    review.recommended_pair_id = None
    manifest = manifest_from_review(review)
    assert manifest.pair.left == "a"  # fallback to the first pair

    review.pairs = []
    review.recommended_pair_id = None
    manifest = manifest_from_review(review)
    assert manifest.pair is None
    review.demo = None
    review.evidence = []
    empty = manifest_from_review(review)
    assert empty.outputs == []
    assert empty.attempts and empty.pair is None


def test_manifest_outputs_override_and_invalid_entries():
    review = canonical_review()
    manifest = manifest_from_review(
        review,
        outputs=[
            {
                "kind": "demo",
                "file": "only/demo.mp4",
                "attempt_id": "b",
                "start_ms": 18000,
                "end_ms": 32000,
            },
            {"kind": "report", "file": "report.md"},
        ],
    )
    assert [output.model_dump() for output in manifest.outputs] == [
        {"file": "only/demo.mp4", "source": "b", "range_ms": [18000, 32000]}
    ]
    # Explicit empty outputs (report/manifest-only export) stays empty.
    empty_export = manifest_from_review(review, outputs=[])
    assert empty_export.outputs == []
    # Omitting outputs derives them from the review.
    derived = manifest_from_review(review)
    assert [output.file for output in derived.outputs] == ["demo.mp4", "evidence/attempt-a.mp4"]
    with pytest.raises(InvalidMediaRequestError):
        manifest_from_review(review, outputs=[{"file": "x.mp4", "attempt_id": "b"}])
    with pytest.raises(UnsafeOutputPathError):
        manifest_from_review(
            review, outputs=[{"file": "../x.mp4", "attempt_id": "b", "range_ms": [0, 100]}]
        )


@pytest.mark.parametrize(
    "bad_name",
    [
        "../evil.mp4",
        "/absolute/evil.mp4",
        "evidence/../../evil.mp4",
        "a//b.mp4",
        "a/./b.mp4",
        "a\\b.mp4",
        "C:/evil.mp4",
        "C:\\evil.mp4",
        "bad\x00name.mp4",
        "bad\nname.mp4",
        " trailing-space.mp4",
        "dir/ending-dot./x.mp4",
    ],
)
def test_unsafe_output_names_are_rejected(bad_name):
    with pytest.raises(UnsafeOutputPathError):
        validate_output_relpath(bad_name)
    review = canonical_review()
    review.demo = OutputSpec(
        id="d",
        kind="demo",
        attempt_id="b",
        start_ms=0,
        end_ms=1000,
        filename=bad_name,
        label="Bad",
    )
    with pytest.raises(UnsafeOutputPathError):
        manifest_from_review(review)


def test_canonical_report_is_deterministic_and_complete():
    review = canonical_review()
    manifest = manifest_from_review(review)
    meta = _sample_meta()
    task = meta.get("task", "Join the waitlist")
    cue = meta.get("success_cue", "A confirmation says I joined")
    report = build_report(task, cue, review, manifest)
    assert report == build_report(task, cue, review, manifest)
    assert report.endswith("\n")
    assert str(Path.cwd()) not in report
    assert "/Users/" not in report and "/tmp/" not in report
    assert re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", report) is None

    # Title, mode, origin and task / expected result.
    assert "# Staged waitlist retry — TakeFork report" in report
    assert "Sample replay (hand-labeled fixture; no provider calls)" in report
    assert "sample_hand_labeled" in report
    assert "Live analysis" not in report
    assert f"- **Task:** {task}" in report
    assert f"- **Expected result (success cue):** {cue}" in report
    assert "Revision: 0" in report
    assert "Recording: 00:36.000 (36000 ms)" in report

    # Observed result with both action and outcome source timestamps.
    assert "## Observed result" in report
    assert "00:00.000–00:14.000 (0–14000 ms)" in report
    assert "00:08.000 (8000 ms)" in report and "00:10.000 (10000 ms)" in report
    assert "00:18.000–00:32.000 (18000–32000 ms)" in report
    assert "00:26.000 (26000 ms)" in report and "00:28.000 (28000 ms)" in report
    assert "| `a` | error |" in report and "| `b` | success |" in report

    # Comparison reference.
    assert "## Comparison" in report
    assert "pair-a-b" in report
    assert "**Left:** attempt `a` — outcome **error**, action anchor 00:08.000 (8000 ms)" in report
    assert (
        "**Right:** attempt `b` — outcome **success**, action anchor 00:26.000 (26000 ms)" in report
    )
    assert "**Shared offset:** +2.000 s (2000 ms) after each action anchor" in report
    assert (
        "**Source clocks at the difference:** left 00:10.000 (10000 ms); right 00:28.000 (28000 ms)"
        in report
    )
    assert '**Captions:** left "Couldn\'t join"; right "You\'re on the list."' in report
    assert "**First observed difference:**" in report
    assert "**Match evidence:**" in report
    for item in _sample_meta()["pair"].get("match_evidence", []):
        assert item in report or md_escape(item) in report
    if _sample_meta()["pair"].get("match_similarity") is not None:
        assert "**Match similarity:** 0.96" in report

    # Output clips table with relative links.
    assert "## Output clips" in report
    assert "[demo.mp4](demo.mp4)" in report
    assert "[evidence/attempt-a.mp4](evidence/attempt-a.mp4)" in report
    assert "| Clean demo |" in report and "| Bug clip |" in report
    assert "00:03.000–00:13.000 (3000–13000 ms)" in report

    # Coverage, manual corrections, uncertainty.
    assert "## Analysis coverage" in report
    assert "**Included spans:** 00:00.000–00:36.000 (0–36000 ms)" in report
    assert "**Excluded spans:** None" in report
    assert "**Unscanned spans:** None" in report
    assert "no provider requests were made" in report.lower()
    assert "## Manual corrections" in report
    assert "No manual corrections were recorded." in report
    assert "## Uncertainty" in report
    assert "not a live model analysis" in report
    if _sample_meta()["attempts"]["a"].get("uncertainty"):
        assert "Attempt `a` uncertainty:" in report

    # Exact standalone cause line and no inferred causes.
    assert "Cause unknown." in report.splitlines()
    assert "\nCause unknown.\n" in report
    assert "HTTP" not in report
    assert "null" not in report


def test_report_escapes_markdown_and_url_encodes_links():
    review = canonical_review(include_explanations=False)
    review.project.title = "Demo | [retry] <x>"
    review.demo = OutputSpec(
        id="d",
        kind="demo",
        attempt_id="b",
        start_ms=18000,
        end_ms=32000,
        filename="clips/demo | [cut] (1).mp4",
        label="Clean | [demo]",
    )
    manifest = manifest_from_review(review)
    report = build_report(
        "Join | [waitlist]\n<script>alert(1)</script>",
        "Cue *with* _markdown_ <b>",
        review,
        manifest,
    )
    assert "Demo \\| \\[retry\\] \\<x\\>" in report
    assert "<script>" not in report
    assert "\\<script\\>" in report
    assert "Join \\| \\[waitlist\\] \\<script\\>" in report
    assert "Cue \\*with\\* \\_markdown\\_ \\<b\\>" in report
    assert "Clean \\| \\[demo\\]" in report
    # Link label is Markdown escaped; href is percent-encoded and relative.
    assert (
        "[clips/demo \\| \\[cut\\] (1).mp4](clips/demo%20%7C%20%5Bcut%5D%20%281%29.mp4)" in report
    )
    assert "clips/demo | [cut]" not in report
    # Header and task lines must not break tables.
    assert markdown_link("evidence/a b.mp4") == "[evidence/a b.mp4](evidence/a%20b.mp4)"
    assert md_escape("a|b[c]") == "a\\|b\\[c\\]"
    assert format_timecode(10000) == "00:10.000"
    assert format_timecode(3_661_500) == "1:01:01.500"
    assert format_offset(2000) == "+2.000 s (2000 ms)"
    assert format_range(3000, 13000) == "00:03.000–00:13.000 (3000–13000 ms)"
    with pytest.raises(UnsafeOutputPathError):
        markdown_link("../escape.mp4")
    bad_manifest = PortableManifest(
        origin=Origin.SAMPLE_HAND_LABELED,
        duration_ms=36000,
        outputs=[ManifestOutput(file="../escape.mp4", source="a", range_ms=[0, 1000])],
    )
    with pytest.raises(UnsafeOutputPathError):
        build_report("t", "c", review, bad_manifest)


def test_report_handles_no_pair_demo_or_evidence_gracefully():
    review = ReviewState(
        project=ProjectSummary(
            id="trial",
            title="Live trial",
            mode=Mode.LIVE,
            source_name="recording.mp4",
            duration_ms=10000,
            analysis_status=AnalysisStatus.NOT_STARTED,
        ),
        origin=Origin.LIVE_GEMINI,
        revision=3,
        mode=Mode.LIVE,
        analysis=AnalysisInfo(status=AnalysisStatus.NOT_STARTED),
        included_spans=[TimeRange(start_ms=0, end_ms=10000)],
        excluded_spans=[TimeRange(start_ms=4000, end_ms=5000)],
        unscanned_spans=[TimeRange(start_ms=5000, end_ms=8000)],
        attempts=[],
        pairs=[],
        recommended_pair_id=None,
        demo=None,
        evidence=[],
        source_url="/v1/projects/trial/source",
    )
    manifest = manifest_from_review(review)
    assert manifest.pair is None and manifest.outputs == [] and manifest.attempts == []
    report = build_report("Review", "Visible confirmation", review, manifest)
    assert "Live analysis (Gemini Decisions model outputs)" in report
    assert "`live_gemini`" in report
    assert "No attempts were identified in the analysed footage." in report
    assert "No side-by-side comparison pair was recorded for this review." in report
    assert "No output clips are listed for this export." in report
    assert "No manual corrections were recorded." in report
    assert "No comparison pair is available" in report
    assert "**Excluded spans:** 00:04.000–00:05.000 (4000–5000 ms)" in report
    assert "**Unscanned spans:** 00:05.000–00:08.000 (5000–8000 ms)" in report
    assert "Unscanned source time was not observed" in report
    assert "Cause unknown." in report.splitlines()
    # Pydantic enum/None values never leak into Markdown as artifacts.
    assert "None ms" not in report and "| None |" not in report
    assert "Not reported" in report  # provider usage absent
    # No fabricated status code, exception, or cause.
    assert "HTTP" not in report and "status code" not in report.lower()
    assert "exception" not in report.lower()


def test_live_report_lists_manual_corrections_separately():
    review = ReviewState(
        project=ProjectSummary(
            id="trial",
            title="Live trial | manual",
            mode=Mode.LIVE,
            source_name="recording.mp4",
            duration_ms=12000,
            analysis_status=AnalysisStatus.PARTIAL,
        ),
        origin=Origin.LIVE_GEMINI,
        revision=4,
        mode=Mode.LIVE,
        analysis=AnalysisInfo(
            run_id="run-9",
            status=AnalysisStatus.PARTIAL,
            model=GEMINI_MODEL,
            usage=Usage(requests=6, retries=2, input_tokens=9000, output_tokens=None),
            scanned_spans=[TimeRange(start_ms=0, end_ms=8000)],
            unscanned_spans=[TimeRange(start_ms=8000, end_ms=12000)],
            error="One request was cancelled; partial results only.",
        ),
        included_spans=[TimeRange(start_ms=0, end_ms=12000)],
        excluded_spans=[],
        unscanned_spans=[TimeRange(start_ms=8000, end_ms=12000)],
        attempts=[
            Attempt(
                id="a",
                start_ms=0,
                end_ms=6000,
                anchor_ms=2000,
                outcome=Outcome.ERROR,
                outcome_ms=4000,
                review_status=ReviewStatus.NEEDS_REVIEW,
                review_reason="sampling missed transition",
                origin=Origin.LIVE_GEMINI,
                explanation="Model saw a failure message.",
                uncertainty="Low confidence around 4 s.",
            ),
            Attempt(
                id="b",
                start_ms=6000,
                end_ms=12000,
                anchor_ms=7000,
                outcome=Outcome.SUCCESS,
                outcome_ms=9000,
                origin=Origin.MANUAL,
                manual=True,
            ),
        ],
        pairs=[
            Pair(
                id="pair-1",
                left="a",
                right="b",
                offset_ms=1000,
                difference_start_ms=1000,
                difference_end_ms=2000,
                match_similarity=0.88,
                match_evidence=["same form"],
                confirmed=False,
                resolved=True,
                origin=Origin.LIVE_GEMINI,
                caption_left="Error",
                caption_right="Success",
            )
        ],
        recommended_pair_id="pair-1",
        demo=OutputSpec(
            id="demo-b",
            kind="demo",
            attempt_id="b",
            start_ms=6000,
            end_ms=12000,
            filename="demo.mp4",
            label="Clean demo",
            origin=Origin.MANUAL,
        ),
        evidence=[],
        edits=[
            EditEvent(
                id="e1",
                revision=1,
                actor="user",
                action=MarkOutcomeAction(attempt_id="b", outcome=Outcome.SUCCESS, outcome_ms=9000),
                summary="Marked b as success | [manual]",
                created_at="2026-01-01T00:00:00Z",
            ),
            EditEvent(
                id="e2",
                revision=2,
                actor="user",
                action=MarkOutcomeAction(attempt_id="a", outcome=Outcome.ERROR, outcome_ms=4000),
                summary="Undone edit should not appear",
                created_at="2026-01-01T00:00:01Z",
                undone=True,
            ),
        ],
        can_undo=True,
        source_url="/v1/projects/trial/source",
    )
    manifest = manifest_from_review(review)
    report = build_report("Live task", "Live cue", review, manifest)
    assert "Live analysis (Gemini Decisions model outputs)" in report
    assert "`live_gemini`" in report
    assert "Sample replay" not in report
    assert "Gemini model output" in report
    assert "Manual correction" in report
    assert "## Manual corrections" in report
    manual_section = report.split("## Manual corrections", 1)[1].split("## Uncertainty", 1)[0]
    assert "Revision 1: Marked b as success \\| \\[manual\\]" in manual_section
    assert "Undone edit should not appear" not in report
    assert "Attempt `b`: outcome **success**" in manual_section
    assert "demo.mp4 (Clean demo)" in manual_section
    assert "Model saw a failure message." in report
    assert "Attempt `a` is marked needs review — sampling missed transition." in report
    assert "Attempt `a` uncertainty: Low confidence around 4 s." in report
    assert (
        "**Provider usage:** 6 requests (2 retries); input tokens 9000; output tokens unavailable"
        in report
    )
    assert "**Unscanned spans:** 00:08.000–00:12.000 (8000–12000 ms)" in report
    assert "**Scanned spans:** 00:00.000–00:08.000 (0–8000 ms)" in report
    assert "One request was cancelled; partial results only." in report
    assert "First observed difference" in report
    assert "between shared +1.000 s (1000 ms) and +2.000 s (2000 ms)" in report
    assert "proposed" in report.lower()
    assert "partial" in report.lower()
    assert "Cause unknown." in report.splitlines()


def test_report_backend_compatibility_calls_and_context():
    review = canonical_review()
    meta = _sample_meta()
    # Called as build_report(review, **context) by CLI backend adapter.
    report = build_report(
        review,
        outputs=[
            {
                "kind": "demo",
                "file": "demo.mp4",
                "attempt_id": "b",
                "range_ms": [18000, 32000],
            }
        ],
        manifest_filename="manifest.json",
        include_manifest=True,
        evidence_confirmed=True,
        preview_confirmed=True,
    )
    assert meta.get("task", "Join the waitlist") in report
    assert meta.get("success_cue", "A confirmation says I joined") in report
    assert "[demo.mp4](demo.mp4)" in report
    assert (
        "evidence/attempt-a.mp4"
        not in report.split("## Output clips", 1)[1].split("## Analysis", 1)[0]
    )
    assert "Portable manifest: [manifest.json](manifest.json)" in report
    assert "Cause unknown." in report.splitlines()
    # Report-only export context (explicit empty outputs) must not link clips.
    report_only = build_report(
        task="Join the waitlist",
        success_cue="A confirmation says I joined",
        review=review,
        outputs=[],
        manifest_filename="manifest.json",
        include_manifest=True,
    )
    assert "No output clips are listed for this export." in report_only
    assert "[demo.mp4]" not in report_only
    assert "[evidence/attempt-a.mp4]" not in report_only
    assert "Portable manifest: [manifest.json](manifest.json)" in report_only
    # Explicit task/cue overrides (keyword form matching the documented signature).
    custom = build_report(
        task="Custom task",
        success_cue="Custom cue",
        review=review,
        manifest=manifest_from_review(review),
    )
    assert "**Task:** Custom task" in custom
    assert "**Expected result (success cue):** Custom cue" in custom
    assert "[demo.mp4](demo.mp4)" in custom
    # Review-only live fallback uses the project title, not "None".
    review_live = canonical_review()
    review_live.mode = Mode.LIVE
    review_live.origin = Origin.LIVE_GEMINI
    review_live.project.mode = Mode.LIVE
    live = build_report(review_live)
    assert "Live analysis" in live
    assert "**Task:** Staged waitlist retry" in live
    assert "**Expected result (success cue):** Visible success confirmation" in live
    assert "None ms" not in live and "| None |" not in live
    with pytest.raises(InvalidMediaRequestError):
        build_report(None, None, None, None)  # type: ignore[arg-type]
    with pytest.raises(InvalidMediaRequestError):
        manifest_from_review("not-a-review")  # type: ignore[arg-type]
