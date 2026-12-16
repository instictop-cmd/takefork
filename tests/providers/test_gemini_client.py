from __future__ import annotations

import json
import logging

import httpx
import pytest
from _helpers import (
    BASE_URL,
    PLANTED_PATH,
    TEST_KEY,
    make_client,
)

from takefork.providers.errors import (
    AuthError,
    MalformedRequestError,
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
from takefork.providers.gemini import (
    GeminiDecisionClient,
    parse_decisions_response,
)

KEYS = ["f1_error", "f1_success"]


def _body() -> dict:
    return {
        "model": "gemini-decision-2",
        "input": [{"type": "text", "text": "preamble"}],
        "questions": {
            "f1_error": {"type": "noul", "instructions": "In F1..."},
            "f1_success": {"type": "noul", "instructions": "In F1..."},
        },
    }


# ---------------------------------------------------------------------------
# Strict response parsing
# ---------------------------------------------------------------------------


def test_probability_inclusive_zero_one_mid_and_confidence_separate():
    payload = {
        "answers": {
            "zero": {"noul": 0, "confidence": 0.99},
            "one": {"noul": 1.0, "confidence": 0.1},
            "mid": {"noul": 0.42, "confidence": 0.8},
            "conf_only_prob_missing": {"confidence": 0.9},
            "conf_missing": {"noul": 0.3},
        },
        "usage": {"total_input_tokens": 777},
    }
    parsed = parse_decisions_response(
        payload,
        ["zero", "one", "mid", "conf_only_prob_missing", "conf_missing"],
    )
    assert parsed.answers["zero"].probability == 0.0
    assert parsed.answers["zero"].confidence == 0.99
    assert parsed.answers["one"].probability == 1.0
    assert parsed.answers["one"].confidence == 0.1
    assert parsed.answers["mid"].probability == 0.42
    assert parsed.answers["mid"].confidence == 0.8
    assert parsed.answers["conf_only_prob_missing"].probability is None
    assert parsed.answers["conf_only_prob_missing"].probability_error == "missing_probability"
    assert parsed.answers["conf_only_prob_missing"].confidence == 0.9
    assert parsed.answers["conf_missing"].probability == 0.3
    assert parsed.answers["conf_missing"].confidence is None
    assert parsed.answers["conf_missing"].confidence_error == "missing_confidence"
    assert parsed.input_tokens == 777
    assert parsed.usage_available is True


@pytest.mark.parametrize(
    "bad_value, expected_error",
    [
        ("0.5", "invalid_probability_type"),
        (None, "invalid_probability_type"),
        (True, "invalid_probability_type"),
        (False, "invalid_probability_type"),
        ([0.5], "invalid_probability_type"),
        ({"value": 0.5}, "invalid_probability_type"),
        (float("nan"), "non_finite_probability"),
        (float("inf"), "non_finite_probability"),
        (float("-inf"), "non_finite_probability"),
        (-0.0001, "out_of_range_probability"),
        (1.0001, "out_of_range_probability"),
    ],
)
def test_invalid_probabilities_become_unknown_never_zero(bad_value, expected_error):
    payload = {"answers": {"f1_error": {"noul": bad_value, "confidence": 0.9}}}
    parsed = parse_decisions_response(payload, ["f1_error"])
    answer = parsed.answers["f1_error"]
    assert answer.probability is None
    assert answer.probability_error == expected_error
    assert answer.confidence == 0.9


@pytest.mark.parametrize(
    "bad_value, expected_error",
    [
        ("0.9", "invalid_confidence_type"),
        (True, "invalid_confidence_type"),
        (float("nan"), "non_finite_confidence"),
        (1.5, "out_of_range_confidence"),
        (-0.1, "out_of_range_confidence"),
    ],
)
def test_invalid_confidence_is_unknown_but_probability_preserved(bad_value, expected_error):
    payload = {"answers": {"f1_error": {"noul": 0.75, "confidence": bad_value}}}
    parsed = parse_decisions_response(payload, ["f1_error"])
    answer = parsed.answers["f1_error"]
    assert answer.probability == 0.75
    assert answer.confidence is None
    assert answer.confidence_error == expected_error


def test_missing_answers_and_entries_are_unknown_not_failed_zero():
    parsed = parse_decisions_response(
        {"answers": {"f1_error": {"noul": 0.9}}},
        KEYS,
    )
    assert parsed.answers["f1_error"].probability == 0.9
    missing = parsed.answers["f1_success"]
    assert missing.probability is None and missing.confidence is None
    assert missing.probability_error == "missing_answer"
    assert missing.present is False

    no_answers = parse_decisions_response({"usage": {"total_input_tokens": 10}}, KEYS)
    for key in KEYS:
        answer = no_answers.answers[key]
        assert answer.probability is None
        assert answer.probability_error == "missing_answers"
    assert no_answers.input_tokens == 10

    bad_answers = parse_decisions_response({"answers": ["nope"]}, KEYS)
    assert bad_answers.answers["f1_error"].probability is None
    assert bad_answers.answers["f1_error"].probability_error == "invalid_answers"

    bad_entry = parse_decisions_response({"answers": {"f1_error": 0.8}}, ["f1_error"])
    assert bad_entry.answers["f1_error"].probability is None
    assert bad_entry.answers["f1_error"].probability_error == "invalid_answer"

    extra = parse_decisions_response(
        {"answers": {"f1_error": {"noul": 0.1, "unexpected": True}, "unexpected_key": 1}},
        ["f1_error"],
    )
    assert set(extra.answers) == {"f1_error"}
    assert extra.answers["f1_error"].probability == 0.1


def test_non_object_payload_raises_response_format_error():
    with pytest.raises(ResponseFormatError):
        parse_decisions_response(["not", "an", "object"], KEYS)
    with pytest.raises(ResponseFormatError):
        parse_decisions_response("nope", KEYS)
    with pytest.raises(ResponseFormatError):
        parse_decisions_response(None, KEYS)


@pytest.mark.parametrize(
    "usage, expected_tokens, expected_available",
    [
        (None, None, False),
        ({}, None, False),
        ({"total_input_tokens": None}, None, False),
        ({"total_input_tokens": True}, None, False),
        ({"total_input_tokens": "100"}, None, False),
        ({"total_input_tokens": 100.0}, None, False),
        ({"total_input_tokens": -1}, None, False),
        ({"total_input_tokens": 0}, 0, True),
        ({"total_input_tokens": 42}, 42, True),
        ("bad", None, False),
    ],
)
def test_usage_missing_or_invalid_is_unavailable_never_zero(
    usage, expected_tokens, expected_available
):
    payload = {"answers": {"f1_error": {"noul": 0.5}}}
    if usage is not None:
        payload["usage"] = usage
    parsed = parse_decisions_response(payload, ["f1_error"])
    assert parsed.input_tokens == expected_tokens
    assert parsed.usage_available is expected_available


# ---------------------------------------------------------------------------
# HTTP transport and failure classification
# ---------------------------------------------------------------------------


def _client_with_status(status: int, *, body=None, headers=None, raw_content=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if raw_content is not None:
            return httpx.Response(status, content=raw_content, headers=headers or {})
        return httpx.Response(status, json=body if body is not None else {}, headers=headers or {})

    return make_client(handler)


def test_success_response_parsed_through_client_with_usage():
    secret_body = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal secret_body
        secret_body = json.loads(request.content)
        assert secret_body["questions"].keys() == set(KEYS)
        return httpx.Response(
            200,
            json={
                "answers": {
                    "f1_error": {"noul": 0.87, "confidence": 0.92},
                    "f1_success": {"noul": 0.03, "confidence": 0.95},
                },
                "usage": {"total_input_tokens": 1234},
            },
        )

    client = make_client(handler)
    try:
        response = client.send_request(_body(), request_id="req-1")
    finally:
        client.close()
    assert response.request_id == "req-1"
    assert response.status_code == 200
    assert response.answers["f1_error"].probability == 0.87
    assert response.answers["f1_error"].confidence == 0.92
    assert response.answers["f1_success"].probability == 0.03
    assert response.input_tokens == 1234
    assert response.usage_available is True


def test_success_response_missing_usage_is_unavailable():
    client = _client_with_status(200, body={"answers": {"f1_error": {"noul": 0.5}}})
    try:
        response = client.send_request(_body())
    finally:
        client.close()
    assert response.input_tokens is None
    assert response.usage_available is False
    assert response.answers["f1_success"].probability is None


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_non_retryable_access_errors_without_body_leak(status):
    headers = {"x-echo-secret": TEST_KEY}
    body = {"error": f"denied for key {TEST_KEY} at {PLANTED_PATH}"}
    client = _client_with_status(status, body=body, headers=headers)
    try:
        with pytest.raises(AuthError) as info:
            client.send_request(_body())
    finally:
        client.close()
    err = info.value
    assert err.code == "auth_error"
    assert err.status_code == status
    assert err.retryable is False
    message = str(err)
    assert "key" in message.lower() or "access" in message.lower()
    assert TEST_KEY not in message
    assert PLANTED_PATH not in message
    assert "denied for key" not in message
    assert TEST_KEY not in repr(err)
    assert err.__cause__ is None


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_5xx_is_retryable_and_parses_retry_after(status):
    client = _client_with_status(
        status,
        body={"error": "SECRET-UPSTREAM-BODY"},
        headers={"Retry-After": "2.5"},
    )
    try:
        with pytest.raises(ServerError) as info:
            client.send_request(_body())
    finally:
        client.close()
    err = info.value
    assert err.code == "server_error"
    assert err.status_code == status
    assert err.retryable is True
    assert err.retry_after_seconds == 2.5
    assert "SECRET-UPSTREAM-BODY" not in str(err)


def test_429_rate_limit_parses_retry_after_seconds_and_date():
    client = _client_with_status(
        429, body={"error": "SECRET-RATE-BODY"}, headers={"Retry-After": "7"}
    )
    try:
        with pytest.raises(RateLimitError) as info:
            client.send_request(_body())
    finally:
        client.close()
    err = info.value
    assert err.code == "rate_limited"
    assert err.status_code == 429
    assert err.retryable is True
    assert err.retry_after_seconds == 7.0
    assert "SECRET-RATE-BODY" not in str(err)

    date_client = _client_with_status(
        429, body={}, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}
    )
    try:
        with pytest.raises(RateLimitError) as date_info:
            date_client.send_request(_body())
    finally:
        date_client.close()
    # Past date -> 0 seconds, still a valid numeric retry_after.
    assert date_info.value.retry_after_seconds == 0.0


@pytest.mark.parametrize(
    "status, error_type, code",
    [
        (400, MalformedRequestError, "invalid_request"),
        (413, RequestRejectedError, "payload_too_large"),
        (415, UnsupportedMediaError, "unsupported_media"),
        (422, SafetyRefusalError, "safety_refusal"),
        (451, RequestRejectedError, "blocked_content"),
        (418, RequestRejectedError, "request_rejected"),
        (301, RequestRejectedError, "unexpected_status"),
    ],
)
def test_non_retryable_status_classification(status, error_type, code):
    client = _client_with_status(status, body={"error": f"body {TEST_KEY}"})
    try:
        with pytest.raises(error_type) as info:
            client.send_request(_body())
    finally:
        client.close()
    err = info.value
    assert err.code == code
    assert err.status_code == status
    assert err.retryable is False
    assert TEST_KEY not in str(err)
    assert TEST_KEY not in repr(err)


@pytest.mark.parametrize(
    "raw_content",
    [b"not json", b"[1, 2, 3]", b'"string"', b"42", b'{"answers": '],
)
def test_malformed_200_is_non_retryable_response_format_error(raw_content):
    client = _client_with_status(200, raw_content=raw_content)
    try:
        with pytest.raises(ResponseFormatError) as info:
            client.send_request(_body())
    finally:
        client.close()
    err = info.value
    assert err.code == "malformed_response"
    assert err.status_code == 200
    assert err.retryable is False
    assert raw_content.decode("utf-8", "ignore") not in str(err)


def test_json_nan_in_200_becomes_unknown_not_crash():
    raw = b'{"answers": {"f1_error": {"noul": NaN, "confidence": 0.5}}}'
    client = _client_with_status(200, raw_content=raw)
    try:
        response = client.send_request(_body())
    finally:
        client.close()
    assert response.answers["f1_error"].probability is None
    assert response.answers["f1_error"].probability_error == "non_finite_probability"
    assert response.answers["f1_error"].confidence == 0.5


def test_timeout_transport_and_unexpected_exceptions_are_sanitized():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out {TEST_KEY} {PLANTED_PATH}")

    client = make_client(timeout_handler, timeout=1.5)
    try:
        with pytest.raises(RequestTimeoutError) as info:
            client.send_request(_body())
    finally:
        client.close()
    err = info.value
    assert err.code == "timeout"
    assert err.retryable is True
    assert "1.5" in str(err)
    assert TEST_KEY not in str(err) and PLANTED_PATH not in str(err)
    assert err.__cause__ is None and err.__context__ is None or err.__suppress_context__
    assert err.__cause__ is None

    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed {TEST_KEY} {PLANTED_PATH}")

    client = make_client(connect_handler)
    try:
        with pytest.raises(TransportError) as transport_info:
            client.send_request(_body())
    finally:
        client.close()
    terr = transport_info.value
    assert terr.code == "transport_error"
    assert terr.retryable is True
    assert "ConnectError" in str(terr)
    assert TEST_KEY not in str(terr) and PLANTED_PATH not in str(terr)
    assert terr.__cause__ is None

    def boom_handler(request: httpx.Request) -> httpx.Response:
        raise ValueError(f"boom {TEST_KEY} {PLANTED_PATH}")

    client = make_client(boom_handler)
    try:
        with pytest.raises(ProviderError) as boom_info:
            client.send_request(_body())
    finally:
        client.close()
    boom = boom_info.value
    assert boom.code == "client_error"
    assert boom.retryable is False
    assert "ValueError" in str(boom)
    assert TEST_KEY not in str(boom) and PLANTED_PATH not in str(boom)
    assert boom.__cause__ is None


def test_client_does_not_log_key_path_or_body(caplog):
    secret_body = f"SECRET-BODY {TEST_KEY} {PLANTED_PATH}"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=secret_body, headers={"x-debug": TEST_KEY})

    client = make_client(handler)
    with caplog.at_level(logging.DEBUG):
        try:
            with pytest.raises(ServerError) as info:
                client.send_request(_body())
        finally:
            client.close()
    all_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert TEST_KEY not in all_logs
    assert PLANTED_PATH not in all_logs
    assert "SECRET-BODY" not in all_logs
    assert TEST_KEY not in str(info.value)
    assert "SECRET-BODY" not in str(info.value)
    assert PLANTED_PATH not in str(info.value)


def test_injected_http_client_not_closed_and_conflicting_injection_rejected():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"answers": {}}))
    injected = httpx.Client(transport=transport)
    client = GeminiDecisionClient(TEST_KEY, base_url=BASE_URL, http_client=injected)
    try:
        client.send_request(_body())
        client.close()
        assert not injected.is_closed
    finally:
        injected.close()
    with pytest.raises(ValueError):
        GeminiDecisionClient(
            TEST_KEY,
            transport=transport,
            http_client=httpx.Client(transport=transport),
        )


def test_closed_client_and_invalid_body_refused_before_traffic():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"answers": {}})

    client = make_client(handler)
    client.close()
    with pytest.raises(ProviderError) as info:
        client.send_request(_body())
    assert info.value.code == "client_closed"
    assert calls == []

    client2 = make_client(handler)
    try:
        with pytest.raises(ValueError):
            client2.send_request(["not", "a", "mapping"])  # type: ignore[arg-type]
        assert calls == []
    finally:
        client2.close()
