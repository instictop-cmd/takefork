"""Fake live-analysis service for ``analyse`` and ``verify-live`` CLI tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cli_test_helpers import (
    FakeServiceBase,
    make_events,
    make_job_record,
    make_plan,
    make_project_created,
    make_review,
)

from takefork.core.detectors import get_default_detectors
from takefork.core.models import (
    JobCreateResponse,
    KeyStatus,
    Mode,
    Observation,
    ObservationList,
    Origin,
)


class ServiceLikeError(Exception):
    def __init__(self, code=None, message="service failure", status=None, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        if status is not None:
            self.status = status
        if details is not None:
            self.details = details


class FakeLiveService(FakeServiceBase):
    def __init__(
        self,
        *,
        key_available: bool = True,
        key_exc: Exception | None = None,
        plan_key_available: bool | None = None,
        plan_exc: Exception | None = None,
        register_exc: Exception | None = None,
        start_exc: Exception | None = None,
        wait_exc: BaseException | None = None,
        get_review_exc: Exception | None = None,
        get_job_exc: Exception | None = None,
        observations_exc: Exception | None = None,
        review=None,
        record=None,
        events=None,
        observations=None,
        plan_override=None,
        job_id: str = "job-1",
        generated_project_id: str = "live-verify",
    ) -> None:
        super().__init__()
        self.key_available = key_available
        self.key_exc = key_exc
        self.plan_key_available = plan_key_available
        self.plan_exc = plan_exc
        self.register_exc = register_exc
        self.start_exc = start_exc
        self.wait_exc = wait_exc
        self.get_review_exc = get_review_exc
        self.get_job_exc = get_job_exc
        self.observations_exc = observations_exc
        self.review = review
        self.record = record
        self.events = events
        self.observations = observations
        self.plan_override = plan_override
        self.job_id = job_id
        self.generated_project_id = generated_project_id

        self.register_calls: list[tuple[Path, str | None]] = []
        self.plan_requests: list[Any] = []
        self.plan_project_ids: list[str] = []
        self.approve_calls: list[tuple[str, str]] = []
        self.wait_calls: list[str] = []
        self.control_calls: list[tuple[str, str]] = []
        self.get_review_calls: list[str] = []
        self.get_job_calls: list[str] = []
        self.observation_calls: list[tuple[str, str | None]] = []
        self.load_sample_calls: list[str] = []
        self.reported_project_id: str | None = None

    # -- fake API ------------------------------------------------------

    def key_status(self):
        self._record("key_status")
        if self.key_exc is not None:
            raise self.key_exc
        return KeyStatus(
            available=self.key_available,
            source="environment" if self.key_available else None,
        )

    def register_local_source(self, path, *, project_id=None, title=None):
        self._record("register_local_source", path, project_id=project_id, title=title)
        self.register_calls.append((Path(path), project_id))
        if self.register_exc is not None:
            raise self.register_exc
        chosen = project_id or self.generated_project_id
        self.reported_project_id = chosen
        return make_project_created(chosen, source_name=Path(path).name)

    def build_plan(self, project_id, request):
        self._record("build_plan", project_id, request)
        self.plan_project_ids.append(project_id)
        self.plan_requests.append(request)
        if self.plan_exc is not None:
            raise self.plan_exc
        if self.plan_override is not None:
            return self.plan_override
        key_ok = (
            self.plan_key_available if self.plan_key_available is not None else self.key_available
        )
        custom_defs = [
            {
                "id": item.id,
                "question": item.question,
                "threshold": item.threshold,
                "builtin": False,
                "yes_means": None,
                "hard_negative": None,
            }
            for item in request.custom_detectors
        ]
        from takefork.core.models import DetectorDef

        custom = [DetectorDef(**item) for item in custom_defs]
        return make_plan(
            project_id,
            task=request.task,
            success_cue=request.success_cue,
            included_spans=request.included_spans,
            max_requests=request.max_requests,
            key_available=key_ok,
            custom_detectors=custom,
        )

    def approve_and_start_job(self, project_id, plan_hash):
        self._record("approve_and_start_job", project_id, plan_hash)
        self.approve_calls.append((project_id, plan_hash))
        if self.start_exc is not None:
            raise self.start_exc
        return JobCreateResponse(job_id=self.job_id, status="running", plan_hash=plan_hash)

    def wait_for_job(self, job_id, on_event=None, stop_event=None):
        self._record("wait_for_job", job_id)
        self.wait_calls.append(job_id)
        events = self.events
        if events is None:
            record = self.record or make_job_record(
                job_id=job_id, project_id=self.reported_project_id or "trial"
            )
            final = (
                record.status
                if record.status in {"done", "partial", "cancelled", "failed"}
                else "done"
            )
            events = make_events(job_id, self.reported_project_id or "trial", final_status=final)
        for event in events:
            if on_event is not None:
                on_event(event)
        if self.wait_exc is not None:
            raise self.wait_exc
        if self.record is not None:
            return self.record
        return make_job_record(job_id=job_id, project_id=self.reported_project_id or "trial")

    def control_job(self, job_id, action):
        self._record("control_job", job_id, action)
        self.control_calls.append((job_id, action))
        if action == "cancel" and self.record is not None:
            self.record.status = "cancelled"
        return {"job_id": job_id, "status": "cancelled", "stage": "cancelled"}

    def get_job(self, job_id):
        self._record("get_job", job_id)
        self.get_job_calls.append(job_id)
        if self.get_job_exc is not None:
            raise self.get_job_exc
        if self.record is not None:
            return self.record
        return make_job_record(job_id=job_id, project_id=self.reported_project_id or "trial")

    def get_review(self, project_id, revision=None):
        self._record("get_review", project_id)
        self.get_review_calls.append(project_id)
        if self.get_review_exc is not None:
            raise self.get_review_exc
        if self.review is not None:
            return self.review
        return make_review(
            project_id=project_id,
            origin=Origin.LIVE_GEMINI,
            mode=Mode.LIVE,
        )

    def get_observations(self, project_id, run_id=None):
        self._record("get_observations", project_id, run_id=run_id)
        self.observation_calls.append((project_id, run_id))
        if self.observations_exc is not None:
            raise self.observations_exc
        if self.observations is not None:
            return self.observations
        return ObservationList(
            project_id=project_id,
            run_id="run-1",
            detectors=get_default_detectors(),
            observations=[
                Observation(
                    id="obs-1",
                    run_id="run-1",
                    pts_ms=0,
                    question_id="task_start",
                    probability=0.91,
                    confidence=0.95,
                    origin=Origin.LIVE_GEMINI,
                    frame_label="F1 at 0 ms",
                ),
                Observation(
                    id="obs-2",
                    run_id="run-1",
                    pts_ms=8000,
                    question_id="action",
                    probability=None,
                    confidence=None,
                    origin=Origin.LIVE_GEMINI,
                    frame_label="F2 at 8000 ms",
                    error="malformed answer",
                ),
                Observation(
                    id="obs-3",
                    run_id="run-1",
                    pts_ms=10000,
                    question_id="error",
                    probability=0.93,
                    confidence=0.9,
                    origin=Origin.LIVE_GEMINI,
                    frame_label="F3 at 10000 ms",
                ),
            ],
        )

    def load_sample(self, project_id="sample"):
        self.load_sample_calls.append(project_id)
        raise AssertionError("live commands must never load the fixture sample")


def make_live_review(project_id="trial", *, status="complete", unscanned=None):
    from takefork.core.models import AnalysisStatus

    analysis_status = {
        "complete": AnalysisStatus.COMPLETE,
        "partial": AnalysisStatus.PARTIAL,
        "failed": AnalysisStatus.FAILED,
        "cancelled": AnalysisStatus.CANCELLED,
    }[status]
    return make_review(
        project_id=project_id,
        origin=Origin.LIVE_GEMINI,
        mode=Mode.LIVE,
        analysis_status=analysis_status,
        unscanned=unscanned or [],
    )
