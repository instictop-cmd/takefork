from __future__ import annotations

import json

import pytest
from cli_live_fakes import FakeLiveService, ServiceLikeError
from cli_test_helpers import make_events, make_job_record, make_review

from takefork.cli import _backend
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    EXIT_PARTIAL,
    EXIT_UNAVAILABLE,
)
from takefork.core.models import (
    AnalysisStatus,
    Mode,
    Origin,
    TimeRange,
    Usage,
)


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "my recording ü.mp4"
    path.write_bytes(b"fake recording bytes")
    return path


def verify_args(recording, *extra):
    return ["verify-live", str(recording), *extra]


def use_service(monkeypatch, service):
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    return service


def make_verify_review(project_id="live-verify", *, status="complete", unscanned=None):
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


def test_verify_live_requires_allow_send_and_explicit_max_requests(
    cli, monkeypatch, recording
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    for extra in ([], ["--allow-send"], ["--max-requests", "5"]):
        result = cli(verify_args(recording, *extra))
        assert result.exit_code == EXIT_INVALID
        assert "No frames were sent" in result.stderr
        assert result.stdout == ""
        assert "Traceback" not in result.stderr

    result = cli(verify_args(recording, "--allow-send"))
    assert "max-requests" in result.stderr
    result = cli(verify_args(recording, "--max-requests", "5"))
    assert "allow-send" in result.stderr


def test_verify_live_invalid_max_requests_and_blank_text(cli, monkeypatch, recording):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    for bad in ("0", "201", "-3", "abc"):
        result = cli(
            verify_args(
                recording, "--allow-send", "--max-requests", bad
            )
        )
        assert result.exit_code == EXIT_INVALID
        assert result.stdout == ""
    result = cli(
        verify_args(
            recording,
            "--allow-send",
            "--max-requests",
            "5",
            "--task",
            "  ",
        )
    )
    assert result.exit_code == EXIT_INVALID
    assert "--task" in result.stderr
    result = cli(
        verify_args(
            recording,
            "--allow-send",
            "--max-requests",
            "5",
            "--success",
            "",
        )
    )
    assert result.exit_code == EXIT_INVALID
    assert "--success" in result.stderr


def test_verify_live_missing_recording_exits_two_before_service(
    cli, monkeypatch, tmp_path
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    result = cli(
        verify_args(
            tmp_path / "absent.mp4", "--allow-send", "--max-requests", "5"
        )
    )
    assert result.exit_code == EXIT_INVALID
    assert "Recording not found" in result.stderr
    assert result.stdout == ""


def test_verify_live_no_key_exits_three_before_register_or_send(
    cli, monkeypatch, recording
):
    service = use_service(
        monkeypatch, FakeLiveService(key_available=False)
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    assert result.stdout == ""
    assert "GEMINI_API_KEY" in result.stderr
    assert "No frames were sent" in result.stderr
    assert service.method_names() == ["key_status"]
    assert service.load_sample_calls == []
    assert service.approve_calls == []


def test_verify_live_complete_json_stdout_and_honest_output(
    cli, monkeypatch, recording
):
    monkeypatch.setenv("GEMINI_API_KEY", "planted-verify-secret")
    service = use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(),
            record=make_job_record(project_id="live-verify", status="done"),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert result.stdout.strip().startswith("{")
    assert "Real live verification" in result.stderr
    assert "No fixture or replay fallback" in result.stderr
    assert "Live analysis plan" in result.stderr
    assert "What leaves this device:" in result.stderr
    assert "Type 'send'" not in result.stderr  # flags are the opt-in, no prompt
    assert "planted-verify-secret" not in (result.stdout + result.stderr)
    assert service.load_sample_calls == []
    assert service.method_names() == [
        "key_status",
        "register_local_source",
        "build_plan",
        "approve_and_start_job",
        "wait_for_job",
        "get_review",
        "get_observations",
    ]
    assert service.register_calls[0][1] is None  # service assigns a fresh id
    request = service.plan_requests[0]
    assert request.task == "Join the waitlist"
    assert request.success_cue == "A confirmation says I joined"
    assert request.max_requests == 5
    assert request.included_spans is None
    assert request.custom_detectors == []

    assert data["project_id"] == "live-verify"
    assert data["status"] == "complete"
    assert data["source_origin"] == "live_gemini"
    assert [obs["pts_ms"] for obs in data["observations"]] == [0, 8000, 10000]
    by_pts = {obs["pts_ms"]: obs for obs in data["observations"]}
    assert by_pts[0]["question_id"] == "task_start"
    assert by_pts[0]["probability"] == 0.91
    assert by_pts[0]["confidence"] == 0.95
    assert by_pts[0]["origin"] == "live_gemini"
    assert by_pts[8000]["probability"] is None
    assert by_pts[8000]["confidence"] is None
    assert by_pts[8000]["error"] == "malformed answer"
    assert by_pts[10000]["question_id"] == "error"
    assert data["coverage"]["unscanned_spans"] == []
    assert data["coverage"]["skipped_intervals"] == []
    assert data["usage"]["requests"] == 4


def test_verify_live_human_output_lists_observations_and_coverage(
    cli, monkeypatch, recording
):
    service = use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(),
            record=make_job_record(project_id="live-verify", status="done"),
        ),
    )
    result = cli(verify_args(recording, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_OK
    out = result.stdout
    assert "Live verification complete." in out
    assert "Project: live-verify" in out
    assert "Origin: live_gemini" in out
    assert "no fixture fallback" in out.lower()
    assert "Observations (3):" in out
    assert "00:00.000  task_start  p=0.910  confidence=0.950" in out
    assert "p=unknown  confidence=unknown" in out
    assert "error=malformed answer" in out
    assert "Coverage: scanned=[" in out
    assert "unscanned=none" in out
    assert "skipped=none" in out
    assert "Live accuracy remains unverified" in out
    assert "Real live verification" in result.stderr
    assert service.load_sample_calls == []


def test_verify_live_custom_task_and_success(cli, monkeypatch, recording):
    service = use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(),
            record=make_job_record(project_id="live-verify", status="done"),
        ),
    )
    result = cli(
        verify_args(
            recording,
            "--allow-send",
            "--max-requests",
            "8",
            "--task",
            "Export a report",
            "--success",
            "A CSV download appears",
            "--json",
        )
    )
    assert result.exit_code == EXIT_OK
    request = service.plan_requests[0]
    assert request.task == "Export a report"
    assert request.success_cue == "A CSV download appears"
    assert request.max_requests == 8
    assert "hard cap 8" in result.stderr


def test_verify_live_partial_exits_four_and_reports_coverage(
    cli, monkeypatch, recording
):
    review = make_verify_review(
        status="partial", unscanned=[TimeRange(start_ms=14000, end_ms=18000)]
    )
    service = use_service(
        monkeypatch,
        FakeLiveService(
            review=review,
            record=make_job_record(
                project_id="live-verify",
                status="partial",
                stage="partial",
                usage=Usage(requests=2, retries=0, input_tokens=1000),
            ),
            events=make_events(
                job_id="job-1", project_id="live-verify", final_status="partial"
            ),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_PARTIAL
    data = json.loads(result.stdout)
    assert data["status"] == "partial"
    assert data["coverage"]["unscanned_spans"] == [
        {"start_ms": 14000, "end_ms": 18000}
    ]
    assert "finished partially" in result.stderr
    assert "no fixture" in result.stderr.lower()
    assert service.load_sample_calls == []


def test_verify_live_failed_exits_three_without_fixture_fallback(
    cli, monkeypatch, recording
):
    use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(status="failed"),
            record=make_job_record(
                project_id="live-verify",
                status="failed",
                stage="failed",
                error="Provider unavailable: HTTP 503",
            ),
            events=make_events(
                job_id="job-1", project_id="live-verify", final_status="failed"
            ),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    data = json.loads(result.stdout)
    assert data["status"] == "failed"
    assert "Provider unavailable" in data["error"]
    assert "Live verification failed" in result.stderr
    assert "No fixture data was substituted" in result.stderr


def test_verify_live_interrupt_cancels_and_exits_four(cli, monkeypatch, recording):
    record = make_job_record(project_id="live-verify", status="running", stage="scoring")
    service = use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(status="partial"),
            record=record,
            events=make_events(
                job_id="job-1", project_id="live-verify", final_status="cancelled"
            ),
            wait_exc=KeyboardInterrupt(),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_PARTIAL
    assert service.control_calls == [("job-1", "cancel")]
    data = json.loads(result.stdout)
    assert data["status"] == "cancelled"
    assert "cancelled" in result.stderr.lower()


def test_verify_live_refuses_fixture_origin_results(cli, monkeypatch, recording):
    sample_review = make_review(
        project_id="live-verify",
        origin=Origin.SAMPLE_HAND_LABELED,
        mode=Mode.SAMPLE,
        analysis_status=AnalysisStatus.COMPLETE,
    )
    service = use_service(
        monkeypatch,
        FakeLiveService(
            review=sample_review,
            record=make_job_record(project_id="live-verify", status="done"),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code != EXIT_OK
    data = json.loads(result.stdout)
    assert data["status"] == "failed"
    assert data["error_code"] == "fixture_origin"
    assert "fixture" in result.stderr.lower()
    assert service.load_sample_calls == []


def test_verify_live_observation_fetch_failure_is_warned_not_hidden(
    cli, monkeypatch, recording
):
    use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(),
            record=make_job_record(project_id="live-verify", status="done"),
            observations_exc=ServiceLikeError(
                "not_found", "observations unavailable", 404
            ),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert data["observations"] == []
    assert "observations_error" in data
    assert "could not load observations" in result.stderr.lower()


def test_verify_live_wait_error_maps_to_exit_three(cli, monkeypatch, recording):
    use_service(
        monkeypatch,
        FakeLiveService(
            review=make_verify_review(),
            record=make_job_record(project_id="live-verify", status="running"),
            wait_exc=ServiceLikeError(
                "provider_unavailable", "Gemini is temporarily unavailable.", 503
            ),
        ),
    )
    result = cli(
        verify_args(recording, "--allow-send", "--max-requests", "5")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "temporarily unavailable" in result.stderr
    assert "Traceback" not in result.stderr
