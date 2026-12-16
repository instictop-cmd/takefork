from __future__ import annotations

from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_RENDER,
    EXIT_REVIEW,
    EXIT_UNAVAILABLE,
    CliError,
    classify_service_error,
    clean_message,
    map_code_to_exit,
    redact_secrets,
)


class ServiceLike(Exception):
    def __init__(self, code=None, message="boom", status=None, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        if status is not None:
            self.status = status
        if details is not None:
            self.details = details


class StatusOnlyError(Exception):
    def __init__(self, status, message="status error"):
        super().__init__(message)
        self.status_code = status


class HasCodeOnly(Exception):
    def __init__(self, code):
        super().__init__("")
        self.code = code


def test_map_code_to_exit_documented_codes():
    assert map_code_to_exit("missing_key") == EXIT_UNAVAILABLE
    assert map_code_to_exit("unauthorized") == EXIT_UNAVAILABLE
    assert map_code_to_exit("provider_unavailable") == EXIT_UNAVAILABLE
    assert map_code_to_exit("render_failed") == EXIT_RENDER
    assert map_code_to_exit("no_demo") == EXIT_REVIEW
    assert map_code_to_exit("stale_revision") == EXIT_REVIEW
    assert map_code_to_exit("needs_review") == EXIT_REVIEW
    assert map_code_to_exit("invalid_input") == EXIT_INVALID
    assert map_code_to_exit("unknown_detector") == EXIT_INVALID
    assert map_code_to_exit("no_evidence") == EXIT_INVALID
    assert map_code_to_exit("unsupported_media") == EXIT_INVALID


def test_map_status_fallbacks():
    assert map_code_to_exit(None, 401) == EXIT_UNAVAILABLE
    assert map_code_to_exit(None, 403) == EXIT_UNAVAILABLE
    assert map_code_to_exit(None, 429) == EXIT_UNAVAILABLE
    assert map_code_to_exit(None, 503) == EXIT_UNAVAILABLE
    assert map_code_to_exit(None, 400) == EXIT_INVALID
    assert map_code_to_exit(None, 404) == EXIT_INVALID
    assert map_code_to_exit(None, 409) == EXIT_INVALID
    assert map_code_to_exit(None, 422) == EXIT_INVALID


def test_classify_service_error_with_code_and_status():
    converted = classify_service_error(ServiceLike(code="missing_key", status=400))
    assert isinstance(converted, CliError)
    assert converted.exit_code == EXIT_UNAVAILABLE
    assert "GEMINI_API_KEY" in converted.message

    converted = classify_service_error(ServiceLike(status=409, code="conflict"))
    assert converted.exit_code == EXIT_INVALID

    converted = classify_service_error(StatusOnlyError(404))
    assert converted.exit_code == EXIT_INVALID

    converted = classify_service_error(StatusOnlyError(500))
    assert converted.exit_code == EXIT_UNAVAILABLE


def test_classify_stale_revision_is_review_needed():
    converted = classify_service_error(
        ServiceLike(
            code="stale_revision",
            message="Revision mismatch.",
            status=409,
            details={"current_revision": 7},
        )
    )
    assert converted is not None
    assert converted.exit_code == EXIT_REVIEW
    assert "revision 7" in converted.message


def test_classify_validation_error():
    from pydantic import BaseModel, ValidationError

    class Model(BaseModel):
        count: int

    try:
        Model(count="not-an-int")
    except ValidationError as exc:
        converted = classify_service_error(exc)
    assert converted is not None
    assert converted.exit_code == EXIT_INVALID
    assert "Invalid input" in converted.message


def test_classify_detector_error():
    converted = classify_service_error(ValueError("plain"))
    assert converted is None

    class DetectorConfigError(ValueError):
        pass

    converted = classify_service_error(DetectorConfigError("bad yaml"))
    assert converted is not None
    assert converted.exit_code == EXIT_INVALID
    assert "bad yaml" in converted.message


def test_classify_returns_none_for_ordinary_exception():
    assert classify_service_error(RuntimeError("unexpected")) is None


def test_redaction_removes_env_key_and_google_key_shape(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-test-key")
    text = "failed with super-secret-test-key and AIzaSyA1234567890abcdefghijklmno"
    redacted = redact_secrets(text)
    assert "super-secret-test-key" not in redacted
    assert "AIzaSyA1234567890abcdefghijklmno" not in redacted
    assert "[redacted]" in redacted

    message = clean_message("  boom\n\n  with   key super-secret-test-key ")
    assert "super-secret-test-key" not in message
    assert "\n" not in message


def test_has_code_only_uses_exception_type_as_message():
    converted = classify_service_error(HasCodeOnly("invalid_input"))
    assert converted is not None
    assert converted.exit_code == EXIT_INVALID
    assert converted.message
