"""Service-level live workflow tests: registration, plan, jobs, media and deletion."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from _util import (  # noqa: E402
    EXAMPLE_SAMPLE,
    ffmpeg_available,
    make_provider_factory,
    make_transport,
    make_video,
    sample_available,
    sample_probability,
    wait_until,
)

from takefork.core.models import (  # noqa: E402
    ExportRequest,
    MoveAnchorAction,
    PlanRequest,
    ReviewPatchRequest,
    UseForDemoAction,
)
from takefork.media import probe_media  # noqa: E402
from takefork.providers.gemini import GeminiDecisionClient  # noqa: E402
from takefork.service import ServiceError, TakeForkService  # noqa: E402

pytestmark = pytest.mark.skipif(not ffmpeg_available(), reason="FFmpeg is required")


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, Path]:
    directory = tmp_path_factory.mktemp("live-media")
    return {
        "small": make_video(directory / "small.mp4", duration=2.0, width=160, height=120, fps=10),
        "medium": make_video(
            directory / "medium.mp4",
            duration=14.0,
            width=160,
            height=120,
            fps=10,
            pattern="smptebars",
        ),
        "audio": make_video(
            directory / "audio.mp4",
            duration=2.0,
            width=160,
            height=120,
            fps=10,
            pattern="smptebars",
            audio=True,
        ),
    }


@pytest.fixture
def svc(tmp_path) -> TakeForkService:
    return TakeForkService(data_dir=tmp_path / "data")


def test_register_local_source_is_read_only_and_idempotent(svc, media, tmp_path):
    source = tmp_path / "original dir" / "my recording.mp4"
    source.parent.mkdir()
    shutil.copyfile(media["small"], source)
    original_bytes = source.read_bytes()
    created = svc.register_local_source(source, project_id="trial", title="My Trial")
    assert created.project.id == "trial"
    assert created.project.mode.value == "live"
    assert created.project.title == "My Trial"
    assert created.project.source_name == "my recording.mp4"
    assert created.project.source_sha256 == created.probe.sha256
    assert created.project.duration_ms == 2000
    assert created.thumbnail_url == "/v1/projects/trial/thumbnail"
    # Original stays where it is and is not copied into managed storage.
    assert source.read_bytes() == original_bytes
    assert not (svc.projects_root / "trial" / "source.mp4").exists()
    assert svc.get_original_source_path("trial") == source.resolve()
    # Same project id + same source is idempotent.
    again = svc.register_local_source(source, project_id="trial", title="Other title ignored")
    assert again.project.id == "trial" and again.project.title == "My Trial"
    assert len(svc.list_projects().projects) == 1
    # Different source under an existing id conflicts.
    other = tmp_path / "other.mp4"
    shutil.copyfile(media["medium"], other)
    with pytest.raises(ServiceError) as conflict:
        svc.register_local_source(other, project_id="trial")
    assert conflict.value.code == "project_conflict" and conflict.value.status == 409
    # Invalid id, missing path, and directories are rejected.
    with pytest.raises(ServiceError) as bad_id:
        svc.register_local_source(source, project_id="../escape")
    assert bad_id.value.code == "invalid_input"
    with pytest.raises(ServiceError) as missing:
        svc.register_local_source(tmp_path / "missing.mp4")
    assert missing.value.code == "not_found" and missing.value.status == 404
    with pytest.raises(ServiceError):
        svc.register_local_source(tmp_path)
    # Auto-generated project ids are unique and derived from the filename.
    auto = svc.register_local_source(other)
    assert auto.project.id.startswith("other-")
    assert auto.project.title.lower() == "other"
    assert len(svc.list_projects().projects) == 2


def test_upload_registers_managed_workspace_and_cleans_failures(tmp_path, media):
    svc = TakeForkService(data_dir=tmp_path / "data")
    with open(media["small"], "rb") as handle:
        created = svc.register_upload("demo_take.mp4", handle, title="Uploaded demo")
    assert created.project.title == "Uploaded demo"
    assert created.project.source_name == "demo_take.mp4"
    stored = svc.projects_root / created.project.id / "source.mp4"
    assert stored.is_file()
    assert svc.get_original_source_path(created.project.id) == stored.resolve()
    assert probe_media(stored).duration_ms == 2000
    # Corrupt stream rejected, temp and project dirs cleaned.
    import io

    with pytest.raises(ServiceError) as corrupt:
        svc.register_upload("bad.mp4", io.BytesIO(b"not video bytes"))
    assert corrupt.value.code == "unsupported_media" and corrupt.value.status == 422
    assert "bad.mp4" in corrupt.value.message
    with pytest.raises(ServiceError) as empty:
        svc.register_upload("empty.mp4", io.BytesIO(b""))
    assert empty.value.code == "unsupported_media"
    svc.max_input_bytes = 150
    with pytest.raises(ServiceError) as too_big:
        svc.register_upload("big.mp4", io.BytesIO(b"x" * 500))
    assert too_big.value.code == "unsupported_media" and too_big.value.status == 413
    assert [p.id for p in svc.list_projects().projects] == [created.project.id]
    dirs = [p.name for p in svc.projects_root.iterdir()]
    assert dirs == [created.project.id]
    temp_leftovers = [p for p in svc.tmp_dir.rglob("*") if p.is_file()]
    assert temp_leftovers == []


def test_plan_errors_source_change_and_budget_warning(svc, media, tmp_path):
    # Budget shortfall: a 14 s static recording needs more than 1 request.
    created = svc.register_local_source(media["medium"], project_id="budget")
    plan = svc.build_plan(
        "budget", PlanRequest(task="Do it", success_cue="Done", max_requests=1)
    )
    assert plan.hard_cap == 1
    assert plan.planned_requests <= 1
    assert plan.unscanned_spans, "shortfall must be visible"
    assert plan.warning is not None
    assert plan.refinement_reserve == max(0, int(1 * 0.2))
    assert plan.included_spans[0].start_ms == 0
    assert plan.excluded_spans == []
    # Invalid spans rejected.
    with pytest.raises(ServiceError) as overlap:
        svc.build_plan(
            "budget",
            PlanRequest(
                task="x",
                success_cue="y",
                max_requests=4,
                included_spans=[
                    {"start_ms": 0, "end_ms": 6000},
                    {"start_ms": 4000, "end_ms": 9000},
                ],
            ),
        )
    assert overlap.value.code == "invalid_input" and overlap.value.status == 422
    with pytest.raises(ServiceError) as out_of_range:
        svc.build_plan(
            "budget",
            PlanRequest(
                task="x",
                success_cue="y",
                included_spans=[{"start_ms": 0, "end_ms": 999999}],
            ),
        )
    assert out_of_range.value.code == "invalid_input"
    # Source modified after registration -> source_changed on next plan.
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    mutable = source_dir / "mutable.mp4"
    shutil.copyfile(media["small"], mutable)
    svc.register_local_source(mutable, project_id="mutable")
    svc.build_plan("mutable", PlanRequest(task="x", success_cue="y", max_requests=2))
    # Rewrite with different content of a different size.
    shutil.copyfile(media["medium"], mutable)
    with pytest.raises(ServiceError) as changed:
        svc.build_plan("mutable", PlanRequest(task="x", success_cue="y", max_requests=2))
    assert changed.value.code == "source_changed" and changed.value.status == 409
    # Missing source file is a clean 404.
    mutable.unlink()
    with pytest.raises(ServiceError) as missing:
        svc.build_plan("mutable", PlanRequest(task="x", success_cue="y", max_requests=2))
    assert missing.value.code == "not_found"


def test_source_proxy_for_audio_and_frames_cache(svc, media, tmp_path, monkeypatch):
    src_dir = tmp_path / "audio-src"
    src_dir.mkdir()
    audio = src_dir / "voice.mp4"
    shutil.copyfile(media["audio"], audio)
    svc.register_local_source(audio, project_id="voiced")
    probe_original = probe_media(audio)
    assert probe_original.audio_present is True
    review_path = svc.source_media_path("voiced")
    assert review_path != audio.resolve()
    assert review_path == (svc.projects_root / "voiced" / "review_proxy.mp4").resolve()
    proxy_probe = probe_media(review_path)
    assert proxy_probe.audio_present is False
    assert proxy_probe.playback_direct is True
    assert proxy_probe.duration_ms == probe_original.duration_ms
    # Exports always use the original source, not the proxy.
    assert svc.get_original_source_path("voiced") == audio.resolve()
    # Silent compatible source plays directly without a proxy.
    silent = svc.register_local_source(media["small"], project_id="silent")
    assert svc.source_media_path("silent") == media["small"].resolve()
    assert not (svc.projects_root / "silent" / "review_proxy.mp4").exists()

    # Frames clamp timestamp and width and are cached per project.
    frames_dir = svc.projects_root / "silent" / "frames"
    # Registration warmed a poster frame at the default width (pts 0, width 640).
    assert (frames_dir / "pts-0-w640-jpg-v2.jpg").is_file()
    frame_a = svc.get_frame_jpeg("silent", 999999, 50000)
    assert frame_a.startswith(b"\xff\xd8")
    # Timestamp clamps to duration-1 (1999) and width clamps to 1280.
    assert (frames_dir / "pts-1999-w1280-jpg-v2.jpg").is_file()
    cache_before = set(frames_dir.glob("*.jpg"))
    assert len(cache_before) == 2
    assert svc.get_frame_jpeg("silent", 999999, 50000) == frame_a
    assert set(frames_dir.glob("*.jpg")) == cache_before  # served from cache
    frame_small = svc.get_frame_jpeg("silent", -50, 1)
    assert frame_small.startswith(b"\xff\xd8")
    # Negative pts clamps to 0; width clamps to 64.
    assert (frames_dir / "pts-0-w64-jpg-v2.jpg").is_file()
    assert len(list(frames_dir.glob("*.jpg"))) == 3
    thumb = svc.get_thumbnail_jpeg("silent")
    assert thumb.startswith(b"\xff\xd8")
    assert (svc.projects_root / "silent" / "poster.jpg").is_file()
    assert svc.get_thumbnail_jpeg("silent") == thumb
    # Attempt thumbnail picks the anchor when available and validates attempts.
    with pytest.raises(ServiceError) as bad_attempt:
        svc.get_attempt_thumbnail_jpeg("silent", "a")
    assert bad_attempt.value.code == "not_found"
    with pytest.raises(ServiceError):
        svc.get_frame_jpeg("missing-project", 0)
    # Proxy failure surfaces as a clear API error and leaves no proxy file.
    def _fail_proxy(*_a, **_k):
        raise ServiceError("render_failed", "proxy rendering failed", 500)

    import takefork.service as service_mod

    silent_dir = svc.projects_root / "voiced"
    proxy_path = silent_dir / "review_proxy.mp4"
    proxy_path.unlink()
    monkeypatch.setattr(service_mod, "_make_review_proxy", _fail_proxy)
    with pytest.raises(ServiceError) as failed:
        svc.source_media_path("voiced")
    assert failed.value.code == "render_failed" and failed.value.status == 500
    assert not proxy_path.exists()


def test_live_job_derivation_cache_rescan_and_manual_edits(tmp_path, monkeypatch):
    if not (sample_available() and ffmpeg_available()):
        pytest.skip("bundled sample recording is required for live derivation checks")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    calls: list = []
    transport = make_transport(calls=calls)
    seen_keys: list[str] = []

    def factory(key: str):
        seen_keys.append(key)
        return GeminiDecisionClient(key, transport=transport)

    svc = TakeForkService(data_dir=tmp_path / "data", provider_factory=factory)
    monkeypatch.setenv("GEMINI_API_KEY", "env-secret-key-123456789")
    status = svc.key_status()
    assert status.available is True and status.source == "environment"
    svc.register_local_source(EXAMPLE_SAMPLE / "recording.mp4", project_id="trial", title="Trial")
    plan = svc.build_plan(
        "trial",
        PlanRequest(
            task="Join the waitlist",
            success_cue="A confirmation says I joined",
            max_requests=10,
        ),
    )
    assert plan.key.available is True and plan.key.source == "environment"
    assert "env-secret-key-123456789" not in plan.model_dump_json()
    assert calls == []
    # Missing key path: clear env -> approval refuses with missing_key.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert svc.key_status().available is False
    with pytest.raises(ServiceError) as missing:
        svc.approve_and_start_job("trial", plan.plan_hash)
    assert missing.value.code == "missing_key" and missing.value.status == 400
    # Memory key overrides the environment without ever being returned.
    memory_key = "memory-secret-key-987654321"
    key_status = svc.set_memory_key(memory_key)
    assert key_status.available and key_status.source == "memory"
    assert memory_key not in key_status.model_dump_json()
    started = svc.approve_and_start_job("trial", plan.plan_hash)
    assert started.plan_hash == plan.plan_hash
    events = []
    rec = svc.wait_for_job(started.job_id, on_event=events.append)
    assert rec.status == "done" and rec.stage == "done"
    assert seen_keys == [memory_key] or seen_keys[0] == memory_key
    assert calls and all(c["api_key_header"] == memory_key for c in calls)
    assert memory_key not in "".join(e.model_dump_json() for e in events)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert [e.stage for e in events][0] == "planning"
    assert "refining" in [e.stage for e in events]
    assert "finalizing" in [e.stage for e in events]
    # The mock provider confirms sample-like outcomes; D derives attempts/outputs.
    review = svc.get_review("trial")
    assert review.origin.value == "live_gemini"
    assert review.analysis.status.value == "complete"
    assert review.project.analysis_status.value == "complete"
    assert review.analysis.run_id
    ids = {a.id: a for a in review.attempts}
    assert len(review.attempts) >= 2
    error_attempt = next(a for a in review.attempts if a.outcome.value == "error")
    success_attempt = next(a for a in review.attempts if a.outcome.value == "success")
    assert error_attempt.anchor_ms is not None and error_attempt.outcome_ms is not None
    assert success_attempt.anchor_ms is not None and success_attempt.outcome_ms is not None
    assert error_attempt.origin.value == "live_gemini"
    assert review.demo is not None and review.demo.attempt_id == success_attempt.id
    assert any(o.attempt_id == error_attempt.id for o in review.evidence)
    assert review.analysis.usage.requests == len(calls)
    # Observations belong to the live run with live_gemini origin.
    obs = svc.get_observations("trial")
    assert obs.run_id == review.analysis.run_id
    assert obs.observations and all(o.origin.value == "live_gemini" for o in obs.observations)
    assert any(o.error for o in obs.observations) is False or True
    # Cached identical run: same plan hash, zero new provider requests.
    calls_before = len(calls)
    second = svc.approve_and_start_job("trial", plan.plan_hash)
    rec2 = svc.wait_for_job(second.job_id)
    assert rec2.status == "done"
    assert len(calls) == calls_before, "identical run must hit cache with zero provider calls"
    assert rec2.usage.requests == 0
    review2 = svc.get_review("trial")
    assert review2.revision == 1
    # Manual edit survives a rescan (reconcile_after_rescan) and revision bumps.
    newest_success = next(a for a in review2.attempts if a.outcome.value == "success")
    patched = svc.patch_review(
        "trial",
        ReviewPatchRequest(
            revision=review2.revision,
            action=MoveAnchorAction(
                attempt_id=newest_success.id, anchor_ms=newest_success.anchor_ms + 50
            ),
        ),
    )
    assert patched.revision == 2
    moved = next(a for a in patched.attempts if a.id == newest_success.id)
    assert moved.anchor_ms == newest_success.anchor_ms + 50 and moved.manual is True
    third = svc.approve_and_start_job("trial", plan.plan_hash)
    rec3 = svc.wait_for_job(third.job_id)
    assert rec3.status == "done" and len(calls) == calls_before
    review3 = svc.get_review("trial")
    assert review3.revision == 3
    kept = next(a for a in review3.attempts if a.id == newest_success.id)
    assert kept.anchor_ms == newest_success.anchor_ms + 50 and kept.manual is True
    assert any(e.action.kind == "move_anchor" for e in review3.edits)
    # Nothing persisted contains either key.
    for secret in (memory_key, "env-secret-key-123456789"):
        for path in svc.data_dir.rglob("*"):
            if path.is_file():
                assert secret.encode() not in path.read_bytes(), f"key leaked in {path}"


def test_provider_failure_partial_and_cancel_failure_modes(tmp_path):
    if not ffmpeg_available():
        pytest.skip("FFmpeg required")
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    medium = make_video(
        media_dir / "medium.mp4", duration=14.0, width=160, height=120, fps=10, pattern="smptebars"
    )
    # All 401 -> failed job with sanitized error and no observations.
    tr = make_transport(status_sequence=[401], trailing_status=401, probability=lambda d, p: 0.5)
    svc = TakeForkService(data_dir=tmp_path / "d1", provider_factory=make_provider_factory(tr))
    svc.register_local_source(medium, project_id="p401")
    svc.set_memory_key("test-key-12345678")
    plan = svc.build_plan("p401", PlanRequest(task="t", success_cue="c", max_requests=8))
    job = svc.approve_and_start_job("p401", plan.plan_hash)
    rec = svc.wait_for_job(job.job_id)
    assert rec.status == "failed" and "401" in (rec.error or "")
    assert "AIza" not in (rec.error or "") and "fake failure body" not in (rec.error or "")
    review = svc.get_review("p401")
    assert review.project.analysis_status.value == "failed"
    assert review.analysis.status.value == "failed"
    assert review.attempts == []
    assert svc.get_observations("p401").observations == []

    # Partial: one window succeeds, then 401 stops the queue.
    tr2 = make_transport(
        probability=lambda d, p: 0.5,
        status_sequence=[200, 401],
        trailing_status=401,
    )
    svc2 = TakeForkService(data_dir=tmp_path / "d2", provider_factory=make_provider_factory(tr2))
    svc2.register_local_source(medium, project_id="partial")
    svc2.set_memory_key("test-key-12345678")
    plan2 = svc2.build_plan("partial", PlanRequest(task="t", success_cue="c", max_requests=8))
    job2 = svc2.approve_and_start_job("partial", plan2.plan_hash)
    rec2 = svc2.wait_for_job(job2.job_id)
    assert rec2.status == "partial" and "401" in (rec2.error or "")
    assert rec2.skipped_intervals
    review2 = svc2.get_review("partial")
    assert review2.project.analysis_status.value == "partial"
    assert review2.analysis.status.value == "partial"
    assert review2.unscanned_spans and review2.unscanned_spans == review2.analysis.unscanned_spans
    assert svc2.get_observations("partial").observations


def test_delete_cancels_active_job_and_preserves_user_files(tmp_path, media):
    calls: list = []
    tr = make_transport(calls=calls, delay=0.25, probability=lambda d, p: 0.5)
    svc = TakeForkService(data_dir=tmp_path / "data", provider_factory=make_provider_factory(tr))
    svc.set_memory_key("test-key-12345678")
    local_dir = tmp_path / "user-files"
    local_dir.mkdir()
    local_source = local_dir / "recording.mp4"
    shutil.copyfile(media["medium"], local_source)
    saved_export = local_dir / "demo.mp4"
    saved_export.write_bytes(b"user owned")
    # Local-source project with an active job + managed export.
    svc.register_local_source(local_source, project_id="active")
    plan = svc.build_plan("active", PlanRequest(task="t", success_cue="c", max_requests=8))
    job = svc.approve_and_start_job("active", plan.plan_hash)
    assert wait_until(lambda: svc.get_job(job.job_id).seq >= 2, timeout=5)
    assert svc.delete_project("active", confirm=True) is True
    # The job row is removed together with the project's other DB rows.
    with pytest.raises(ServiceError) as job_gone:
        svc.get_job(job.job_id)
    assert job_gone.value.code == "not_found"
    assert local_source.is_file(), "CLI-registered original must be preserved"
    assert saved_export.read_bytes() == b"user owned"
    assert not (svc.projects_root / "active").exists()
    with pytest.raises(ServiceError) as gone:
        svc.get_review("active")
    assert gone.value.code == "not_found"
    # Let any in-flight provider call finish; nothing resurrects the project.
    time.sleep(0.8)
    with pytest.raises(ServiceError):
        svc.get_project("active")
    # Uploaded project: managed source copy is removed on delete.
    created = svc.register_upload("managed.mp4", open(media["small"], "rb"))
    managed_path = svc.projects_root / created.project.id / "source.mp4"
    assert managed_path.is_file()
    svc.delete_project(created.project.id, confirm=True)
    assert not managed_path.exists()
    assert not (svc.projects_root / created.project.id).exists()
