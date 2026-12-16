"""CLI exit codes and type-agnostic mapping of service/validation errors."""

from __future__ import annotations

import os
import re
from enum import Enum
from typing import Any

EXIT_OK = 0
EXIT_INVALID = 2
EXIT_UNAVAILABLE = 3
EXIT_PARTIAL = 4
EXIT_REVIEW = 5
EXIT_RENDER = 6

EXIT_DESCRIPTIONS = {
    EXIT_OK: "success",
    EXIT_INVALID: "invalid input",
    EXIT_UNAVAILABLE: "unavailable dependency or credential",
    EXIT_PARTIAL: "partial analysis",
    EXIT_REVIEW: "review needed",
    EXIT_RENDER: "render failure",
}

# Known service/error codes mapped to documented CLI exit codes.
_CODE_EXIT: dict[str, int] = {
    # credentials / unavailable dependencies -> 3
    "missing_key": EXIT_UNAVAILABLE,
    "key_unavailable": EXIT_UNAVAILABLE,
    "key_missing": EXIT_UNAVAILABLE,
    "invalid_key": EXIT_UNAVAILABLE,
    "unauthorized": EXIT_UNAVAILABLE,
    "forbidden": EXIT_UNAVAILABLE,
    "access_denied": EXIT_UNAVAILABLE,
    "dependency_missing": EXIT_UNAVAILABLE,
    "ffmpeg_missing": EXIT_UNAVAILABLE,
    "ffprobe_missing": EXIT_UNAVAILABLE,
    "sample_unavailable": EXIT_UNAVAILABLE,
    "sample_missing": EXIT_UNAVAILABLE,
    "provider_unavailable": EXIT_UNAVAILABLE,
    "network_unavailable": EXIT_UNAVAILABLE,
    "connection_error": EXIT_UNAVAILABLE,
    "service_unavailable": EXIT_UNAVAILABLE,
    "quota_exceeded": EXIT_UNAVAILABLE,
    # render failures -> 6
    "render_failed": EXIT_RENDER,
    "render_error": EXIT_RENDER,
    "export_failed": EXIT_RENDER,
    "encode_failed": EXIT_RENDER,
    # review needed -> 5
    "no_demo": EXIT_REVIEW,
    "review_required": EXIT_REVIEW,
    "needs_review": EXIT_REVIEW,
    "stale_revision": EXIT_REVIEW,
    # partial -> 4
    "partial": EXIT_PARTIAL,
    "analysis_partial": EXIT_PARTIAL,
    # invalid input -> 2
    "invalid_input": EXIT_INVALID,
    "validation_error": EXIT_INVALID,
    "bad_request": EXIT_INVALID,
    "not_found": EXIT_INVALID,
    "unsupported_media": EXIT_INVALID,
    "plan_mismatch": EXIT_INVALID,
    "job_conflict": EXIT_INVALID,
    "conflict": EXIT_INVALID,
    "project_conflict": EXIT_INVALID,
    "project_exists": EXIT_INVALID,
    "approval_required": EXIT_INVALID,
    "no_evidence": EXIT_INVALID,
    "no_outputs": EXIT_INVALID,
    "unknown_detector": EXIT_INVALID,
    "unscored_detector": EXIT_INVALID,
    "invalid_query": EXIT_INVALID,
    "query_error": EXIT_INVALID,
    "query_parse_error": EXIT_INVALID,
    "invalid_duration": EXIT_INVALID,
    "no_run": EXIT_INVALID,
    "no_observations": EXIT_INVALID,
    "invalid_detector": EXIT_INVALID,
    "detector_error": EXIT_INVALID,
    "invalid_args": EXIT_INVALID,
}

_API_KEY_PATTERN = re.compile(r"\bAIza[0-9A-Za-z_\-]{16,}\b")


class CliError(Exception):
    """An expected CLI failure with a user-facing message and exit code."""

    def __init__(
        self,
        message: str,
        exit_code: int = EXIT_INVALID,
        *,
        code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = int(exit_code)
        self.code = code
        self.details = details


def redact_secrets(text: str) -> str:
    """Remove API keys (environment value or Google key shape) from text."""
    if not text:
        return text
    secret = os.environ.get("GEMINI_API_KEY")
    if secret:
        secret = secret.strip()
        if len(secret) >= 6:
            text = text.replace(secret, "[redacted]")
    return _API_KEY_PATTERN.sub("[redacted]", text)


def clean_message(text: str) -> str:
    return redact_secrets(" ".join(str(text).split())).strip()


def unwrap_enum(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _first_attr(exc: BaseException, names: tuple[str, ...]) -> Any:
    for name in names:
        value = getattr(exc, name, None)
        if value is not None:
            return value
    return None


def _status_code(exc: BaseException) -> int | None:
    for name in ("status", "status_code", "http_status", "http_status_code"):
        value = getattr(exc, name, None)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    return None


def _is_validation_error(exc: BaseException) -> bool:
    return type(exc).__name__ == "ValidationError" and hasattr(exc, "errors")


def _is_detector_error(exc: BaseException) -> bool:
    return type(exc).__name__ == "DetectorConfigError"


def _format_validation_error(exc: BaseException) -> str:
    try:
        errors = exc.errors()  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - defensive
        return str(exc)
    if not errors:
        return str(exc)
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()) if part != "__root__")
    message = first.get("msg", "invalid value")
    if location:
        return f"{location}: {message}"
    return str(message)


def map_code_to_exit(code: str | None, status: int | None = None) -> int | None:
    if code:
        normalized = str(unwrap_enum(code)).strip().lower()
        if normalized in _CODE_EXIT:
            return _CODE_EXIT[normalized]
    if status is not None:
        if status in (401, 403):
            return EXIT_UNAVAILABLE
        if status == 408 or status == 429 or status >= 500:
            return EXIT_UNAVAILABLE
        if 400 <= status < 500:
            return EXIT_INVALID
    return None


def _append_hint(code: str | None, message: str, details: Any) -> str:
    normalized = str(unwrap_enum(code) or "").strip().lower()
    hint = ""
    if normalized in {"missing_key", "key_unavailable", "key_missing"}:
        hint = (
            "Set GEMINI_API_KEY in your environment before running live analysis "
            "and retry. No frames were sent."
        )
    elif normalized == "stale_revision":
        current = None
        if isinstance(details, dict):
            current = details.get("current_revision") or details.get("revision")
        if current is not None:
            hint = (
                f"The project is now at revision {current}. Run `takefork review` "
                "to check the latest changes before exporting again."
            )
        else:
            hint = (
                "The project changed since that revision. Run `takefork review` "
                "to check the latest changes before exporting again."
            )
    elif normalized in {"plan_mismatch"}:
        hint = "The plan is stale. Re-run the command to build a fresh plan."
    elif normalized in {"project_conflict", "project_exists", "conflict"}:
        hint = "Choose a new --project id or use the existing project with `takefork review`."
    elif normalized == "no_demo":
        hint = (
            "No clean demo take is available. Run `takefork review` to check the "
            "attempts, mark one manually, or retry analysis."
        )
    if hint and hint not in message:
        return f"{message}\n{hint}" if message else hint
    return message


def classify_service_error(
    exc: BaseException,
    *,
    default_exit: int = EXIT_INVALID,
) -> CliError | None:
    """Convert a service-like/validation exception into a ``CliError``.

    Deliberately type-agnostic: service errors may expose ``code``/``message``/
    ``status``/``details`` attributes (or a class named like ``ServiceError``).
    Returns ``None`` for ordinary exceptions the caller should handle itself.
    """
    if isinstance(exc, CliError):
        return exc
    if _is_detector_error(exc):
        return CliError(clean_message(str(exc)), EXIT_INVALID)
    if _is_validation_error(exc):
        return CliError(
            f"Invalid input: {clean_message(_format_validation_error(exc))}",
            EXIT_INVALID,
        )

    code = _first_attr(exc, ("code", "error_code"))
    if code is not None and not isinstance(code, (str, int)):
        code = unwrap_enum(code)
    message = _first_attr(exc, ("message", "detail", "msg"))
    status = _status_code(exc)
    details = getattr(exc, "details", None)
    class_name = type(exc).__name__
    service_like = (
        code is not None
        or status is not None
        or "ServiceError" in class_name
        or "ServiceException" in class_name
        or "ApiError" in class_name
        or "APIError" in class_name
    )
    if not service_like:
        return None

    if message is None or not str(message).strip():
        message = str(exc).strip() or class_name
    message = clean_message(str(message))
    normalized_code = str(unwrap_enum(code)).strip().lower() if code is not None else None
    exit_code = map_code_to_exit(normalized_code, status)
    if exit_code is None:
        exit_code = default_exit
    full_message = _append_hint(normalized_code, message, details)
    return CliError(full_message, exit_code, code=normalized_code, details=details)


def cli_error_from(exc: BaseException, *, default_exit: int = EXIT_INVALID) -> CliError:
    """Best-effort conversion for a caught exception; never leaks tracebacks."""
    converted = classify_service_error(exc, default_exit=default_exit)
    if converted is not None:
        return converted
    if isinstance(exc, KeyboardInterrupt):
        return CliError("Cancelled.", default_exit)
    message = clean_message(str(exc)) or type(exc).__name__
    return CliError(message, default_exit)


def is_not_found_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None)
    if code is not None:
        normalized = str(unwrap_enum(code)).strip().lower()
        if normalized in {"not_found", "project_not_found"}:
            return True
    status = _status_code(exc)
    if status == 404:
        return True
    return isinstance(exc, (FileNotFoundError, KeyError))
