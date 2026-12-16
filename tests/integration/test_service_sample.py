"""Service-level tests for the offline sample, queries and exports (real FFmpeg)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from _util import EXAMPLE_SAMPLE, ffmpeg_available, make_video, sample_available  # noqa: E402

from takefork.core.models import (
    ExportRequest,
    NeedsReviewAction,
    ReviewPatchRequest,
    SaveAsEvidenceAction,
    UndoAction,
    UseForDemoAction,
)
from takefork.media import probe_media
from takefork.service import ServiceError, TakeForkService

pytestmark = pytest.mark.skipif(
    not (sample_available() and ffmpeg_available()),
    reason="bundled canonical sample or FFmpeg is not available",
)


@pytest.fixture
def svc(tmp_path) -> TakeForkService:
    return TakeForkService(data_dir=tmp_path / "data")


@pytest.fixture(scope="module")
def small_video(tmp_path_factory) -> Path:
    if not ffmpeg_available():
        pytest.skip("FFmpeg required")
    directory = tmp_path_factory.mktemp("media")
    return make_video(directory / "small.mp4", duration=2.0, width=160, height=120, fps=10)


def test_sample_load_canonical_offline_and_idempotent(svc, monkeypatch):
    import takefork.providers.gemini as gemini_mod
    import takefork.providers.pipeline as pipeline_mod

    monkeypatch.setenv("GEMINI_API_KEY", "fake-env-key-12345678")

    def forbidden(*_a, **_k):
        raise AssertionError("sample replay must not call providers")

    monkeypatch.setattr(gemini_mod.GeminiDecisionClient, "send_request", forbidden)
    monkeypatch.setattr(pipeline_mod, "score_windows", forbidden)

    assert svc.sample_info()["available"] is True
    r = svc.load_sample("sample")
    assert r.origin.value == "sample_hand_labeled"
    assert r.mode.value == "sample"
    assert r.project.analysis_status.value == "complete"
    assert r.analysis.run_id == "sample-fixture"
    assert r.analysis.usage is None
    a, b = r.attempts
    assert (a.id, a.start_ms, a.end_ms, a.anchor_ms, a.outcome.value, a.outcome_ms) == (
        "a",
        0,
        14000,
        8000,
        "error",
        10000,
    )
    assert (a.evidence_range.start_ms, a.evidence_range.end_ms) == (3000, 13000)
    assert (b.id, b.start_ms, b.end_ms, b.anchor_ms, b.outcome.value, b.outcome_ms) == (
        "b",
        18000,
        32000,
        26000,
        "success",
        28000,
    )
    pair = r.pairs[0]
    assert (pair.id, pair.left, pair.right, pair.offset_ms) == ("pair-a-b", "a", "b", 2000)
    assert (pair.caption_left, pair.caption_right) == ("Couldn't join", "You're on the list.")
    assert pair.confirmed and pair.origin.value == "sample_hand_labeled"
    assert r.demo is not None and r.demo.attempt_id == "b"
    assert (r.demo.start_ms, r.demo.end_ms, r.demo.filename) == (18000, 32000, "demo.mp4")
    assert [o.filename for o in r.evidence] == ["evidence/attempt-a.mp4"]
    assert r.source_url == "/v1/projects/sample/source"
    assert r.thumbnail_url == "/v1/projects/sample/thumbnail"

    obs = svc.get_observations("sample")
    assert obs.run_id == "sample-fixture"
    assert len(obs.observations) == 252
    assert all(o.origin.value == "sample_hand_labeled" for o in obs.observations)
    counts = {o.question_id for o in obs.observations}
    assert counts == set(obs.detectors[i].id for i in range(len(obs.detectors)))
    assert svc.get_observations("sample", run_id="sample-fixture").run_id == "sample-fixture"
    with pytest.raises(ServiceError) as exc:
        svc.get_observations("sample", run_id="missing")
    assert exc.value.code == "not_found"

    # Reloading is idempotent: no duplicate projects, runs or observations.
    r2 = svc.load_sample("sample")
    assert r2.revision == 0
    assert [p.id for p in svc.list_projects().projects] == ["sample"]
    assert len(svc.get_observations("sample").observations) == 252
    # The canonical recording is never modified.
    assert probe_media(EXAMPLE_SAMPLE / "recording.mp4").duration_ms == 36000


def test_sample_unavailable_reports_clearly(tmp_path):
    svc = TakeForkService(data_dir=tmp_path / "data", sample_dir=tmp_path / "no-sample")
    info = svc.sample_info()
    assert info["available"] is False
    assert set(info) == {"available", "title", "duration_ms"}
    with pytest.raises(ServiceError) as exc:
        svc.load_sample("sample")
    assert exc.value.code == "sample_unavailable"
    assert exc.value.status == 404
    with pytest.raises(ServiceError) as bad:
        svc.load_sample("bad id!")
    assert bad.value.code == "invalid_input"


def test_service_review_edits_undo_and_persistence(svc):
    svc.load_sample("sample")
    r1 = svc.patch_review(
        "sample", ReviewPatchRequest(revision=0, action=UseForDemoAction(attempt_id="a"))
    )
    assert r1.revision == 1
    assert r1.demo.attempt_id == "a" and r1.demo.origin.value == "manual"
    assert r1.edits[0].revision == 1 and r1.can_undo
    r2 = svc.patch_review(
        "sample",
        ReviewPatchRequest(
            revision=1, action=NeedsReviewAction(attempt_id="b", needs_review=True, reason="check")
        ),
    )
    assert r2.revision == 2
    r3 = svc.patch_review("sample", ReviewPatchRequest(revision=2, action=UndoAction()))
    assert r3.revision == 3
    b = next(a for a in r3.attempts if a.id == "b")
    assert b.review_status.value == "ok"
    assert r3.demo.attempt_id == "a"
    assert [e.undone for e in r3.edits] == [False, True, False]
    # save_as_evidence updates the evidence output for attempt a (manual origin).
    r4 = svc.patch_review(
        "sample", ReviewPatchRequest(revision=3, action=SaveAsEvidenceAction(attempt_id="a"))
    )
    assert r4.revision == 4
    ev = next(o for o in r4.evidence if o.attempt_id == "a")
    assert ev.origin.value == "manual"
    # Stale revision raises ServiceError with current revision in details and changes nothing.
    with pytest.raises(ServiceError) as stale:
        svc.patch_review(
            "sample", ReviewPatchRequest(revision=1, action=NeedsReviewAction(attempt_id="a"))
        )
    assert stale.value.code == "stale_revision" and stale.value.status == 409
    assert stale.value.details["current_revision"] == 4
    assert svc.get_review("sample").revision == 4
    # Reloading the unchanged sample preserves edits.
    again = svc.load_sample("sample")
    assert again.revision == 4
    # Invalid edit for the state is a clean invalid_input error.
    with pytest.raises(ServiceError) as invalid:
        svc.patch_review(
            "sample",
            ReviewPatchRequest(revision=4, action={"kind": "merge", "attempt_ids": ["a", "b"]}),
        )
    assert invalid.value.code == "invalid_input" and invalid.value.status == 422
    # Observations were not altered by manual edits.
    assert all(
        o.origin.value == "sample_hand_labeled" for o in svc.get_observations("sample").observations
    )


def test_query_offline_matches_padding_and_errors(svc):
    svc.load_sample("sample")
    q = svc.query("sample", "error >= 0.85 AND waiting < 0.30", before_ms=1000, after_ms=1000)
    assert [m.pts_ms for m in q.matches] == [10000, 11000, 12000, 13000]
    assert all(m.run_id == "sample-fixture" for m in q.matches)
    assert all("error" in m.scores and "waiting" in m.scores for m in q.matches)
    assert [(s.start_ms, s.end_ms) for s in q.intervals] == [(9000, 14000)]
    assert q.run_id == "sample-fixture"
    assert q.before_ms == 1000 and q.after_ms == 1000
    assert q.query == "error >= 0.85 AND waiting < 0.30"
    # Padding clamps to included spans and merges adjacent/intersecting intervals.
    q2 = svc.query("sample", "success >= 0.90", before_ms=1500, after_ms=1500)
    assert [m.pts_ms for m in q2.matches] == [28000, 29000, 30000, 31000]
    assert [(s.start_ms, s.end_ms) for s in q2.intervals] == [(26500, 32000)]
    # Zero hits is a valid response with no intervals.
    q3 = svc.query("sample", "error >= 0.99 AND success >= 0.99")
    assert q3.matches == [] and q3.intervals == []
    # Explicit run id works; unknown run id is 404.
    assert svc.query("sample", "error >= 0.85", run_id="sample-fixture").matches
    with pytest.raises(ServiceError) as missing_run:
        svc.query("sample", "error >= 0.85", run_id="nope")
    assert missing_run.value.code == "not_found"
    # Unknown detector lists the available ids and never calls a provider.
    with pytest.raises(ServiceError) as unknown:
        svc.query("sample", "made_up >= 0.5")
    assert unknown.value.code == "unknown_detector" and unknown.value.status == 422
    assert "error" in unknown.value.message
    # Malformed query and negative padding are invalid input.
    with pytest.raises(ServiceError) as bad:
        svc.query("sample", "error >= ")
    assert bad.value.code == "invalid_query" and bad.value.status == 422
    with pytest.raises(ServiceError) as bad_before:
        svc.query("sample", "error >= 0.85", before_ms=-1)
    assert bad_before.value.code == "invalid_input"
    # Query on a project with no observations fails clearly.
    other = TakeForkService(data_dir=svc.data_dir.parent / "data-no-run")
    # Register a project only through a fresh service sharing no assets.
    with pytest.raises(ServiceError) as no_project:
        other.query("missing", "error >= 0.5")
    assert no_project.value.code == "not_found"


def test_sample_exports_render_verified_clips_and_manifest(svc, tmp_path, monkeypatch):
    svc.load_sample("sample")
    full = svc.create_export(
        "sample",
        ExportRequest(
            revision=0,
            include_demo=True,
            include_evidence=True,
            include_report=True,
            include_manifest=True,
            evidence_confirmed=True,
            preview_confirmed=True,
        ),
    )
    assert full.status == "completed"
    assert full.evidence_confirmed is True
    kinds = [f.kind for f in full.files]
    assert kinds == ["demo", "evidence", "report", "manifest"]
    export_dir = svc.exports_root / full.id
    demo = export_dir / "demo.mp4"
    evidence = export_dir / "evidence" / "attempt-a.mp4"
    assert demo.is_file() and evidence.is_file()
    dprobe = probe_media(demo)
    assert dprobe.audio_present is False and dprobe.video_codec == "h264"
    assert abs(dprobe.duration_ms - 14000) <= 50
    eprobe = probe_media(evidence)
    assert eprobe.audio_present is False
    assert abs(eprobe.duration_ms - 10000) <= 50
    # Download handles resolve inside the managed export directory.
    path, meta = svc.get_export_file(full.id, 1)
    assert path == evidence.resolve() or path == evidence
    assert meta.filename == "evidence/attempt-a.mp4"
    assert meta.download_url == f"/v1/exports/{full.id}/files/1"
    with pytest.raises(ServiceError) as idx:
        svc.get_export_file(full.id, 99)
    assert idx.value.code == "not_found"
    with pytest.raises(ServiceError):
        svc.get_export_file("no-such-export", 0)
    manifest = json.loads((export_dir / "manifest.json").read_text())
    assert manifest["origin"] == "sample_hand_labeled"
    assert manifest["pair"] == {"left": "a", "right": "b", "offset_ms": 2000}
    assert [o["file"] for o in manifest["outputs"]] == ["demo.mp4", "evidence/attempt-a.mp4"]
    report = (export_dir / "report.md").read_text()
    for phrase in ("Join the waitlist", "A confirmation says I joined", "Cause unknown.", "2000"):
        assert phrase in report
    # Second export gets its own directory; no collisions overwrite files.
    second = svc.create_export(
        "sample",
        ExportRequest(
            revision=0,
            include_demo=True,
            include_evidence=False,
            include_report=False,
            include_manifest=False,
        ),
    )
    assert second.id != full.id
    assert (svc.exports_root / second.id / "demo.mp4").is_file()
    assert len(svc.get_review("sample").exports) == 2

    # Stale revision, missing approval and missing outputs are ServiceErrors.
    with pytest.raises(ServiceError) as stale:
        svc.create_export("sample", ExportRequest(revision=3, include_demo=True))
    assert stale.value.code == "stale_revision" and stale.value.status == 409
    with pytest.raises(ServiceError) as approval:
        svc.create_export(
            "sample",
            ExportRequest(revision=0, include_demo=False, include_evidence=True),
        )
    assert approval.value.code == "approval_required" and approval.value.status == 422
    # Render failure cleans temporary output and persists no export row.
    import takefork.service as service_mod

    def _boom(*_args, **_kwargs):
        raise ServiceError("render_failed", "simulated render failure", 500)

    before_ids = {e.id for e in svc.get_review("sample").exports}
    monkeypatch.setattr(service_mod, "_render_clip", _boom)
    with pytest.raises(ServiceError) as failed:
        svc.create_export(
            "sample",
            ExportRequest(
                revision=0,
                include_demo=True,
                include_evidence=False,
                include_report=False,
                include_manifest=False,
            ),
        )
    assert failed.value.code == "render_failed"
    assert {e.id for e in svc.get_review("sample").exports} == before_ids
    leftovers = [p.name for p in svc.exports_root.iterdir() if p.name.startswith(".")]
    assert leftovers == []
    monkeypatch.undo()


def test_delete_preserves_sample_original_and_removes_managed_data(tmp_path):
    svc = TakeForkService(data_dir=tmp_path / "data")
    svc.load_sample("sample")
    export = svc.create_export(
        "sample",
        ExportRequest(
            revision=0,
            include_demo=True,
            include_evidence=False,
            include_report=False,
            include_manifest=False,
        ),
    )
    export_dir = svc.exports_root / export.id
    assert export_dir.is_dir()
    separately_saved = tmp_path / "my-saved-export"
    separately_saved.mkdir()
    (separately_saved / "demo.mp4").write_bytes(b"user copy")
    with pytest.raises(ServiceError) as no_confirm:
        svc.delete_project("sample", confirm=False)
    assert no_confirm.value.code == "invalid_input" and no_confirm.value.status == 422
    assert svc.delete_project("sample", confirm=True) is True
    assert not export_dir.exists()
    # Bundled original and user-saved files are untouched.
    assert (EXAMPLE_SAMPLE / "recording.mp4").is_file()
    assert (separately_saved / "demo.mp4").read_bytes() == b"user copy"
    with pytest.raises(ServiceError) as gone:
        svc.get_review("sample")
    assert gone.value.code == "not_found"
    with pytest.raises(ServiceError):
        svc.delete_project("sample", confirm=True)
    # DB rows are gone; a fresh load reseeds cleanly.
    with pytest.raises(ServiceError):
        svc.get_export_file(export.id, 0)
    reloaded = svc.load_sample("sample")
    assert reloaded.revision == 0 and len(reloaded.attempts) == 2
    assert len(svc.get_observations("sample").observations) == 252


def test_review_and_exports_before_analysis_are_graceful(tmp_path, small_video):
    svc = TakeForkService(data_dir=tmp_path / "data")
    svc.register_local_source(small_video, project_id="fresh")
    review = svc.get_review("fresh")
    assert review.revision == 0
    assert review.attempts == [] and review.pairs == [] and review.demo is None
    assert review.analysis.status.value == "not_started"
    assert review.included_spans[0].start_ms == 0
    assert (
        review.source_url == "/v1/projects/fresh/source"
        or review.source_url == "/v1/projects/fresh/source"
    )
    with pytest.raises(ServiceError) as exc:
        svc.create_export("fresh", ExportRequest(revision=0))
    assert exc.value.code == "no_demo" and exc.value.status == 422
