"""``takefork analyse`` and ``takefork verify-live`` orchestration."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from takefork.cli import _backend, _errors, _io
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    EXIT_PARTIAL,
    EXIT_UNAVAILABLE,
    CliError,
)
from takefork.cli._plan import EventPrinter, print_plan_summary
from takefork.cli._summary import (
    build_summary,
    failed_exit_code,
    print_analysis_summary,
)
from takefork.cli._validation import validate_project_id
from takefork.cli.durations import (
    DurationError,
    format_timecode,
    normalize_ranges,
    parse_include_range,
)
from takefork.core.detectors import (
    DetectorConfigError,
    custom_inputs_to_detectors,
    load_custom_detectors,
)
from takefork.core.models import (
    DEFAULT_MAX_REQUESTS,
    CustomDetectorInput,
    PlanRequest,
)

VERIFY_DEFAULT_TASK = "Join the waitlist"
VERIFY_DEFAULT_SUCCESS = "A confirmation says I joined"
_NO_KEY_MESSAGE = (
    "No Gemini API key is available. Set GEMINI_API_KEY in your environment "
    "(or enter one in the review UI) and retry. No frames were sent."
)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _validation_message(exc: BaseException) -> str:
    try:
        errors = exc.errors()  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - defensive
        return str(exc)
    if not errors:
        return str(exc)
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()) if part != "__root__")
    message = first.get("msg", "invalid value")
    return f"{location}: {message}" if location else str(message)


def _call_service(
    fn: Callable[[], Any],
    *,
    default_exit: int = EXIT_INVALID,
    context: str | None = None,
):
    try:
        return fn()
    except CliError:
        raise
    except Exception as exc:
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = _errors.classify_service_error(exc, default_exit=default_exit)
        if converted is not None:
            raise converted from None
        message = _errors.clean_message(str(exc)) or type(exc).__name__
        if context:
            message = f"{context}: {message}"
        raise CliError(message, default_exit) from None


def _preflight_source(recording: str) -> Path:
    if recording is None or not str(recording).strip():
        raise CliError("RECORDING path must not be empty.", EXIT_INVALID)
    raw = str(recording)
    path = Path(raw).expanduser()
    try:
        exists = path.exists()
    except OSError as exc:
        raise CliError(
            f"Cannot access recording '{raw}': {exc.strerror or exc}", EXIT_INVALID
        ) from None
    if not exists:
        raise CliError(f"Recording not found: {raw}", EXIT_INVALID)
    if not path.is_file():
        raise CliError(f"Recording is not a regular file: {raw}", EXIT_INVALID)
    if not os.access(path, os.R_OK):
        raise CliError(f"Recording is not readable: {raw}", EXIT_INVALID)
    return path


def _validate_text(value: str, flag: str) -> str:
    if value is None:
        raise CliError(f"{flag} is required.", EXIT_INVALID)
    text = str(value).strip()
    if not text:
        raise CliError(f"{flag} must not be blank.", EXIT_INVALID)
    if len(text) > 500:
        raise CliError(f"{flag} must be at most 500 characters.", EXIT_INVALID)
    return text


def _parse_includes(include: list[str] | None):
    if not include:
        return None
    parsed = []
    for index, raw in enumerate(include, start=1):
        if raw is None or not str(raw).strip():
            raise CliError(f"--include value #{index} must not be empty.", EXIT_INVALID)
        try:
            parsed.append(parse_include_range(str(raw)))
        except DurationError as exc:
            raise CliError(str(exc), EXIT_INVALID) from None
    return normalize_ranges(parsed)


def _load_detector_inputs(path_text: str) -> list[CustomDetectorInput]:
    path = Path(path_text).expanduser()
    try:
        definitions = load_custom_detectors(path)
        inputs = [
            CustomDetectorInput(
                id=item.id, question=item.question, threshold=item.threshold
            )
            for item in definitions
        ]
        # Validates built-in overrides, duplicates and count bounds.
        custom_inputs_to_detectors(inputs)
    except DetectorConfigError as exc:
        raise CliError(
            f"Invalid detector file '{path_text}': {exc}", EXIT_INVALID
        ) from None
    except ValidationError as exc:
        raise CliError(
            f"Invalid detector file '{path_text}': {_validation_message(exc)}",
            EXIT_INVALID,
        ) from None
    except (OSError, ValueError) as exc:
        raise CliError(
            f"Invalid detector file '{path_text}': {exc}", EXIT_INVALID
        ) from None
    return inputs


def _check_key(service) -> Any:
    status = _call_service(
        lambda: _backend.ensure_key_status(service),
        default_exit=EXIT_UNAVAILABLE,
    )
    if status is not None and _get(status, "available") is False:
        raise CliError(_NO_KEY_MESSAGE, EXIT_UNAVAILABLE, code="missing_key")
    return status


def _ensure_plan_key(plan: Any) -> None:
    plan_key = _get(plan, "key")
    if plan_key is not None and _get(plan_key, "available") is False:
        raise CliError(_NO_KEY_MESSAGE, EXIT_UNAVAILABLE, code="missing_key")


def _format_bytes(size: Any) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return ""
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KiB"
    if value < 1024 ** 3:
        return f"{value / (1024 * 1024):.1f} MiB"
    return f"{value / (1024 ** 3):.2f} GiB"


def _probe_duration(created: Any) -> int | None:
    probe = _get(created, "probe")
    duration = _get(probe, "duration_ms")
    try:
        return int(duration) if duration is not None else None
    except (TypeError, ValueError):
        return None


def _print_preflight(created: Any, project_id: str) -> None:
    project = _get(created, "project")
    probe = _get(created, "probe")
    source_name = _get(project, "source_name") or _get(project, "title")
    bits: list[str] = []
    if probe is not None:
        duration = _get(probe, "duration_ms")
        if duration is not None:
            bits.append(f"duration {format_timecode(int(duration))}")
        width = _get(probe, "width")
        height = _get(probe, "height")
        if width and height:
            bits.append(f"{width}x{height}")
        fps = _get(probe, "fps")
        if fps:
            with contextlib.suppress(TypeError, ValueError):
                bits.append(f"{float(fps):.2f} fps")
        size = _get(probe, "size_bytes")
        if size:
            bits.append(_format_bytes(size))
        if _get(probe, "audio_present"):
            bits.append("audio present (omitted from model input and exports)")
    source_label = source_name or "recording"
    _io.err_line(
        f"Registered project '{project_id}' from {source_label}"
        + (f" ({'; '.join(bits)})" if bits else "")
    )


def _build_plan(
    service,
    project_id: str,
    *,
    task: str,
    success: str,
    included_spans,
    max_requests: int,
    custom_detectors: list[CustomDetectorInput],
) -> Any:
    try:
        request = PlanRequest(
            task=task,
            success_cue=success,
            included_spans=included_spans,
            max_requests=max_requests,
            custom_detectors=custom_detectors,
        )
    except ValidationError as exc:
        raise CliError(
            f"Invalid plan input: {_validation_message(exc)}", EXIT_INVALID
        ) from None
    plan = _call_service(
        lambda: service.build_plan(project_id, request),
        default_exit=EXIT_INVALID,
        context="Could not build analysis plan",
    )
    return plan


def _start_job(service, project_id: str, plan_hash: str) -> str:
    created = _call_service(
        lambda: service.approve_and_start_job(project_id, plan_hash),
        default_exit=EXIT_INVALID,
        context="Could not start analysis",
    )
    job_id = _get(created, "job_id") or _get(created, "id")
    if not job_id:
        raise CliError("Service did not return a job id.", EXIT_INVALID)
    return str(job_id)


def _wait_for_job(service, job_id: str) -> tuple[Any, bool]:
    printer = EventPrinter()
    user_cancelled = False
    record = None
    try:
        record = service.wait_for_job(job_id, on_event=printer)
    except KeyboardInterrupt:
        user_cancelled = True
        _io.err_line("Cancelling analysis job...")
        try:
            service.control_job(job_id, "cancel")
        except Exception as exc:  # noqa: BLE001 - best effort on cancellation
            _io.err_line(
                f"Warning: could not cancel cleanly: {_errors.clean_message(str(exc))}"
            )
        getter = getattr(service, "get_job", None)
        if callable(getter):
            try:
                record = getter(job_id)
            except Exception:  # noqa: BLE001 - best effort
                record = None
    except Exception as exc:
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = _errors.classify_service_error(exc, default_exit=EXIT_UNAVAILABLE)
        if converted is not None:
            raise converted from None
        raise CliError(
            f"Analysis job failed: {_errors.clean_message(str(exc)) or type(exc).__name__}",
            EXIT_UNAVAILABLE,
        ) from None
    return record, user_cancelled


def _fetch_review(service, project_id: str) -> tuple[Any, str | None]:
    try:
        return _backend.get_review(service, project_id), None
    except Exception as exc:  # noqa: BLE001 - summary degrades honestly
        return None, _errors.clean_message(str(exc)) or type(exc).__name__


def _exit_for_summary(summary: dict[str, Any]) -> int:
    status = summary.get("status")
    if status == "complete":
        return EXIT_OK
    if status in {"partial", "cancelled"}:
        return EXIT_PARTIAL
    return failed_exit_code(summary.get("error_code"), summary.get("error"))


def _report_outcome(
    summary: dict[str, Any],
    *,
    json_output: bool,
    verify_live: bool,
    review_error: str | None,
    observations_error: str | None = None,
) -> int:
    status = summary.get("status")
    exit_code = _exit_for_summary(summary)
    if json_output:
        _io.emit_json(summary)
    else:
        print_analysis_summary(summary, verify_live=verify_live)

    label = "Live verification" if verify_live else "Analysis"
    if status == "failed":
        _io.err_line(f"{label} failed: {summary.get('error') or 'unknown error'}")
        if verify_live:
            _io.err_line("No fixture data was substituted for the live run.")
    elif status == "partial":
        _io.err_line(
            f"{label} finished partially; unscanned spans are listed above and "
            "no fixture data was substituted."
            if verify_live
            else f"{label} finished partially; see unscanned spans above."
        )
    elif status == "cancelled":
        _io.err_line(f"{label} cancelled; partial results were saved.")
    if review_error:
        _io.err_line(f"Warning: could not load review state: {review_error}")
    if observations_error:
        _io.err_line(f"Warning: could not load observations: {observations_error}")
    return exit_code


def run_analyse(
    recording: str,
    project_id: str,
    task: str,
    success: str,
    *,
    max_requests: int | None = None,
    detectors_path: str | None = None,
    allow_send: bool = False,
    include: list[str] | None = None,
    json_output: bool = False,
) -> int:
    source_path = _preflight_source(recording)
    project_id = validate_project_id(project_id)
    task_text = _validate_text(task, "--task")
    success_text = _validate_text(success, "--success")

    if max_requests is not None and not (1 <= int(max_requests) <= 200):
        raise CliError("--max-requests must be between 1 and 200.", EXIT_INVALID)

    if allow_send and max_requests is None:
        raise CliError(
            "Unattended approval requires both --allow-send and an explicit "
            "--max-requests N (for example --allow-send --max-requests 60). "
            "No frames were sent.",
            EXIT_INVALID,
        )
    interactive = _io.stdin_is_tty()
    if not allow_send and not interactive:
        raise CliError(
            "Refusing to send frames without confirmation because stdin is not an "
            "interactive terminal.\nRun in a terminal to review the plan and type "
            "'send', or for unattended use pass both --allow-send and --max-requests N. "
            "No frames were sent.",
            EXIT_INVALID,
        )
    effective_max = int(max_requests) if max_requests is not None else DEFAULT_MAX_REQUESTS

    included_spans = _parse_includes(include)
    custom_detectors = (
        _load_detector_inputs(str(detectors_path)) if detectors_path else []
    )

    service = _backend.get_service()
    key_status = _check_key(service)

    created = _call_service(
        lambda: service.register_local_source(
            source_path, project_id=project_id
        ),
        default_exit=EXIT_INVALID,
        context="Could not register recording",
    )
    registered_id = _backend.extract_project_id(created) or project_id
    _print_preflight(created, registered_id)

    plan = _build_plan(
        service,
        registered_id,
        task=task_text,
        success=success_text,
        included_spans=included_spans,
        max_requests=effective_max,
        custom_detectors=custom_detectors,
    )
    _ensure_plan_key(plan)
    print_plan_summary(
        plan,
        project_id=registered_id,
        source_duration_ms=_probe_duration(created),
        key_status=key_status,
    )
    plan_hash = _get(plan, "plan_hash")
    if not plan_hash:
        raise CliError("Plan response did not include a plan hash.", EXIT_INVALID)

    if not allow_send:
        approved = _io.prompt_typed(
            "Type 'send' to approve sending these selected frames to Google, "
            "or press Enter to cancel: ",
            "send",
        )
        if not approved:
            raise CliError(
                "Cancelled. No frames were sent.", EXIT_INVALID, code="cancelled"
            )

    job_id = _start_job(service, registered_id, str(plan_hash))
    record, user_cancelled = _wait_for_job(service, job_id)
    review, review_error = _fetch_review(service, registered_id)
    summary = build_summary(
        project_id=registered_id,
        job_id=job_id,
        plan_hash=str(plan_hash),
        record=record,
        review=review,
        model=_get(plan, "model"),
        user_cancelled=user_cancelled,
    )
    return _report_outcome(
        summary,
        json_output=json_output,
        verify_live=False,
        review_error=review_error,
    )


def run_verify_live(
    recording: str,
    *,
    task: str = VERIFY_DEFAULT_TASK,
    success: str = VERIFY_DEFAULT_SUCCESS,
    max_requests: int | None = None,
    allow_send: bool = False,
    json_output: bool = False,
) -> int:
    source_path = _preflight_source(recording)
    task_text = _validate_text(task, "--task")
    success_text = _validate_text(success, "--success")

    if not allow_send:
        raise CliError(
            "verify-live sends selected frames and your task to Google using your "
            "Gemini key and requires explicit opt-in.\nPass --allow-send together "
            "with --max-requests N (1-200). No frames were sent.",
            EXIT_INVALID,
        )
    if max_requests is None:
        raise CliError(
            "verify-live requires an explicit --max-requests N (1-200). "
            "No frames were sent.",
            EXIT_INVALID,
        )
    if not (1 <= int(max_requests) <= 200):
        raise CliError("--max-requests must be between 1 and 200.", EXIT_INVALID)
    effective_max = int(max_requests)

    service = _backend.get_service()
    key_status = _check_key(service)

    _io.err_line(
        "Real live verification: this run calls the Google Gemini provider. "
        "No fixture or replay fallback is used."
    )
    created = _call_service(
        lambda: service.register_local_source(source_path),
        default_exit=EXIT_INVALID,
        context="Could not register recording",
    )
    project_id = _backend.extract_project_id(created)
    if not project_id:
        raise CliError(
            "Service did not return a project id for the live verification run.",
            EXIT_INVALID,
        )
    _print_preflight(created, project_id)

    plan = _build_plan(
        service,
        project_id,
        task=task_text,
        success=success_text,
        included_spans=None,
        max_requests=effective_max,
        custom_detectors=[],
    )
    _ensure_plan_key(plan)
    print_plan_summary(
        plan,
        project_id=project_id,
        source_duration_ms=_probe_duration(created),
        key_status=key_status,
    )
    plan_hash = _get(plan, "plan_hash")
    if not plan_hash:
        raise CliError("Plan response did not include a plan hash.", EXIT_INVALID)

    job_id = _start_job(service, project_id, str(plan_hash))
    record, user_cancelled = _wait_for_job(service, job_id)

    review, review_error = _fetch_review(service, project_id)
    observations_value = None
    observations_error = None
    try:
        observations_value = service.get_observations(project_id)
    except Exception as exc:  # noqa: BLE001 - report honestly
        observations_error = _errors.clean_message(str(exc)) or type(exc).__name__

    summary = build_summary(
        project_id=project_id,
        job_id=job_id,
        plan_hash=str(plan_hash),
        record=record,
        review=review,
        model=_get(plan, "model"),
        observations=observations_value,
        verify_live=True,
        user_cancelled=user_cancelled,
    )
    if observations_error:
        summary["observations_error"] = observations_error

    origin = summary.get("source_origin")
    if str(origin) == "sample_hand_labeled":
        summary["status"] = "failed"
        summary["error_code"] = "fixture_origin"
        summary["error"] = (
            "Refusing to present fixture-origin results as live verification."
        )

    return _report_outcome(
        summary,
        json_output=json_output,
        verify_live=True,
        review_error=review_error,
        observations_error=observations_error,
    )
