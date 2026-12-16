from __future__ import annotations

import json
from pathlib import Path

import pytest
from cli_live_fakes import FakeLiveService, ServiceLikeError, make_live_review
from cli_test_helpers import make_events, make_job_record

from takefork.cli import _backend, _io
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    EXIT_PARTIAL,
    EXIT_UNAVAILABLE,
)
from takefork.core.models import (
    CustomDetectorInput,
    TimeRange,
)

RECORDING_NAME = "recording clip ü.mp4"


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / RECORDING_NAME
    path.write_bytes(b"fake video bytes; the fake service never decodes this")
    return path


def analyse_args(recording, *extra, project="trial", task="Join the waitlist", success="A confirmation says I joined"):
    return [
        "analyse",
        str(recording),
        "--project",
        project,
        "--task",
        task,
        "--success",
        success,
        *extra,
    ]


def use_service(monkeypatch, service):
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    return service


def set_tty(monkeypatch, value=True):
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: value)


def test_interactive_plan_consent_and_complete_summary(cli, monkeypatch, recording):
    service = use_service(monkeypatch, FakeLiveService())
    set_tty(monkeypatch, True)
    result = cli(analyse_args(recording), input="send\n")
    assert result.exit_code == EXIT_OK

    assert service.method_names() == [
        "key_status",
        "register_local_source",
        "build_plan",
        "approve_and_start_job",
        "wait_for_job",
        "get_review",
    ]
    assert service.register_calls[0][0] == recording
    assert service.register_calls[0][1] == "trial"
    request = service.plan_requests[0]
    assert request.task == "Join the waitlist"
    assert request.success_cue == "A confirmation says I joined"
    assert request.max_requests == 60
    assert request.included_spans is None
    assert request.custom_detectors == []

    out, err = result.stdout, result.stderr
    # Human summary on stdout; no plan/prompt/progress on stdout.
    assert "Analysis complete." in out
    assert "Project: trial" in out
    assert "Attempts (2):" in out
    assert "error" in out and "success" in out
    assert "Pair: a <-> b offset +2.000s" in out
    assert "Demo: demo.mp4" in out
    assert "evidence/attempt-a.mp4" in out
    assert "Usage: requests=4 retries=1 tokens_in=12000" in out
    assert "Next steps:" in out
    assert "takefork review trial" in out
    assert "Live analysis plan" not in out
    assert "Type 'send'" not in out

    # Plan disclosure, preview note, prompt and progress on stderr only.
    assert "Live analysis plan" in err
    assert "Project: trial" in err
    assert "Source duration: 00:36.000" in err
    assert "Task: Join the waitlist" in err
    assert "Success cue: A confirmation says I joined" in err
    assert "Model: gemini-decision-2 (Google Gemini)" in err
    assert "Key: available (environment)" in err
    assert "Requests: 4 planned" in err
    assert "hard cap 60" in err
    assert "refinement reserve 12" in err
    assert "16 candidate frame(s) in 4 window(s)" in err
    assert "Included spans: [00:00.000-00:36.000)" in err
    assert "Excluded spans: none" in err
    assert "Unscanned spans: none" in err
    assert "Detectors (7):" in err
    assert "task_start" in err and "threshold 0.80" in err
    assert "Preview frames (3): 00:00.000, 00:08.000, 00:18.000" in err
    assert "JPEG preview data is omitted" in err
    assert "What leaves this device:" in err
    assert "Selected JPEG frames from the included spans" in err
    assert "Billing:" in err
    assert "Terms:" in err
    assert "Gemini API terms: https://ai.google.dev/gemini-api/terms" in err
    assert "Consent: TakeFork will send selected frames" in err
    assert "Type 'send' to approve" in err
    assert "U0VDUkVUQkFTRTY0" not in err
    assert "U0VDUkVUQkFTRTY0" not in out
    # Plan and prompt come before the first progress event.
    assert err.index("Live analysis plan") < err.index("Type 'send'")
    assert err.index("Type 'send'") < err.index("[scoring]")
    # Progress lines show stage, counts, usage and skipped spans.
    assert "[scoring] running | 0/2 windows (2 remaining)" in err
    assert "requests=1" in err
    assert "tokens_in=unavailable" in err
    assert "1/2 windows (1 remaining)" in err
    assert "skipped=[00:14.000-00:18.000)" in err
    assert "[done] done" in err


def test_json_mode_stdout_is_pure_and_progress_stays_on_stderr(
    cli, monkeypatch, recording
):
    monkeypatch.setenv("GEMINI_API_KEY", "planted-analyse-secret-999")
    service = use_service(monkeypatch, FakeLiveService())
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert result.stdout.strip().startswith("{")
    assert "Live analysis plan" not in result.stdout
    assert "U0VDUkVUQkFTRTY0" not in result.stdout
    assert "Live analysis plan" in result.stderr
    assert "hard cap 5" in result.stderr
    assert "Type 'send'" not in result.stderr  # unattended: no prompt
    assert "planted-analyse-secret-999" not in (result.stdout + result.stderr)
    assert service.plan_requests[0].max_requests == 5
    assert service.load_sample_calls == []

    assert data["project_id"] == "trial"
    assert data["job_id"] == "job-1"
    assert data["plan_hash"] == "plan-hash-123"
    assert data["status"] == "complete"
    assert data["model"] == "gemini-decision-2"
    assert data["error"] is None
    assert data["analysis"]["status"] == "complete"
    assert [attempt["id"] for attempt in data["attempts"]] == ["a", "b"]
    assert data["attempts"][0]["outcome"] == "error"
    assert data["attempts"][1]["outcome"] == "success"
    assert data["pair"]["left"] == "a"
    assert data["pair"]["right"] == "b"
    assert data["pair"]["offset_ms"] == 2000
    assert data["demo"]["filename"] == "demo.mp4"
    assert data["evidence"][0]["filename"] == "evidence/attempt-a.mp4"
    assert data["usage"]["requests"] == 4
    assert data["usage"]["retries"] == 1
    assert data["usage"]["input_tokens"] == 12000
    assert data["unscanned_spans"] == []


def test_partial_status_prints_summary_json_and_exits_four(
    cli, monkeypatch, recording
):
    review = make_live_review(
        "trial", status="partial", unscanned=[TimeRange(start_ms=14000, end_ms=18000)]
    )
    use_service(
        monkeypatch,
        FakeLiveService(
            record=make_job_record(status="partial", stage="partial"),
            events=make_events(final_status="partial"),
            review=review,
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_PARTIAL
    data = json.loads(result.stdout)
    assert data["status"] == "partial"
    assert data["analysis"]["status"] == "partial"
    assert data["unscanned_spans"] == [{"start_ms": 14000, "end_ms": 18000}]
    assert "[partial]" in result.stderr
    assert "partially" in result.stderr
    assert "Traceback" not in result.stderr


def test_job_done_but_review_analysis_partial_exits_four(
    cli, monkeypatch, recording
):
    review = make_live_review(
        "trial", status="partial", unscanned=[TimeRange(start_ms=14000, end_ms=18000)]
    )
    use_service(
        monkeypatch,
        FakeLiveService(record=make_job_record(status="done"), review=review),
    )
    result = cli(analyse_args(recording, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_PARTIAL
    assert "Analysis partial" in result.stdout
    assert "Unscanned spans: [00:14.000-00:18.000)" in result.stdout
    assert "partial" in result.stderr.lower()


def test_failed_job_exit_three_and_json_summary(cli, monkeypatch, recording):
    service = use_service(
        monkeypatch,
        FakeLiveService(
            record=make_job_record(
                status="failed",
                stage="failed",
                error="Provider unavailable: HTTP 503",
            ),
            events=make_events(final_status="failed"),
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    data = json.loads(result.stdout)
    assert data["status"] == "failed"
    assert "Provider unavailable" in data["error"]
    assert "Analysis failed" in result.stderr
    assert "Traceback" not in result.stderr
    assert service.approve_calls == [("trial", "plan-hash-123")]


def test_wait_service_error_unauthorized_exits_three(cli, monkeypatch, recording):
    use_service(
        monkeypatch,
        FakeLiveService(
            wait_exc=ServiceLikeError(
                "unauthorized", "Gemini rejected the API key (401).", 401
            )
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    assert result.stdout == ""
    assert "Gemini rejected the API key" in result.stderr
    assert "Traceback" not in result.stderr


def test_approve_plan_mismatch_exits_two(cli, monkeypatch, recording):
    use_service(
        monkeypatch,
        FakeLiveService(
            start_exc=ServiceLikeError("plan_mismatch", "Plan is stale.", 409)
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5")
    )
    assert result.exit_code == EXIT_INVALID
    assert "Plan is stale" in result.stderr
    assert "Traceback" not in result.stderr


def test_user_cancel_interrupts_wait_cancels_job_and_exits_four(
    cli, monkeypatch, recording
):
    record = make_job_record(status="running", stage="scoring")
    service = use_service(
        monkeypatch,
        FakeLiveService(
            record=record,
            events=make_events(final_status="cancelled"),
            wait_exc=KeyboardInterrupt(),
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_PARTIAL
    assert service.control_calls == [("job-1", "cancel")]
    assert service.get_job_calls == ["job-1"]
    data = json.loads(result.stdout)
    assert data["status"] == "cancelled"
    assert "cancelled" in result.stderr.lower()
    assert "Traceback" not in result.stderr


def test_allow_send_without_max_requests_is_invalid_before_service(
    cli, monkeypatch, recording
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    result = cli(analyse_args(recording, "--allow-send"))
    assert result.exit_code == EXIT_INVALID
    assert "--allow-send" in result.stderr
    assert "--max-requests" in result.stderr
    assert "No frames were sent" in result.stderr
    assert result.stdout == ""

    # Same rule when a TTY is attached: --allow-send is explicitly unattended mode.
    set_tty(monkeypatch, True)
    result = cli(analyse_args(recording, "--allow-send"), input="send\n")
    assert result.exit_code == EXIT_INVALID
    assert "No frames were sent" in result.stderr


def test_non_tty_without_allow_send_refuses_exit_two(cli, monkeypatch, recording):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    set_tty(monkeypatch, False)
    result = cli(analyse_args(recording), input="send\n")
    assert result.exit_code == EXIT_INVALID
    assert "interactive" in result.stderr.lower()
    assert "--allow-send" in result.stderr
    assert "--max-requests" in result.stderr
    assert "No frames were sent" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("answer", ["no\n", "\n", "", "yes\n", "SEND\n", "send please\n"])
def test_interactive_decline_or_eof_sends_nothing(cli, monkeypatch, recording, answer):
    service = use_service(monkeypatch, FakeLiveService())
    set_tty(monkeypatch, True)
    result = cli(analyse_args(recording), input=answer)
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "Cancelled. No frames were sent." in result.stderr
    assert service.method_names() == ["key_status", "register_local_source", "build_plan"]
    assert service.approve_calls == []
    assert service.wait_calls == []
    assert service.control_calls == []
    assert "Live analysis plan" in result.stderr
    assert "Type 'send'" in result.stderr


def test_interactive_explicit_max_requests_is_respected(
    cli, monkeypatch, recording
):
    service = use_service(monkeypatch, FakeLiveService())
    set_tty(monkeypatch, True)
    result = cli(
        analyse_args(recording, "--max-requests", "12"), input="send\n"
    )
    assert result.exit_code == EXIT_OK
    assert service.plan_requests[0].max_requests == 12
    assert "hard cap 12" in result.stderr


def test_missing_key_exits_three_before_registering_or_sending(
    cli, monkeypatch, recording
):
    service = use_service(monkeypatch, FakeLiveService(key_available=False))
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    assert result.stdout == ""
    assert "GEMINI_API_KEY" in result.stderr
    assert "No frames were sent" in result.stderr
    assert service.method_names() == ["key_status"]
    assert "Live analysis plan" not in result.stderr


def test_missing_key_service_error_maps_to_exit_three(cli, monkeypatch, recording):
    service = use_service(
        monkeypatch,
        FakeLiveService(
            key_exc=ServiceLikeError(
                "missing_key", "No Gemini API key is available.", 400
            )
        ),
    )
    set_tty(monkeypatch, True)
    result = cli(analyse_args(recording), input="send\n")
    assert result.exit_code == EXIT_UNAVAILABLE
    assert result.stdout == ""
    assert "GEMINI_API_KEY" in result.stderr
    assert "Type 'send'" not in result.stderr
    assert service.approve_calls == []


def test_plan_key_unavailable_exits_three_before_prompt_or_start(
    cli, monkeypatch, recording
):
    service = use_service(
        monkeypatch, FakeLiveService(plan_key_available=False)
    )
    set_tty(monkeypatch, True)
    result = cli(analyse_args(recording), input="send\n")
    assert result.exit_code == EXIT_UNAVAILABLE
    assert result.stdout == ""
    assert "GEMINI_API_KEY" in result.stderr
    assert "Type 'send'" not in result.stderr
    assert service.approve_calls == []
    assert service.method_names() == ["key_status", "register_local_source", "build_plan"]


def test_missing_recording_exits_two_before_service(cli, monkeypatch, tmp_path):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    missing = tmp_path / "absent.mp4"
    result = cli(analyse_args(missing, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_INVALID
    assert "Recording not found" in result.stderr
    assert result.stdout == ""

    result = cli(analyse_args(tmp_path, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_INVALID
    assert "not a regular file" in result.stderr


def test_blank_task_success_invalid_project_and_bad_max_requests(
    cli, monkeypatch, recording
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    common = ["--allow-send", "--max-requests", "5"]
    result = cli(analyse_args(recording, *common, task="   "))
    assert result.exit_code == EXIT_INVALID
    assert "--task" in result.stderr
    result = cli(analyse_args(recording, *common, success=" "))
    assert result.exit_code == EXIT_INVALID
    assert "--success" in result.stderr
    result = cli(analyse_args(recording, *common, project="../bad"))
    assert result.exit_code == EXIT_INVALID
    assert "Invalid project id" in result.stderr
    for bad in ("0", "201", "-1"):
        result = cli(
            analyse_args(recording, "--allow-send", "--max-requests", bad)
        )
        assert result.exit_code == EXIT_INVALID
        assert "--max-requests" in result.stderr
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "abc")
    )
    assert result.exit_code == EXIT_INVALID
    result = cli(analyse_args(recording, *common, task="x" * 501))
    assert result.exit_code == EXIT_INVALID
    assert "500" in result.stderr
    result = cli(analyse_args(recording, *common, success="x" * 501))
    assert result.exit_code == EXIT_INVALID


@pytest.mark.parametrize(
    "bad_range",
    ["10s-5s", "nope", "0-1x", "10s-10s", "0-10s-20s", "0:99-1:00", ""],
)
def test_invalid_include_ranges_exit_two_before_service(
    cli, monkeypatch, recording, bad_range
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "5",
            "--include",
            bad_range,
        )
    )
    assert result.exit_code == EXIT_INVALID
    assert "--include" in result.stderr or "include" in result.stderr.lower()
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_include_ranges_are_parsed_normalized_and_passed(cli, monkeypatch, recording):
    service = use_service(monkeypatch, FakeLiveService())
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "10",
            "--include",
            "18s-32s",
            "--include",
            "0-10s",
            "--include",
            "5-15s",
            "--include",
            "0:20-0:30",
            "--json",
        )
    )
    assert result.exit_code == EXIT_OK
    spans = service.plan_requests[0].included_spans
    assert [(item.start_ms, item.end_ms) for item in spans] == [
        (0, 15000),
        (18000, 32000),
    ]

    service2 = use_service(monkeypatch, FakeLiveService())
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "10",
            "--include",
            "0:10-0:32",
            "--json",
        )
    )
    assert result.exit_code == EXIT_OK
    spans = service2.plan_requests[0].included_spans
    assert [(item.start_ms, item.end_ms) for item in spans] == [(10000, 32000)]

    service3 = use_service(monkeypatch, FakeLiveService())
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "10",
            "--include",
            "1000-2000",
            "--json",
        )
    )
    assert result.exit_code == EXIT_OK
    spans = service3.plan_requests[0].included_spans
    assert [(item.start_ms, item.end_ms) for item in spans] == [(1000, 2000)]


def _detector_file(tmp_path: Path, text: str, name: str = "detectors.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_valid_custom_detectors_loaded_into_plan_request(cli, monkeypatch, recording, tmp_path):
    service = use_service(monkeypatch, FakeLiveService())
    path = _detector_file(
        tmp_path,
        "version: 1\n"
        "detectors:\n"
        "  confirmation_visible:\n"
        '    question: "Is a confirmation of joining visible in the designated frame?"\n'
        "    threshold: 0.85\n",
    )
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "10",
            "--detectors",
            str(path),
            "--json",
        )
    )
    assert result.exit_code == EXIT_OK
    custom = service.plan_requests[0].custom_detectors
    assert custom == [
        CustomDetectorInput(
            id="confirmation_visible",
            question="Is a confirmation of joining visible in the designated frame?",
            threshold=0.85,
        )
    ]
    assert "confirmation_visible [custom, threshold 0.85]" in result.stderr
    json.loads(result.stdout)


@pytest.mark.parametrize(
    "content",
    [
        "not: [valid",
        "version: 2\ndetectors:\n  x:\n    question: q\n",
        "version: 1\ndetectors: {}\n",
        "version: 1\ndetectors:\n  error:\n    question: q\n",
        "version: 1\ndetectors:\n  x:\n    question: q\n    extra: 1\n",
        "version: 1\ndetectors:\n  x:\n    question: q\n    threshold: high\n",
        "version: 1\ndetectors:\n  x:\n    question: q\n    threshold: 1.5\n",
        "version: 1\ndetectors:\n  Bad:\n    question: q\n",
        "version: 1\ndetectors:\n  x:\n    question: q\n  x:\n    question: q2\n",
        "",
    ],
)
def test_invalid_detector_files_exit_two_before_service(
    cli, monkeypatch, recording, tmp_path, content
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    path = _detector_file(tmp_path, content)
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "10",
            "--detectors",
            str(path),
        )
    )
    assert result.exit_code == EXIT_INVALID
    assert "detector" in result.stderr.lower()
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_missing_detector_file_exits_two_before_service(cli, monkeypatch, recording, tmp_path):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    result = cli(
        analyse_args(
            recording,
            "--allow-send",
            "--max-requests",
            "10",
            "--detectors",
            str(tmp_path / "missing.yaml"),
        )
    )
    assert result.exit_code == EXIT_INVALID
    assert "Invalid detector file" in result.stderr
    assert result.stdout == ""


def test_service_errors_are_mapped_type_agnostically(cli, monkeypatch, recording):
    # Conflict status only (no code) while registering.
    use_service(
        monkeypatch,
        FakeLiveService(
            register_exc=ServiceLikeError(
                code=None, message="Project already exists.", status=409
            )
        ),
    )
    result = cli(analyse_args(recording, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_INVALID
    assert "Project already exists" in result.stderr
    assert "Traceback" not in result.stderr

    # Unsupported media code.
    use_service(
        monkeypatch,
        FakeLiveService(
            register_exc=ServiceLikeError(
                code="unsupported_media", message="Could not decode input.", status=422
            )
        ),
    )
    result = cli(analyse_args(recording, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_INVALID
    assert "Could not decode input" in result.stderr

    # 5xx availability error while registering.
    use_service(
        monkeypatch,
        FakeLiveService(
            register_exc=ServiceLikeError(code=None, message="Disk busy", status=503)
        ),
    )
    result = cli(analyse_args(recording, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "Disk busy" in result.stderr

    # Pydantic-style validation error from plan.
    from pydantic import BaseModel, ValidationError

    class M(BaseModel):
        value: int

    try:
        M(value="nope")
    except ValidationError as exc:
        validation_error = exc
    use_service(monkeypatch, FakeLiveService(plan_exc=validation_error))
    result = cli(analyse_args(recording, "--allow-send", "--max-requests", "5"))
    assert result.exit_code == EXIT_INVALID
    assert "Invalid input" in result.stderr
    assert "Traceback" not in result.stderr


def test_error_messages_redact_planted_api_key(cli, monkeypatch, recording):
    monkeypatch.setenv("GEMINI_API_KEY", "planted-register-secret-key")
    use_service(
        monkeypatch,
        FakeLiveService(
            register_exc=ServiceLikeError(
                code="internal", message="leaked planted-register-secret-key here", status=500
            )
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "planted-register-secret-key" not in (result.stdout + result.stderr)
    assert "[redacted]" in result.stderr
    assert "Traceback" not in result.stderr


def test_plan_warning_is_printed_to_stderr(cli, monkeypatch, recording):
    service = use_service(monkeypatch, FakeLiveService())
    monkeypatch.setattr(
        service,
        "build_plan",
        lambda project_id, request: __import__(
            "cli_test_helpers"
        ).make_plan(
            project_id,
            warning="Budget covers only the first 20s; later spans are unscanned.",
            unscanned_spans=[TimeRange(start_ms=20000, end_ms=36000)],
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_OK
    assert "WARNING: Budget covers only the first 20s" in result.stderr
    assert "Unscanned spans: [00:20.000-00:36.000)" in result.stderr


def test_review_fetch_failure_still_reports_job_status(cli, monkeypatch, recording):
    use_service(
        monkeypatch,
        FakeLiveService(
            get_review_exc=ServiceLikeError(
                code="not_found", message="review unavailable", status=404
            )
        ),
    )
    result = cli(
        analyse_args(recording, "--allow-send", "--max-requests", "5", "--json")
    )
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert data["status"] == "complete"
    assert data["attempts"] == []
    assert "could not load review state" in result.stderr.lower()


def test_summary_does_not_claim_complete_for_active_analysis_status():
    from takefork.cli import _summary
    from takefork.core.models import AnalysisStatus

    for status in (AnalysisStatus.NOT_STARTED, AnalysisStatus.PLANNED, AnalysisStatus.RUNNING):
        review = make_live_review("trial", status="complete")
        review.analysis.status = status
        assert _summary.determine_status(None, review) == "failed"
    planned = make_live_review("trial", status="complete")
    from takefork.core.models import AnalysisInfo

    planned.analysis = AnalysisInfo(status=AnalysisStatus.PLANNED)
    # A terminal job record still wins over a stale planned review summary.
    assert _summary.determine_status(make_job_record(status="done"), planned) == "complete"
