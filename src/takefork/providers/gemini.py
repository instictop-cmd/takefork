"""Gemini Decision 2 (``v1beta/decisions``) adapter for TakeFork.

Synchronous HTTP client built on ``httpx``.  The endpoint is
``https://generativelanguage.googleapis.com/v1beta/decisions`` by default,
the model is ``gemini-decision-2`` and the API key is sent only in the
``x-goog-api-key`` request header (never in the URL, logs or exceptions).

Test seams: ``base_url`` (injectable endpoint), ``transport`` (an
``httpx.BaseTransport`` such as ``httpx.MockTransport``) or a fully injected
``http_client``, plus ``timeout``.  These exist for contract tests and local
mock servers; production callers use the defaults.

Response contract (PRD §4.3)::

    {
      "answers": {
        "f2_error": {"noul": 0.87, "confidence": 0.92},
        ...
      },
      "usage": {"total_input_tokens": 1234}
    }

``answers[key].noul`` is P(yes), inclusive 0..1.  ``confidence`` is parsed
separately (a high confidence with low noul is a confident "no").  Missing
fields, unexpected types (including booleans and numeric strings), NaN/inf
and out-of-range values become ``None`` with a short fixed error code; they
are never coerced to zero.  Missing or invalid usage is reported as
unavailable (``input_tokens=None``), never as zero.

Public API
----------
``GeminiDecisionClient(api_key=None, *, base_url=GEMINI_ENDPOINT,
model=GEMINI_MODEL, timeout=30.0, transport=None, http_client=None)``
    ``send_request(body, *, request_id=None) -> GeminiWindowResponse``
``parse_decisions_response(payload, expected_keys=None) -> ParsedDecisionsResponse``
``ParsedAnswer``, ``ParsedDecisionsResponse``, ``GeminiWindowResponse``
``auth_status(status_code) -> bool``
"""

from __future__ import annotations

import json
import math
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from takefork.core.models import GEMINI_ENDPOINT, GEMINI_KEY_ENV, GEMINI_MODEL

from .budget import parse_retry_after_header
from .errors import (
    AuthError,
    InvalidApiKeyError,
    MalformedRequestError,
    MissingKeyError,
    ProviderError,
    RateLimitError,
    RequestRejectedError,
    RequestTimeoutError,
    ResponseFormatError,
    SafetyRefusalError,
    ServerError,
    TransportError,
    UnsupportedMediaError,
)


@dataclass(frozen=True)
class ParsedAnswer:
    """Strictly parsed answer for one question key."""

    probability: float | None = None
    confidence: float | None = None
    probability_error: str | None = None
    confidence_error: str | None = None
    present: bool = False


@dataclass(frozen=True)
class ParsedDecisionsResponse:
    answers: dict[str, ParsedAnswer] = field(default_factory=dict)
    input_tokens: int | None = None
    usage_available: bool = False


@dataclass(frozen=True)
class GeminiWindowResponse(ParsedDecisionsResponse):
    request_id: str = ""
    status_code: int = 200


def _parse_unit_value(value: Any, label: str) -> tuple[float | None, str | None]:
    """Parse an inclusive [0, 1] probability/confidence with no defaults."""
    if value is None:
        return None, f"invalid_{label}_type"
    if isinstance(value, bool):
        return None, f"invalid_{label}_type"
    if not isinstance(value, (int, float)):
        return None, f"invalid_{label}_type"
    number = float(value)
    if not math.isfinite(number):
        return None, f"non_finite_{label}"
    if number < 0.0 or number > 1.0:
        return None, f"out_of_range_{label}"
    return number, None


def _parse_answer_entry(entry: Any) -> ParsedAnswer:
    if not isinstance(entry, Mapping):
        return ParsedAnswer(
            probability_error="invalid_answer",
            confidence_error="invalid_answer",
            present=False,
        )
    if "noul" not in entry:
        probability: float | None = None
        probability_error: str | None = "missing_probability"
    else:
        probability, probability_error = _parse_unit_value(entry.get("noul"), "probability")

    if "confidence" not in entry:
        confidence: float | None = None
        confidence_error: str | None = "missing_confidence"
    else:
        confidence, confidence_error = _parse_unit_value(entry.get("confidence"), "confidence")
    return ParsedAnswer(
        probability=probability,
        confidence=confidence,
        probability_error=probability_error,
        confidence_error=confidence_error,
        present=True,
    )


def _parse_usage(payload: Mapping[str, Any]) -> tuple[int | None, bool]:
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return None, False
    raw = usage.get("total_input_tokens")
    if type(raw) is int and raw >= 0:
        return raw, True
    return None, False


def parse_decisions_response(
    payload: Any,
    expected_keys: Sequence[str] | None = None,
) -> ParsedDecisionsResponse:
    """Parse a Decisions JSON object without filling defaults for unknowns.

    Raises ``ResponseFormatError`` when ``payload`` is not a JSON object.
    Missing or non-object ``answers`` yields unknown answers for every
    expected key rather than a default score.
    """
    if not isinstance(payload, Mapping):
        raise ResponseFormatError()
    raw_answers = payload.get("answers")
    if expected_keys is None:
        if isinstance(raw_answers, Mapping):
            keys = [key for key in raw_answers if isinstance(key, str)]
        else:
            keys = []
    else:
        keys = [str(key) for key in expected_keys]

    parsed: dict[str, ParsedAnswer] = {}
    if raw_answers is None or not isinstance(raw_answers, Mapping):
        error_code = "missing_answers" if raw_answers is None else "invalid_answers"
        for key in keys:
            parsed[key] = ParsedAnswer(
                probability_error=error_code,
                confidence_error=error_code,
                present=False,
            )
    else:
        for key in keys:
            if key not in raw_answers:
                parsed[key] = ParsedAnswer(
                    probability_error="missing_answer",
                    confidence_error="missing_answer",
                    present=False,
                )
            else:
                parsed[key] = _parse_answer_entry(raw_answers[key])

    input_tokens, usage_available = _parse_usage(payload)
    return ParsedDecisionsResponse(
        answers=parsed,
        input_tokens=input_tokens,
        usage_available=usage_available,
    )


def auth_status(status_code: int) -> bool:
    return status_code in (401, 403)


def _validate_api_key(api_key: str | None) -> str:
    if api_key is None:
        api_key = os.environ.get(GEMINI_KEY_ENV)
    if api_key is None:
        raise MissingKeyError()
    if not isinstance(api_key, str):
        raise InvalidApiKeyError()
    cleaned = api_key.strip()
    if not cleaned:
        raise MissingKeyError()
    # Header-safe printable ASCII without spaces/control characters.
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in cleaned):
        raise InvalidApiKeyError()
    return cleaned


def _resolve_endpoint(base_url: str) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("base_url must be a non-empty absolute http(s) URL")
    parts = urlsplit(base_url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("base_url must be an absolute http(s) URL")
    if parts.query or parts.fragment:
        raise ValueError("base_url must not contain a query string or fragment")
    path = parts.path.rstrip("/")
    if not path:
        path = "/v1beta/decisions"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


class GeminiDecisionClient:
    """Thin, sanitized Decisions API client.

    ``api_key=None`` reads ``GEMINI_API_KEY`` once at construction.  The key
    is held only in memory and sent only in the ``x-goog-api-key`` header.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = GEMINI_ENDPOINT,
        model: str = GEMINI_MODEL,
        timeout: float | httpx.Timeout = 30.0,
        transport: httpx.BaseTransport | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._api_key = _validate_api_key(api_key)
        self.endpoint = _resolve_endpoint(base_url)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        self.model = model.strip()
        self._timeout_label: float | None
        if isinstance(timeout, httpx.Timeout):
            timeout_config: float | httpx.Timeout = timeout
            self._timeout_label = None
        else:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ValueError("timeout must be a positive number of seconds")
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout must be a positive number of seconds")
            timeout_config = float(timeout)
            self._timeout_label = float(timeout)
        if transport is not None and http_client is not None:
            raise ValueError("provide either transport or http_client, not both")
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            client_kwargs: dict[str, Any] = {
                "timeout": timeout_config,
                "follow_redirects": False,
            }
            if transport is not None:
                client_kwargs["transport"] = transport
            self._client = httpx.Client(**client_kwargs)
            self._owns_client = True
        self._closed = False

    def __repr__(self) -> str:
        return f"GeminiDecisionClient(model={self.model!r}, key=<redacted>)"

    __str__ = __repr__

    def _headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self._api_key,
            "accept": "application/json",
        }

    def _classify_status(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        retry_after = parse_retry_after_header(response.headers.get("retry-after"))
        if status in (401, 403):
            return AuthError(status)
        if status == 429:
            return RateLimitError(status, retry_after)
        if status == 408:
            return RequestTimeoutError(self._timeout_label)
        if 500 <= status <= 599:
            return ServerError(status, retry_after)
        if status == 400:
            return MalformedRequestError(status)
        if status == 413:
            return RequestRejectedError(
                413,
                "payload_too_large",
                "Gemini rejected the request as too large (HTTP 413). No automatic retry was attempted.",
            )
        if status == 415:
            return UnsupportedMediaError(status)
        if status == 422:
            return SafetyRefusalError(status)
        if status == 451:
            return RequestRejectedError(
                451,
                "blocked_content",
                "Gemini blocked the request content (HTTP 451). Review the selected frames before retrying.",
            )
        if 400 <= status <= 499:
            return RequestRejectedError(
                status,
                "request_rejected",
                f"Gemini rejected the request (HTTP {status}). No automatic retry was attempted.",
            )
        return RequestRejectedError(
            status,
            "unexpected_status",
            f"Gemini returned an unexpected HTTP status ({status}). No automatic retry was attempted.",
        )

    def send_request(
        self,
        body: Mapping[str, Any],
        *,
        request_id: str | None = None,
    ) -> GeminiWindowResponse:
        """POST one Decisions request and parse the response strictly.

        Every call performs exactly one outbound HTTP request; retries and
        budget accounting live in the pipeline.
        """
        if self._closed:
            raise ProviderError("Gemini client is closed.", code="client_closed")
        if not isinstance(body, Mapping):
            raise ValueError("request body must be a mapping")
        rid = request_id or uuid.uuid4().hex
        raw_questions = body.get("questions")
        expected_keys: list[str] | None = None
        if isinstance(raw_questions, Mapping):
            expected_keys = [str(key) for key in raw_questions]

        try:
            response = self._client.post(
                self.endpoint,
                headers=self._headers(),
                json=dict(body),
            )
        except httpx.TimeoutException:
            raise RequestTimeoutError(self._timeout_label) from None
        except httpx.TransportError as exc:
            raise TransportError(type(exc).__name__) from None
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Gemini client transport error ({type(exc).__name__}).",
                code="transport_error",
                retryable=True,
            ) from None
        except Exception as exc:  # noqa: BLE001 - never leak raw exception content
            raise ProviderError(
                f"Unexpected client error ({type(exc).__name__}).",
                code="client_error",
                retryable=False,
            ) from None

        if response.status_code != 200:
            raise self._classify_status(response) from None

        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError):
            raise ResponseFormatError() from None
        parsed = parse_decisions_response(payload, expected_keys)
        return GeminiWindowResponse(
            answers=parsed.answers,
            input_tokens=parsed.input_tokens,
            usage_available=parsed.usage_available,
            request_id=rid,
            status_code=response.status_code,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> GeminiDecisionClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
