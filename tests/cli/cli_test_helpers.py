"""Shared fakes and builders for CLI tests (no provider or network calls)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from takefork.core.detectors import get_default_detectors
from takefork.core.models import (
    GEMINI_MODEL,
    AnalysisInfo,
    AnalysisStatus,
    Attempt,
    ConsentDisclosure,
    JobEvent,
    KeyStatus,
    Mode,
    Origin,
    OutputSpec,
    Pair,
    PlanPreview,
    PlanResponse,
    ProbeResult,
    ProjectCreated,
    ProjectList,
    ProjectSummary,
    ReviewState,
    ReviewStatus,
    TimeRange,
    Usage,
)

SHA = "a" * 64


def make_project(
    project_id: str = "trial",
    *,
    mode: Mode = Mode.LIVE,
    duration_ms: int = 36000,
    origin: Origin | None = None,
) -> ProjectSummary:
    return ProjectSummary(
        id=project_id,
        title="Test project",
        mode=mode,
        source_name="recording.mp4",
        duration_ms=duration_ms,
        width=1280,
        height=720,
        fps=30.0,
        origin=origin,
    )


def make_project_created(
    project_id: str = "trial",
    *,
    source_name: str = "recording.mp4",
    duration_ms: int = 36000,
) -> ProjectCreated:
    return ProjectCreated(
        project=make_project(project_id, duration_ms=duration_ms),
        probe=ProbeResult(
            duration_ms=duration_ms,
            width=1280,
            height=720,
            fps=30.0,
            size_bytes=2_000_000,
            sha256=SHA,
            audio_present=False,
        ),
        thumbnail_url=f"/v1/projects/{project_id}/thumbnail",
    )


def make_attempt(
    attempt_id: str = "a",
    *,
    start_ms: int = 0,
    end_ms: int = 14000,
    anchor_ms: int | None = 8000,
    outcome: str = "error",
    outcome_ms: int | None = 10000,
    review_status: ReviewStatus = ReviewStatus.OK,
    recommended: bool = False,
    origin: Origin = Origin.SAMPLE_HAND_LABELED,
    rank: int | None = None,
    rank_score: float | None = None,
    evidence_range: TimeRange | None = None,
) -> Attempt:
    return Attempt(
        id=attempt_id,
        start_ms=start_ms,
        end_ms=end_ms,
        anchor_ms=anchor_ms,
        outcome=outcome,
        outcome_ms=outcome_ms,
        review_status=review_status,
        recommended=recommended,
        origin=origin,
        rank=rank,
        rank_score=rank_score,
        evidence_range=evidence_range,
    )


def canonical_attempts(origin: Origin = Origin.SAMPLE_HAND_LABELED) -> list[Attempt]:
    return [
        make_attempt("a", origin=origin, rank=2, rank_score=0.4),
        make_attempt(
            "b",
            start_ms=18000,
            end_ms=32000,
            anchor_ms=26000,
            outcome="success",
            outcome_ms=28000,
            recommended=True,
            origin=origin,
            rank=1,
            rank_score=0.92,
        ),
    ]


def make_pair(origin: Origin = Origin.SAMPLE_HAND_LABELED) -> Pair:
    return Pair(
        id="pair-a-b",
        left="a",
        right="b",
        offset_ms=2000,
        difference_start_ms=10000,
        difference_end_ms=12000,
        match_similarity=0.91,
        match_evidence=["same waitlist submit action"],
        confirmed=True,
        origin=origin,
        caption_left="Couldn't join",
        caption_right="You're on the list.",
    )


def make_demo_output(
    attempt_id: str = "b",
    *,
    start_ms: int = 18000,
    end_ms: int = 32000,
    filename: str = "demo.mp4",
    origin: Origin = Origin.SAMPLE_HAND_LABELED,
) -> OutputSpec:
    return OutputSpec(
        id=f"demo-{attempt_id}",
        kind="demo",
        attempt_id=attempt_id,
        start_ms=start_ms,
        end_ms=end_ms,
        filename=filename,
        label="Clean demo",
        origin=origin,
    )


def make_evidence_output(
    attempt_id: str = "a",
    *,
    start_ms: int = 3000,
    end_ms: int = 13000,
    filename: str | None = None,
    origin: Origin = Origin.SAMPLE_HAND_LABELED,
) -> OutputSpec:
    return OutputSpec(
        id=f"evidence-{attempt_id}",
        kind="evidence",
        attempt_id=attempt_id,
        start_ms=start_ms,
        end_ms=end_ms,
        filename=filename or f"evidence/attempt-{attempt_id}.mp4",
        label="Bug clip",
        origin=origin,
    )


def make_review(
    *,
    project_id: str = "sample",
    revision: int = 0,
    origin: Origin = Origin.SAMPLE_HAND_LABELED,
    mode: Mode = Mode.SAMPLE,
    analysis_status: AnalysisStatus = AnalysisStatus.COMPLETE,
    attempts: list[Attempt] | None = None,
    pairs: list[Pair] | None = None,
    demo: OutputSpec | None | str = "default",
    evidence: list[OutputSpec] | None = None,
    run_id: str | None = "run-1",
    usage: Usage | None = None,
    unscanned: list[TimeRange] | None = None,
    skipped: list[TimeRange] | None = None,
    include_defaults: bool = True,
) -> ReviewState:
    if attempts is None:
        attempts = canonical_attempts(origin)
    if pairs is None:
        pairs = [make_pair(origin)]
    if demo == "default":
        demo = make_demo_output(origin=origin)
    if evidence is None:
        evidence = [make_evidence_output(origin=origin)] if include_defaults else []
    if usage is None:
        usage = Usage(requests=4, retries=1, input_tokens=12000, output_tokens=None)
    return ReviewState(
        project=make_project(project_id, mode=mode, origin=origin),
        origin=origin,
        revision=revision,
        mode=mode,
        analysis=AnalysisInfo(
            run_id=run_id,
            status=analysis_status,
            model=GEMINI_MODEL,
            usage=usage,
            scanned_spans=[TimeRange(start_ms=0, end_ms=36000)]
            if analysis_status == AnalysisStatus.COMPLETE
            else [],
            unscanned_spans=unscanned or [],
            skipped_intervals=skipped or [],
        ),
        included_spans=[TimeRange(start_ms=0, end_ms=36000)],
        excluded_spans=[],
        unscanned_spans=unscanned or [],
        attempts=attempts,
        pairs=pairs,
        recommended_pair_id=pairs[0].id if pairs else None,
        demo=demo,
        evidence=evidence,
        source_url=f"/v1/projects/{project_id}/source",
        thumbnail_url=f"/v1/projects/{project_id}/thumbnail",
    )


def make_plan(
    project_id: str = "trial",
    *,
    task: str = "Join the waitlist",
    success_cue: str = "A confirmation says I joined",
    plan_hash: str = "plan-hash-123",
    included_spans: list[TimeRange] | None = None,
    max_requests: int = 60,
    planned_requests: int = 4,
    planned_windows: int = 4,
    total_candidates: int = 16,
    key_available: bool = True,
    key_source: str | None = "environment",
    custom_detectors=(),
    warning: str | None = None,
    unscanned_spans: list[TimeRange] | None = None,
    preview_pts: list[int] | None = None,
) -> PlanResponse:
    detectors = get_default_detectors(task=task, success_cue=success_cue)
    detectors.extend(custom_detectors)
    previews = [
        PlanPreview(pts_ms=pts, data_url="data:image/jpeg;base64,U0VDUkVUQkFTRTY0")
        for pts in (preview_pts if preview_pts is not None else [0, 8000, 18000])
    ]
    return PlanResponse(
        project_id=project_id,
        plan_hash=plan_hash,
        task=task,
        success_cue=success_cue,
        included_spans=included_spans or [TimeRange(start_ms=0, end_ms=36000)],
        excluded_spans=[],
        unscanned_spans=unscanned_spans or [],
        previews=previews,
        total_candidates=total_candidates,
        planned_windows=planned_windows,
        planned_requests=planned_requests,
        refinement_reserve=max(0, int(max_requests * 0.2)),
        refinement_estimate=2,
        hard_cap=max_requests,
        detectors=detectors,
        model=GEMINI_MODEL,
        warning=warning,
        disclosure=ConsentDisclosure(),
        key=KeyStatus(
            available=key_available,
            source=key_source if key_available else None,
        ),
    )


def make_job_record(
    *,
    job_id: str = "job-1",
    project_id: str = "trial",
    plan_hash: str = "plan-hash-123",
    status: str = "done",
    stage: str = "done",
    usage: Usage | None = None,
    error: Any = None,
    total_windows: int = 4,
    processed_windows: int = 4,
    skipped_intervals: list[TimeRange] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=job_id,
        job_id=job_id,
        project_id=project_id,
        plan_hash=plan_hash,
        status=status,
        stage=stage,
        seq=6,
        usage=usage
        or Usage(requests=4, retries=1, input_tokens=12000, output_tokens=None),
        error=error,
        events_count=6,
        total_windows=total_windows,
        processed_windows=processed_windows,
        skipped_intervals=skipped_intervals or [],
        message=None,
    )


def make_events(
    job_id: str = "job-1", project_id: str = "trial", final_status: str = "done"
) -> list[JobEvent]:
    usage = Usage(requests=1, retries=0, input_tokens=None, output_tokens=None)
    return [
        JobEvent(
            seq=1,
            job_id=job_id,
            project_id=project_id,
            stage="scoring",
            status="running",
            processed_windows=0,
            total_windows=2,
            remaining_windows=2,
            usage=usage,
            timestamp="2026-12-16T00:00:00.000Z",
        ),
        JobEvent(
            seq=2,
            job_id=job_id,
            project_id=project_id,
            stage="scoring",
            status="running",
            processed_windows=1,
            total_windows=2,
            remaining_windows=1,
            usage=Usage(requests=1, retries=0, input_tokens=1500, output_tokens=None),
            skipped_intervals=[TimeRange(start_ms=14000, end_ms=18000)],
            timestamp="2026-12-16T00:00:01.000Z",
        ),
        JobEvent(
            seq=3,
            job_id=job_id,
            project_id=project_id,
            stage="done" if final_status == "done" else final_status,
            status=final_status,
            processed_windows=2,
            total_windows=2,
            remaining_windows=0,
            usage=Usage(requests=2, retries=0, input_tokens=3000, output_tokens=None),
            timestamp="2026-12-16T00:00:02.000Z",
        ),
    ]


def project_list(*projects: ProjectSummary) -> ProjectList:
    return ProjectList(projects=list(projects))


class FakeServiceBase:
    """Tracks called service methods so tests can assert ordering/no-sends."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def method_names(self) -> list[str]:
        return [name for name, _, _ in self.calls]
