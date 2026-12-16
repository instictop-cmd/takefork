"""Typed, sanitized errors for the TakeFork provider layer.

Every error message in this module is constructed from fixed text and numeric
status codes only.  Provider response bodies, headers (including the API key),
request URLs, filesystem paths and image bytes are never embedded in messages,
``repr`` output or exception causes.  Callers may show these messages to users
and write them to logs safely.
"""

from __future__ import annotations


class ProviderError(Exception):
    """Base class for sanitized provider failures."""

    code: str = "provider_error"
    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        retryable: bool | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds

    def __str__(self) -> str:
        return self.message

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(code={self.code!r}, status_code={self.status_code!r}, "
            f"retryable={self.retryable!r})"
        )


class MissingKeyError(ProviderError):
    code = "missing_key"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "No Gemini API key is available. Set GEMINI_API_KEY or provide a session key.",
            code="missing_key",
            retryable=False,
        )


class InvalidApiKeyError(ProviderError):
    code = "invalid_api_key"

    def __init__(self) -> None:
        super().__init__(
            "The Gemini API key contains invalid characters. Check GEMINI_API_KEY or the session key.",
            code="invalid_api_key",
            retryable=False,
        )


class AuthError(ProviderError):
    """HTTP 401/403: stop the queue and request key/access correction."""

    code = "auth_error"

    def __init__(self, status_code: int) -> None:
        super().__init__(
            f"Gemini rejected the API key or access (HTTP {status_code}). "
            "Check GEMINI_API_KEY or the session key and retry.",
            code="auth_error",
            status_code=status_code,
            retryable=False,
        )


class RateLimitError(ProviderError):
    code = "rate_limited"

    def __init__(self, status_code: int = 429, retry_after_seconds: float | None = None) -> None:
        super().__init__(
            f"Gemini rate limit or quota exceeded (HTTP {status_code}).",
            code="rate_limited",
            status_code=status_code,
            retryable=True,
            retry_after_seconds=retry_after_seconds,
        )


class ServerError(ProviderError):
    code = "server_error"

    def __init__(self, status_code: int, retry_after_seconds: float | None = None) -> None:
        super().__init__(
            f"Gemini service error (HTTP {status_code}).",
            code="server_error",
            status_code=status_code,
            retryable=True,
            retry_after_seconds=retry_after_seconds,
        )


class RequestTimeoutError(ProviderError):
    code = "timeout"

    def __init__(self, timeout_seconds: float | None = None) -> None:
        if timeout_seconds is None:
            message = "Gemini request timed out."
        else:
            message = f"Gemini request timed out after {timeout_seconds:g} s."
        super().__init__(message, code="timeout", retryable=True)


class TransportError(ProviderError):
    code = "transport_error"

    def __init__(self, error_type: str = "TransportError") -> None:
        super().__init__(
            f"Network error while contacting Gemini ({error_type}).",
            code="transport_error",
            retryable=True,
        )


class RequestRejectedError(ProviderError):
    """Non-retryable 4xx such as malformed request, unsupported media or safety."""

    def __init__(
        self, status_code: int, code: str, message: str, *, retryable: bool = False
    ) -> None:
        super().__init__(message, code=code, status_code=status_code, retryable=retryable)


class UnsupportedMediaError(RequestRejectedError):
    def __init__(self, status_code: int = 415) -> None:
        super().__init__(
            status_code,
            "unsupported_media",
            f"Gemini rejected the media type or content (HTTP {status_code}). "
            "No automatic retry was attempted.",
        )


class SafetyRefusalError(RequestRejectedError):
    def __init__(self, status_code: int = 422) -> None:
        super().__init__(
            status_code,
            "safety_refusal",
            f"Gemini refused or could not process the content (HTTP {status_code}). "
            "Review the selected frames before retrying.",
        )


class MalformedRequestError(RequestRejectedError):
    def __init__(self, status_code: int = 400) -> None:
        super().__init__(
            status_code,
            "invalid_request",
            f"Gemini rejected the request as malformed (HTTP {status_code}). "
            "No automatic retry was attempted.",
        )


class ResponseFormatError(ProviderError):
    """HTTP 200 whose body is not a usable Decisions JSON object."""

    code = "malformed_response"

    def __init__(self) -> None:
        super().__init__(
            "Gemini returned an unreadable or malformed response (HTTP 200).",
            code="malformed_response",
            status_code=200,
            retryable=False,
        )


class PromptValidationError(ValueError):
    """Invalid window/detector/question input before any request is built."""


class BudgetExhaustedError(ProviderError):
    code = "budget_exhausted"

    def __init__(self, message: str = "Request budget exhausted.") -> None:
        super().__init__(message, code="budget_exhausted", retryable=False)
