from __future__ import annotations

import json
import logging
import threading
import time

import httpx
import pytest
from _helpers import (
    BASE_URL,
    PLANTED_PATH,
    TEST_KEY,
    TINY_JPEG,
    SleepRecorder,
    detector_subset,
    frame_provider_bytes,
    make_client,
    make_windows,
    ok_json_response,
)

from takefork.core.models import (
    DetectorDef,
    FrameCandidate,
    Origin,
    PlannedWindow,
)
from takefork.providers.budget import BackoffPolicy, Budget
from takefork.providers.cache import (
    DEFAULT_PREPROCESSING_VERSION,
    MemoryResponseCache,
    make_window_cache_key,
)
from takefork.providers.errors import PromptValidationError
from takefork.providers.pipeline import (
    WindowFrame,
    WindowSpec,
    coerce_windows,
    make_frame_provider,
    run_scoring,
    score_windows,
)

FAST_BACKOFF = BackoffPolicy(max_retries=2, base_delay_s=0.5, max_delay_s=8.0, jitter_fraction=0.0)


class Recorder:
    """MockTransport handler wrapper recording bodies, headers and concurrency."""

    def __init__(self, responder):
        self.responder = responder
        self.lock = threading.Lock()
        self.bodies: list[dict] = []
        self.http_requests: list[httpx.Request] = []
        self.active = 0
        self.max_active = 0
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        with self.lock:
            self.calls += 1
            call_no = self.calls
            self.bodies.append(body)
            self.http_requests.append(request)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            return self.responder(body, call_no, request)
        finally:
            with self.lock:
                self.active -= 1


def respond_ok(body, call_no=1, request=None, *, probability=0.9, tokens=100, confidence=0.85):
    probs = {}
    for key in body["questions"]:
        if "_error" in key:
            probs[key] = probability
        else:
            probs[key] = 0.05
    return ok_json_response(body, probabilities=probs, confidence=confidence, tokens=tokens)


def _run(
    windows,
    responder,
    *,
    detectors=None,
    cache=None,
    frame_provider=None,
    budget=None,
    sleeper=None,
    clock=None,
    max_requests=10,
    reserve_fraction=0.0,
    concurrency=1,
    on_progress=None,
    on_usage=None,
    pause_event=None,
    cancel_event=None,
    frame_max_width=640,
    run_id=None,
    **kwargs,
):
    recorder = Recorder(responder)
    client = make_client(recorder.handler)
    try:
        result = score_windows(
            windows,
            detectors if detectors is not None else detector_subset("error", "success"),
            task=kwargs.pop("task", "Join the waitlist"),
            success_cue=kwargs.pop("success_cue", "Confirmation of joining"),
            frame_provider=frame_provider if frame_provider is not None else frame_provider_bytes(),
            client=client,
            cache=cache,
            budget=budget,
            max_requests=max_requests,
            reserve_fraction=reserve_fraction,
            concurrency=concurrency,
            backoff_policy=kwargs.pop("backoff_policy", FAST_BACKOFF),
            pause_event=pause_event,
            cancel_event=cancel_event,
            on_progress=on_progress,
            on_usage=on_usage,
            sleeper=sleeper if sleeper is not None else SleepRecorder(),
            clock=clock,
            frame_max_width=frame_max_width,
            run_id=run_id,
            poll_interval_s=0.01,
            **kwargs,
        )
    finally:
        client.close()
    return result, recorder


# ---------------------------------------------------------------------------
# Happy path / usage / callbacks
# ---------------------------------------------------------------------------


def test_happy_path_observations_usage_callbacks_and_requests():
    windows = make_windows([[1000, 3000], [5000, 7000]])
    progress = []
    usage_events = []
    tokens_by_call = {1: 100, 2: 50}

    def responder(body, call_no, request):
        return respond_ok(
            body,
            call_no,
            request,
            probability=0.9 if call_no == 1 else 0.1,
            tokens=tokens_by_call[call_no],
            confidence=0.8,
        )

    frame_provider = frame_provider_bytes()
    result, recorder = _run(
        windows,
        responder,
        on_progress=progress.append,
        on_usage=usage_events.append,
        frame_provider=frame_provider,
        frame_max_width=640,
        run_id="run-happy",
    )

    assert result.run_id == "run-happy"
    assert result.status == "complete" and result.complete and not result.partial
    assert result.error is None and result.error_code is None
    assert len(result.windows) == 2
    assert all(w.status == "complete" and w.ok and not w.cache_hit for w in result.windows)
    assert [w.window_id for w in result.windows] == ["w0", "w1"]
    assert [w.attempts for w in result.windows] == [1, 1]
    assert recorder.calls == 2 and len(recorder.bodies) == 2

    # 2 windows * 2 frames * 2 detectors = 8 observations, ordered by window/frame/detector.
    assert len(result.observations) == 8
    assert {o.question_id for o in result.observations} == {"error", "success"}
    assert all(o.origin == Origin.LIVE_GEMINI for o in result.observations)
    assert all(o.run_id == "run-happy" for o in result.observations)
    assert all(o.error is None for o in result.observations)
    assert all(o.confidence == 0.8 for o in result.observations)
    assert result.observations[0].pts_ms == 1000
    assert result.observations[0].question_id == "error"
    assert result.observations[0].probability == 0.9
    assert result.observations[0].frame_label == "F1 at 1000 ms"
    assert result.observations[0].window_id == "w0"
    assert result.observations[0].frame_hash == __import__("hashlib").sha256(TINY_JPEG).hexdigest()
    request_ids = [rid for w in result.windows for rid in w.request_ids]
    assert len(request_ids) == 2 and len(set(request_ids)) == 2
    assert {o.request_id for o in result.observations} == set(
        w.request_ids[0] for w in result.windows
    )

    assert result.usage.requests == 2
    assert result.usage.retries == 0
    assert result.usage.input_tokens == 150
    assert result.usage.usage_available is True
    assert result.usage.usage_unavailable_count == 0
    assert result.usage.complete_windows == 2
    assert result.usage.processed_windows == 2 and result.usage.remaining_windows == 0
    assert len(result.provider_calls) == 2
    assert [c.attempt for c in result.provider_calls] == [1, 1]
    assert all(c.outcome == "success" for c in result.provider_calls)
    assert all(c.status_code == 200 for c in result.provider_calls)
    assert [c.input_tokens for c in result.provider_calls] == [100, 50]

    # Request bodies: model, ordered labels adjacent to images, questions bound to labels.
    body = recorder.bodies[0]
    assert body["model"] == "gemini-decision-2"
    labels = [p["text"] for p in body["input"] if p["type"] == "text"]
    assert labels[1] == "F1 at 1000 ms follows."
    assert labels[2] == "F2 at 3000 ms follows."
    assert body["input"][2]["type"] == "image"
    assert body["input"][4]["type"] == "image"
    assert set(body["questions"]) == {"f1_error", "f1_success", "f2_error", "f2_success"}
    assert "F2 at 3000 ms" in body["questions"]["f2_error"]["instructions"]

    # Frame provider only called for requested PTS with injected max width.
    assert frame_provider.calls == [(1000, 640), (3000, 640), (5000, 640), (7000, 640)]

    # Callbacks: progress ended with done and remaining 0; usage snapshots observed calls.
    assert progress[0].stage == "scoring"
    assert progress[-1].stage == "done"
    assert progress[-1].processed_windows == 2 and progress[-1].remaining_windows == 0
    assert progress[-1].error is None
    assert any(e.window is not None and e.window.window_id == "w1" for e in progress)
    assert usage_events
    assert usage_events[-1].requests == 2 and usage_events[-1].input_tokens == 150

    # Summary serialization is safe and explicit.
    summary = result.to_dict()
    assert summary["status"] == "complete" and summary["complete"] is True
    assert summary["usage"]["requests"] == 2
    assert "observations" not in summary
    with_obs = result.to_dict(include_observations=True)
    assert len(with_obs["observations"]) == 8


def test_missing_usage_is_unavailable_not_zero_and_explicit_zero_is_zero():
    windows = make_windows([[1000]])
    result, _ = _run(
        windows,
        lambda body, call_no, request: httpx.Response(
            200,
            json={
                "answers": {
                    "f1_error": {"noul": 0.4, "confidence": 0.6},
                    "f1_success": {"noul": 0.7},
                }
            },
        ),
        detectors=detector_subset("error", "success"),
    )
    assert result.status == "complete"
    assert result.usage.requests == 1
    assert result.usage.input_tokens is None
    assert result.usage.usage_available is False
    assert result.usage.usage_unavailable_count == 1
    obs = {(o.question_id): o for o in result.observations}
    assert obs["error"].probability == 0.4 and obs["error"].confidence == 0.6
    assert obs["success"].probability == 0.7 and obs["success"].confidence is None

    zero_result, _ = _run(
        windows,
        lambda body, call_no, request: respond_ok(body, tokens=0),
        detectors=detector_subset("error", "success"),
    )
    assert zero_result.usage.input_tokens == 0
    assert zero_result.usage.usage_available is True

    # Mixed usage availability cannot produce an honest sum -> unavailable.
    calls = {"n": 0}

    def mixed(body, call_no, request):
        calls["n"] += 1
        return respond_ok(body, tokens=None if calls["n"] == 1 else 100)

    mixed_result, _ = _run(
        make_windows([[1000], [3000]]),
        mixed,
        detectors=detector_subset("error"),
    )
    assert mixed_result.usage.requests == 2
    assert mixed_result.usage.input_tokens is None
    assert mixed_result.usage.usage_unavailable_count == 1


def test_missing_answers_and_bad_values_become_unknown_observations():
    def responder(body, call_no, request):
        return httpx.Response(
            200,
            json={
                "answers": {
                    "f1_error": {"noul": "0.9", "confidence": True},
                    "f1_success": {"noul": 1.5},
                },
                "usage": {"total_input_tokens": "12"},
            },
        )

    result, _ = _run(make_windows([[1000]]), responder)
    assert result.status == "complete"
    assert result.usage.input_tokens is None and result.usage.usage_unavailable_count == 1
    obs = {o.question_id: o for o in result.observations}
    for question_id in ("error", "success"):
        assert obs[question_id].probability is None
        assert obs[question_id].confidence is None
        assert obs[question_id].error is not None
    assert obs["error"].error == "invalid_probability_type"
    assert obs["success"].error == "out_of_range_probability"


# ---------------------------------------------------------------------------
# Auth failures stop the queue
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_auth_error_stops_queue_immediately_with_key_access_message(status):
    windows = make_windows([[1000], [3000], [5000], [7000]])
    sleeper = SleepRecorder()
    result, recorder = _run(
        windows,
        lambda body, call_no, request: httpx.Response(
            status, json={"error": f"secret body {TEST_KEY} {PLANTED_PATH}"}
        ),
        sleeper=sleeper,
        concurrency=1,
    )
    assert recorder.calls == 1  # no retry, no further queue scheduling
    assert sleeper.delays == []
    assert result.status == "failed"
    assert result.error_code == "auth_error"
    assert result.error is not None
    assert "key" in result.error.lower() or "access" in result.error.lower()
    assert TEST_KEY not in (result.error or "")
    assert PLANTED_PATH not in (result.error or "")
    assert result.windows[0].status == "failed"
    assert result.windows[0].error_code == "auth_error"
    assert result.windows[0].attempts == 1
    assert [w.status for w in result.windows[1:]] == ["unscanned", "unscanned", "unscanned"]
    assert all(w.error_code == "auth_error" for w in result.windows[1:])
    assert result.unscanned_window_indices == [1, 2, 3]
    assert result.failed_window_indices == [0]
    assert result.observations == []
    assert result.provider_calls[0].outcome == "auth_error"
    assert result.provider_calls[0].status_code == status
    assert result.provider_calls[0].retryable is False
    assert result.usage.requests == 1 and result.usage.retries == 0
    assert result.usage.failed_windows == 1 and result.usage.unscanned_windows == 3
    assert result.partial is False
    assert [(s.start_ms, s.end_ms) for s in result.failed_spans] == [(0, 6000)]
    assert [(s.start_ms, s.end_ms) for s in result.unscanned_spans] == [(2000, 12000)]


def test_auth_error_after_success_retains_partial_results_and_fails_run():
    windows = make_windows([[1000], [3000], [5000]])
    result, recorder = _run(
        windows,
        lambda body, call_no, request: (
            respond_ok(body) if call_no == 1 else httpx.Response(401, json={"error": "nope"})
        ),
        concurrency=1,
    )
    assert recorder.calls == 2
    assert result.status == "failed"
    assert result.error_code == "auth_error"
    assert result.partial is True
    assert result.windows[0].status == "complete"
    assert result.windows[1].status == "failed" and result.windows[1].error_code == "auth_error"
    assert result.windows[2].status == "unscanned"
    assert len(result.observations) == 2  # first window's 2 questions retained
    assert result.failed_window_indices == [1]
    assert result.unscanned_window_indices == [2]


# ---------------------------------------------------------------------------
# Retries, backoff, Retry-After, timeouts
# ---------------------------------------------------------------------------


def test_429_retry_after_then_success_and_budget_counts():
    sleeper = SleepRecorder()
    budget = Budget(4, reserve_fraction=0.0)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "2.5"}, json={"error": "slow down"}),
            None,
        ]
    )

    def responder(body, call_no, request):
        item = next(responses)
        return item if item is not None else respond_ok(body, tokens=11)

    result, recorder = _run(
        make_windows([[1000]]),
        responder,
        sleeper=sleeper,
        budget=budget,
    )
    assert recorder.calls == 2
    assert sleeper.delays == [2.5]  # Retry-After honoured; jitter 0
    assert result.status == "complete"
    window = result.windows[0]
    assert window.status == "complete" and window.attempts == 2
    assert len(window.request_ids) == 2
    assert [c.attempt for c in result.provider_calls] == [1, 2]
    assert [c.outcome for c in result.provider_calls] == ["retryable_error", "success"]
    assert result.provider_calls[0].retry_after_s == 2.5
    assert result.provider_calls[0].status_code == 429
    assert result.provider_calls[0].error_code == "rate_limited"
    assert result.provider_calls[0].retryable is True
    assert result.usage.requests == 2
    assert result.usage.retries == 1
    assert result.usage.input_tokens == 11
    assert budget.requests == 2 and budget.retries == 1


def test_5xx_retries_capped_at_two_with_backoff_delays():
    sleeper = SleepRecorder()
    budget = Budget(10, reserve_fraction=0.0)
    result, recorder = _run(
        make_windows([[1000]]),
        lambda body, call_no, request: httpx.Response(503, json={"error": "down"}),
        sleeper=sleeper,
        budget=budget,
        backoff_policy=BackoffPolicy(
            max_retries=2, base_delay_s=0.5, max_delay_s=8.0, jitter_fraction=0.0
        ),
    )
    assert recorder.calls == 3  # initial + 2 retries, never a fourth
    assert sleeper.delays == [0.5, 1.0]
    assert result.status == "failed"
    assert result.windows[0].status == "failed"
    assert result.windows[0].error_code == "server_error"
    assert result.windows[0].attempts == 3
    assert result.provider_calls[0].status_code == 503
    assert result.usage.requests == 3 and result.usage.retries == 2
    assert budget.requests == 3 and budget.retries == 2
    assert result.partial is False


def test_jitter_is_applied_and_bounded_in_pipeline():
    sleeper = SleepRecorder()
    policy = BackoffPolicy(
        max_retries=2,
        base_delay_s=1.0,
        max_delay_s=1.5,
        jitter_fraction=0.5,
        jitter_source=lambda: 1.0,
    )
    _run(
        make_windows([[1000]]),
        lambda body, call_no, request: httpx.Response(500, json={}),
        sleeper=sleeper,
        backoff_policy=policy,
    )
    assert len(sleeper.delays) == 2
    assert sleeper.delays[0] == pytest.approx(1.5)  # 1.0 + 0.5 jitter, capped at 1.5
    assert sleeper.delays[1] == pytest.approx(1.5)  # exp 2.0 > max_delay cap
    assert all(0 <= d <= 1.5 for d in sleeper.delays)


def test_timeout_is_retryable_with_bounded_retries():
    sleeper = SleepRecorder()
    responses = iter([httpx.ReadTimeout("secret timeout"), None])

    def responder(body, call_no, request):
        item = next(responses, _SENTINEL)
        if isinstance(item, httpx.Response):
            return item
        if item is None:
            return respond_ok(body)
        raise item

    result, recorder = _run(
        make_windows([[1000]]),
        responder,
        sleeper=sleeper,
    )
    assert recorder.calls == 2
    assert sleeper.delays == [0.5]
    assert result.status == "complete"
    assert result.windows[0].attempts == 2
    assert result.provider_calls[0].outcome == "timeout"
    assert result.provider_calls[0].retryable is True
    assert result.provider_calls[0].status_code is None

    sleeper2 = SleepRecorder()

    def always_timeout(body, call_no, request):
        raise httpx.ReadTimeout(f"secret {TEST_KEY} {PLANTED_PATH}")

    failed, recorder2 = _run(
        make_windows([[1000], [3000]]),
        always_timeout,
        sleeper=sleeper2,
        concurrency=1,
    )
    # First window uses 1 + 2 retries then fails; second window still gets scored
    # and also fails (each bounded to 3 attempts).
    assert recorder2.calls == 6
    assert sleeper2.delays == [0.5, 1.0, 0.5, 1.0]
    assert failed.status == "failed"
    assert [w.status for w in failed.windows] == ["failed", "failed"]
    assert all(w.error_code == "timeout" for w in failed.windows)
    assert all(w.attempts == 3 for w in failed.windows)
    assert TEST_KEY not in (failed.error or "") and PLANTED_PATH not in (failed.error or "")


_SENTINEL = object()


@pytest.mark.parametrize(
    "response, expected_code",
    [
        (httpx.Response(400, json={"error": "malformed"}), "invalid_request"),
        (httpx.Response(413, json={}), "payload_too_large"),
        (httpx.Response(415, json={}), "unsupported_media"),
        (httpx.Response(422, json={"error": "safety refusal"}), "safety_refusal"),
        (httpx.Response(200, content=b"not json at all"), "malformed_response"),
        (httpx.Response(200, json=[1, 2, 3]), "malformed_response"),
    ],
)
def test_non_retryable_4xx_and_malformed_200_never_blind_retry(response, expected_code):
    sleeper = SleepRecorder()
    sent = {"first": False}

    def responder(body, call_no, request):
        if not sent["first"]:
            sent["first"] = True
            return response
        return respond_ok(body)

    result, recorder = _run(
        make_windows([[1000], [3000]]),
        responder,
        sleeper=sleeper,
        concurrency=1,
    )
    assert recorder.calls == 2  # one for failed window (no retry) + one for next window
    assert sleeper.delays == []
    assert result.windows[0].status == "failed"
    assert result.windows[0].attempts == 1
    assert result.windows[0].error_code == expected_code
    assert result.windows[1].status == "complete"
    assert result.status == "partial"
    assert result.partial is True and result.complete is False
    assert result.failed_window_indices == [0]
    assert result.error_code == expected_code
    assert "Partial" in (result.error or "")
    assert len(result.observations) == 2  # only second window's observations
    assert [(s.start_ms, s.end_ms) for s in result.failed_spans] == [(0, 6000)]
    assert result.usage.failed_windows == 1 and result.usage.complete_windows == 1


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


def test_budget_counts_retries_never_exceeded_and_marks_unscanned():
    sleeper = SleepRecorder()
    budget = Budget(2, reserve_fraction=0.0)
    result, recorder = _run(
        make_windows([[1000], [3000], [5000]]),
        lambda body, call_no, request: httpx.Response(503, json={}),
        sleeper=sleeper,
        budget=budget,
        concurrency=1,
    )
    assert recorder.calls == 2
    assert budget.requests == 2 and budget.retries == 1
    assert result.usage.requests == 2 and result.usage.retries == 1
    assert result.status == "failed"
    assert result.error_code == "budget_exhausted"
    assert result.windows[0].status == "failed"
    assert result.windows[0].error_code == "budget_exhausted"
    assert result.windows[0].attempts == 2
    assert "budget" in (result.windows[0].error or "").lower()
    assert [w.status for w in result.windows[1:]] == ["unscanned", "unscanned"]
    assert all(w.error_code == "budget_exhausted" for w in result.windows[1:])
    assert all(w.attempts == 0 for w in result.windows[1:])
    assert result.failed_window_indices == [0]
    assert result.unscanned_window_indices == [1, 2]
    assert result.observations == []


def test_budget_partial_result_never_claims_completion():
    # 3 requests, no reserve: window0 success (1), window1 needs retry (2,3),
    # window2 can never be sent -> unscanned, run is partial.
    budget = Budget(3, reserve_fraction=0.0)
    count = {"n": 0}

    def responder(body, call_no, request):
        count["n"] += 1
        if call_no == 2:
            return httpx.Response(503, json={})
        return respond_ok(body)

    result, recorder = _run(
        make_windows([[1000], [3000], [5000]]),
        responder,
        budget=budget,
        concurrency=1,
    )
    assert recorder.calls == 3
    assert budget.requests == 3
    assert [w.status for w in result.windows] == ["complete", "complete", "unscanned"]
    assert result.windows[1].attempts == 2
    assert result.windows[2].error_code == "budget_exhausted"
    assert result.status == "partial" and result.partial is True and result.complete is False
    assert result.error_code == "budget_exhausted"
    assert "Partial" in (result.error or "")
    assert result.unscanned_window_indices == [2]
    assert [(s.start_ms, s.end_ms) for s in result.unscanned_spans] == [(4000, 10000)]
    assert len(result.observations) == 4


def test_refinement_reserve_uses_scoring_limit_then_refinement_phase():
    # Budget 5 reserves 1 request for refinement; base scoring gets 4.
    budget = Budget(5, reserve_fraction=0.2)
    windows = make_windows([[1000], [3000], [5000], [7000], [9000], [11000]])
    base, recorder = _run(
        windows,
        lambda body, call_no, request: respond_ok(body),
        budget=budget,
        concurrency=1,
    )
    assert recorder.calls == 4
    assert budget.requests == 4 and budget.remaining == 1
    assert [w.status for w in base.windows] == ["complete"] * 4 + ["unscanned"] * 2
    assert base.status == "partial" and base.partial is True
    assert base.unscanned_window_indices == [4, 5]

    # Same Budget instance in refinement phase may use the reserved request.
    refinement_windows = [
        WindowSpec(index=10, start_ms=2000, end_ms=2250, frames=(WindowFrame(2200),))
    ]
    refined, recorder2 = _run(
        refinement_windows,
        lambda body, call_no, request: respond_ok(body),
        budget=budget,
        concurrency=1,
        phase="refinement",
    )
    assert recorder2.calls == 1
    assert budget.requests == 5 and budget.remaining == 0
    assert refined.status == "complete"

    extra, recorder3 = _run(
        refinement_windows,
        lambda body, call_no, request: respond_ok(body),
        budget=budget,
        concurrency=1,
        phase="refinement",
    )
    assert recorder3.calls == 0
    assert extra.status == "failed"
    assert (
        extra.windows[0].status == "unscanned" and extra.windows[0].error_code == "budget_exhausted"
    )


def test_default_reserve_fraction_applied_when_budget_created_from_max_requests():
    # max_requests=5 with default reserve_fraction=0.2 -> 4 scoring requests.

    result, recorder = _run(
        make_windows([[1000], [3000], [5000], [7000], [9000]]),
        lambda body, call_no, request: respond_ok(body),
        max_requests=5,
        reserve_fraction=0.2,
        concurrency=1,
    )
    assert recorder.calls == 4
    assert result.status == "partial"
    assert [w.status for w in result.windows] == ["complete"] * 4 + ["unscanned"]
    assert record_budget_ok(result)


def record_budget_ok(result) -> bool:
    return result.usage.requests == 4 and result.windows[-1].error_code == "budget_exhausted"


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_concurrency_capped_at_two_even_when_larger_requested():
    windows = make_windows([[1000 + i] for i in range(6)])

    def responder(body, call_no, request):
        time.sleep(0.03)
        return respond_ok(body)

    result, recorder = _run(
        windows,
        responder,
        concurrency=10,  # clamped to CONCURRENCY_LIMIT (2)
        max_requests=10,
    )
    assert result.status == "complete"
    assert recorder.calls == 6
    assert recorder.max_active <= 2
    assert recorder.max_active == 2  # six 30ms requests overlap with two workers
    assert len(result.observations) == 12


def test_concurrency_one_processes_serially():
    windows = make_windows([[1000 + i] for i in range(3)])

    def responder(body, call_no, request):
        time.sleep(0.02)
        return respond_ok(body)

    result, recorder = _run(windows, responder, concurrency=1)
    assert result.status == "complete"
    assert recorder.max_active == 1


# ---------------------------------------------------------------------------
# Pause / resume / cancel
# ---------------------------------------------------------------------------


def test_pause_stops_scheduling_after_active_work_and_resume_continues():
    windows = make_windows([[1000], [3000], [5000], [7000]])
    pause_event = threading.Event()
    cancel_event = threading.Event()
    started = threading.Event()
    release = threading.Event()
    paused_progress = threading.Event()
    calls = {"n": 0}

    def responder(body, call_no, request):
        calls["n"] += 1
        if call_no == 1:
            started.set()
            assert release.wait(timeout=5)
        return respond_ok(body)

    def on_progress(event):
        if event.stage == "paused":
            paused_progress.set()

    holder = {}

    def run():
        holder["result"], holder["recorder"] = _run(
            windows,
            responder,
            concurrency=1,
            pause_event=pause_event,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(timeout=5)
    pause_event.set()  # pause while first request is active
    release.set()
    assert paused_progress.wait(timeout=5)
    time.sleep(0.08)
    assert calls["n"] == 1  # active finished, pending scheduling stopped
    assert thread.is_alive()
    pause_event.clear()
    thread.join(timeout=5)
    assert not thread.is_alive()
    result = holder["result"]
    assert result.status == "complete"
    assert [w.status for w in result.windows] == ["complete"] * 4
    assert calls["n"] == 4
    assert holder["recorder"].calls == 4


def test_pause_before_start_sends_nothing_until_resumed():
    windows = make_windows([[1000], [3000]])
    pause_event = threading.Event()
    pause_event.set()
    paused_seen = threading.Event()
    calls = {"n": 0}
    holder = {}

    def responder(body, call_no, request):
        calls["n"] += 1
        return respond_ok(body)

    def run():
        holder["result"], _ = _run(
            windows,
            responder,
            concurrency=1,
            pause_event=pause_event,
            on_progress=lambda e: paused_seen.set() if e.stage == "paused" else None,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert paused_seen.wait(timeout=5)
    time.sleep(0.05)
    assert calls["n"] == 0
    pause_event.clear()
    thread.join(timeout=5)
    assert holder["result"].status == "complete"
    assert calls["n"] == 2


def test_cancel_stops_scheduling_and_discards_late_answer_and_cache():
    windows = make_windows([[1000], [3000], [5000]])
    cancel_event = threading.Event()
    started = threading.Event()
    release = threading.Event()
    cache = MemoryResponseCache()
    holder = {}

    def responder(body, call_no, request):
        started.set()
        assert release.wait(timeout=5)
        return respond_ok(body, probability=0.99)

    def run():
        holder["result"], holder["recorder"] = _run(
            windows,
            responder,
            concurrency=1,
            cancel_event=cancel_event,
            cache=cache,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(timeout=5)
    cancel_event.set()
    release.set()  # late provider response arrives after cancellation
    thread.join(timeout=5)
    assert not thread.is_alive()
    result = holder["result"]
    recorder = holder["recorder"]
    assert recorder.calls == 1
    assert result.status == "cancelled"
    assert result.complete is False
    assert result.error_code == "cancelled"
    assert "cancel" in (result.error or "").lower()
    assert [w.status for w in result.windows] == ["cancelled", "cancelled", "cancelled"]
    assert result.windows[0].attempts == 1
    assert result.observations == []  # late answer discarded
    assert len(cache) == 0  # late answer not cached
    assert result.cancelled_window_indices == [0, 1, 2]
    assert result.partial is True
    assert result.usage.cancelled_windows == 3


def test_cancel_after_partial_success_keeps_completed_discards_late():
    windows = make_windows([[1000], [3000], [5000]])
    cancel_event = threading.Event()
    second_started = threading.Event()
    release_second = threading.Event()
    cache = MemoryResponseCache()
    holder = {}

    def responder(body, call_no, request):
        probs = {key: (0.91 if call_no == 1 else 0.77) for key in body["questions"]}
        response = ok_json_response(body, probabilities=probs, tokens=10)
        if call_no == 1:
            return response
        second_started.set()
        assert release_second.wait(timeout=5)
        return response

    def run():
        holder["result"], holder["recorder"] = _run(
            windows,
            responder,
            concurrency=1,
            cancel_event=cancel_event,
            cache=cache,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert second_started.wait(timeout=5)
    cancel_event.set()
    release_second.set()
    thread.join(timeout=5)
    result = holder["result"]
    assert holder["recorder"].calls == 2
    assert result.status == "cancelled"
    assert result.partial is True
    assert result.complete is False
    assert result.windows[0].status == "complete"
    assert result.windows[1].status == "cancelled"
    assert result.windows[2].status == "cancelled"
    # Only the first window's answer is present/cached; the late second is discarded.
    assert len(result.observations) == 2
    assert all(o.probability == 0.91 for o in result.observations)
    assert len(cache) == 1
    assert result.usage.cache_hits == 0


def test_cancel_during_retry_backoff_stops_without_next_request():
    cancel_event = threading.Event()
    sleeper = SleepRecorder()

    def fake_sleep(delay):
        sleeper.delays.append(delay)
        cancel_event.set()

    result, recorder = _run(
        make_windows([[1000]]),
        lambda body, call_no, request: httpx.Response(503, json={}),
        sleeper=fake_sleep,
        cancel_event=cancel_event,
        concurrency=1,
    )
    assert recorder.calls == 1  # no retry request after cancel
    assert sleeper.delays == [0.5]
    assert result.status == "cancelled"
    assert result.windows[0].status == "cancelled"
    assert result.observations == []


# ---------------------------------------------------------------------------
# Cache at pipeline level (T07)
# ---------------------------------------------------------------------------


def test_cache_hit_makes_zero_provider_requests_and_preserves_observations():
    windows = make_windows([[1000], [3000]])
    cache = MemoryResponseCache()
    first, recorder1 = _run(
        windows,
        lambda body, call_no, request: respond_ok(body, probability=0.88, tokens=40),
        cache=cache,
        concurrency=1,
    )
    assert first.status == "complete"
    assert recorder1.calls == 2 and len(cache) == 2
    assert all(not w.cache_hit for w in first.windows)

    def forbidden(body, call_no, request):
        raise AssertionError("provider must not be called on a cache hit")

    second, recorder2 = _run(windows, forbidden, cache=cache, concurrency=1)
    assert recorder2.calls == 0
    assert second.status == "complete" and second.complete
    assert [w.status for w in second.windows] == ["cached", "cached"]
    assert all(w.cache_hit and w.attempts == 0 and w.request_ids == [] for w in second.windows)
    assert second.provider_calls == []
    assert second.usage.requests == 0
    assert second.usage.cache_hits == 2
    assert second.usage.input_tokens is None  # no provider call -> unavailable, not zero
    assert second.usage.usage_available is False
    assert len(second.observations) == len(first.observations) == 4
    assert [o.probability for o in second.observations] == [
        o.probability for o in first.observations
    ]
    assert all(o.origin == Origin.LIVE_GEMINI for o in second.observations)
    assert all(o.request_id is None for o in second.observations)
    assert all(
        o.probability == 0.88 for o in second.windows[0].observations if o.question_id == "error"
    )


def test_cache_invalidation_on_task_cue_question_frame_resolution_and_version():
    windows = make_windows([[1000], [3000]])
    cache = MemoryResponseCache()
    detectors = detector_subset("error", "success")
    base_calls = {"n": 0}

    def make_responder(label):
        def responder(body, call_no, request):
            base_calls["n"] += 1
            return respond_ok(body, probability=0.8, tokens=10)

        return responder

    first, rec0 = _run(windows, make_responder("base"), cache=cache, detectors=detectors)
    assert rec0.calls == 2
    assert base_calls["n"] == 2

    # Identical replay: zero calls.
    same, rec_same = _run(windows, make_responder("same"), cache=cache, detectors=detectors)
    assert rec_same.calls == 0 and same.status == "complete"

    variants = [
        ("task", dict(detectors=detectors), {"task": "Join the newsletter"}),
        ("cue", dict(detectors=detectors), {"success_cue": "A different confirmation"}),
        (
            "question",
            dict(
                detectors=[
                    DetectorDef(
                        id=detectors[0].id,
                        question=detectors[0].question + " Be strict.",
                        builtin=True,
                        yes_means=detectors[0].yes_means,
                        hard_negative=detectors[0].hard_negative,
                    ),
                    detectors[1],
                ]
            ),
            {},
        ),
        ("preprocessing", dict(detectors=detectors), {"preprocessing_version": "jpeg-high-v2"}),
        ("resolution", dict(detectors=detectors), {"resolution": "low"}),
    ]
    for name, run_kwargs, extra_kwargs in variants:
        kwargs = dict(run_kwargs)
        kwargs.update(extra_kwargs)
        result, recorder = _run(
            windows,
            make_responder(name),
            cache=cache,
            **kwargs,
        )
        assert recorder.calls == 2, f"{name} change should invalidate all windows"

    # Frame bytes change -> frame hash + label/hash key changes.
    changed_frames = frame_provider_bytes(default=TINY_JPEG + b"\x00")
    result, recorder = _run(
        windows,
        make_responder("frame"),
        cache=cache,
        detectors=detectors,
        frame_provider=changed_frames,
    )
    assert recorder.calls == 2
    # Restoring original inputs hits the original cache entries again.
    restored, recorder_restored = _run(
        windows,
        lambda body, call_no, request: (_ for _ in ()).throw(AssertionError("unexpected call")),
        cache=cache,
        detectors=detectors,
    )
    assert recorder_restored.calls == 0 and restored.status == "complete"

    # Threshold changes recompute locally without provider calls.
    thresholded = [
        DetectorDef(
            id=d.id,
            question=d.question,
            threshold=0.5,
            builtin=d.builtin,
            yes_means=d.yes_means,
            hard_negative=d.hard_negative,
        )
        for d in detectors
    ]
    recomputed, recorder_recomputed = _run(
        windows, make_responder("threshold"), cache=cache, detectors=thresholded
    )
    assert recorder_recomputed.calls == 0
    assert recomputed.status == "complete"


def test_cache_successes_written_immediately_and_mixed_hit_miss():
    windows = make_windows([[1000], [3000]])
    cache = MemoryResponseCache()
    seen_cache_sizes = []

    def responder(body, call_no, request):
        seen_cache_sizes.append(len(cache))
        return respond_ok(body, tokens=10)

    result, recorder = _run(windows, responder, cache=cache, concurrency=1)
    assert result.status == "complete"
    # By the time the second window's request is sent, the first success is cached.
    assert seen_cache_sizes == [0, 1]
    assert len(cache) == 2

    # One window cached, one new (different frame bytes).
    mixed_windows = make_windows([[1000], [9000]])
    mixed, mixed_recorder = _run(mixed_windows, responder, cache=cache, concurrency=1)
    assert mixed_recorder.calls == 1
    assert [w.status for w in mixed.windows] == ["cached", "complete"]
    assert mixed.usage.cache_hits == 1 and mixed.usage.requests == 1
    assert mixed.status == "complete"


# ---------------------------------------------------------------------------
# Partial results, frame errors, validation, coercion
# ---------------------------------------------------------------------------


def test_partial_results_mark_failed_windows_and_spans():
    windows = make_windows([[1000], [3000], [5000]], window_ms=1500)
    calls = {"n": 0}

    def responder(body, call_no, request):
        calls["n"] += 1
        if call_no == 2:
            return httpx.Response(400, json={"error": "bad request"})
        return respond_ok(body)

    result, recorder = _run(windows, responder, concurrency=1)
    assert recorder.calls == 3
    assert result.status == "partial" and result.partial is True and result.complete is False
    assert [w.status for w in result.windows] == ["complete", "failed", "complete"]
    assert result.failed_window_indices == [1]
    assert result.unscanned_window_indices == []
    assert [(s.start_ms, s.end_ms) for s in result.failed_spans] == [(2000, 3500)]
    assert [(s.start_ms, s.end_ms) for s in result.incomplete_spans] == [(2000, 3500)]
    assert result.error_code == "invalid_request"
    assert "Partial results" in (result.error or "")
    assert len(result.observations) == 4
    assert result.usage.complete_windows == 2 and result.usage.failed_windows == 1
    assert result.usage.processed_windows == 3 and result.usage.remaining_windows == 0
    summary = result.to_dict()
    assert summary["status"] == "partial" and summary["partial"] is True
    assert summary["failed_window_indices"] == [1]


def test_all_windows_failed_is_failed_not_partial():
    result, _ = _run(
        make_windows([[1000], [3000]]),
        lambda body, call_no, request: httpx.Response(415, json={}),
        concurrency=1,
    )
    assert result.status == "failed"
    assert result.partial is False
    assert result.error_code == "unsupported_media"
    assert [w.status for w in result.windows] == ["failed", "failed"]
    assert result.observations == []


def test_frame_extraction_failures_are_sanitized_and_never_include_paths(caplog):
    seen_calls = []

    def responder(body, call_no, request):
        seen_calls.append(body)
        return respond_ok(body)

    def broken_provider(pts_ms, max_width):
        if pts_ms == 3000:
            raise RuntimeError(f"ffmpeg failed reading {PLANTED_PATH} key={TEST_KEY}")
        return TINY_JPEG

    with caplog.at_level(logging.DEBUG):
        result, recorder = _run(
            make_windows([[1000, 3000], [5000]]),
            responder,
            frame_provider=broken_provider,
            concurrency=1,
        )
    assert recorder.calls == 1  # only the healthy window sent
    assert result.status == "partial"
    assert [w.status for w in result.windows] == ["failed", "complete"]
    failed = result.windows[0]
    assert failed.error_code == "frame_extraction_failed"
    assert "3000 ms" in (failed.error or "")
    assert "RuntimeError" in (failed.error or "")
    assert PLANTED_PATH not in (failed.error or "")
    assert TEST_KEY not in (failed.error or "")
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert TEST_KEY not in logs and PLANTED_PATH not in logs
    dumped = json.dumps(result.to_dict(include_observations=True))
    assert TEST_KEY not in dumped and PLANTED_PATH not in dumped

    empty_result, empty_rec = _run(
        make_windows([[1000]]),
        responder,
        frame_provider=lambda pts, w: b"",
    )
    assert empty_rec.calls == 0
    assert empty_result.status == "failed"
    assert empty_result.windows[0].error_code == "frame_extraction_failed"


def test_prompt_validation_happens_before_frame_or_provider_traffic():
    frame_calls = []

    def provider(pts, width):
        frame_calls.append(pts)
        return TINY_JPEG

    many = [DetectorDef(id=f"det_{i:03d}", question=f"Q{i}?") for i in range(167)]
    windows = make_windows([[100, 200, 300, 400, 500, 600]])
    with pytest.raises(PromptValidationError, match="1000"):
        _run(windows, lambda b, c, r: respond_ok(b), detectors=many, frame_provider=provider)
    assert frame_calls == []

    with pytest.raises(PromptValidationError):
        _run(windows, lambda b, c, r: respond_ok(b), detectors=[])
    dup = detector_subset("error")
    with pytest.raises(PromptValidationError):
        _run(windows, lambda b, c, r: respond_ok(b), detectors=dup + dup)
    with pytest.raises(PromptValidationError):
        _run(
            windows,
            lambda b, c, r: respond_ok(b),
            detectors=detector_subset("error"),
            task="   ",
        )

    class ClientLike:
        pass

    with pytest.raises(TypeError):
        score_windows(
            windows,
            detector_subset("error"),
            task="t",
            success_cue="c",
            frame_provider=provider,
            client=ClientLike(),  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        score_windows(
            windows,
            detector_subset("error"),
            task="t",
            success_cue="c",
            client=make_client(lambda r: httpx.Response(200, json={})),
        )


def test_empty_windows_complete_without_requests():
    progress = []
    result, recorder = _run([], lambda b, c, r: respond_ok(b), on_progress=progress.append)
    assert recorder.calls == 0
    assert result.status == "complete"
    assert result.windows == [] and result.observations == []
    assert result.usage.requests == 0 and result.usage.input_tokens is None
    assert progress[-1].stage == "done" and progress[-1].total_windows == 0


def test_coerce_windows_accepts_planned_window_and_mappings_and_validates():
    planned = PlannedWindow(
        index=2,
        start_ms=1000,
        end_ms=4000,
        frames=[FrameCandidate(pts_ms=1000, frame_hash="hash1"), FrameCandidate(pts_ms=3000)],
    )
    specs = coerce_windows(
        [planned, {"index": 3, "start_ms": 5000, "end_ms": 6000, "frames": [5000]}]
    )
    assert specs[0].window_id == "w2"
    assert specs[0].frames[0] == WindowFrame(1000, "hash1")
    assert specs[0].frames[1] == WindowFrame(3000, None)
    assert specs[1].frames == (WindowFrame(5000, None),)

    with pytest.raises(PromptValidationError):
        coerce_windows([{"index": 0, "start_ms": 0, "end_ms": 100, "frames": []}])
    with pytest.raises(PromptValidationError):
        coerce_windows([{"index": 0, "start_ms": 100, "end_ms": 100, "frames": [100]}])
    with pytest.raises(PromptValidationError):
        coerce_windows(
            [
                {"index": 0, "start_ms": 0, "end_ms": 100, "frames": [1]},
                {"index": 0, "start_ms": 200, "end_ms": 300, "frames": [200]},
            ]
        )
    with pytest.raises(PromptValidationError):
        coerce_windows(
            [{"index": 0, "start_ms": 0, "end_ms": 100, "frames": [1, 2, 3, 4, 5, 6, 7]}]
        )


def test_precomputed_frame_hash_is_used_for_cache_key_and_observations():
    windows = [
        WindowSpec(
            index=0, start_ms=0, end_ms=6000, frames=(WindowFrame(1000, "precomputed-hash"),)
        )
    ]
    cache = MemoryResponseCache()
    result, recorder = _run(
        windows,
        lambda body, call_no, request: respond_ok(body, tokens=5),
        cache=cache,
        detectors=detector_subset("error"),
    )
    assert recorder.calls == 1
    obs = result.observations[0]
    assert obs.frame_hash == "precomputed-hash"
    expected_key = make_window_cache_key(
        [("F1 at 1000 ms", "precomputed-hash")],
        model="gemini-decision-2",
        resolution="high",
        task="Join the waitlist",
        success_cue="Confirmation of joining",
        detectors=detector_subset("error"),
        preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
    )
    assert result.windows[0].cache_key == expected_key
    assert cache.get(expected_key) is not None
    # Same bytes but different declared frame_hash invalidates.
    changed, recorder2 = _run(
        [WindowSpec(index=0, start_ms=0, end_ms=6000, frames=(WindowFrame(1000, "other-hash"),))],
        lambda body, call_no, request: respond_ok(body, tokens=5),
        cache=cache,
        detectors=detector_subset("error"),
    )
    assert recorder2.calls == 1 and changed.status == "complete"


# ---------------------------------------------------------------------------
# T08: key/path/image isolation, logs, request inspection
# ---------------------------------------------------------------------------


def test_no_key_path_or_unselected_frames_leak_into_requests_logs_or_results(caplog):
    windows = make_windows([[1000, 2500]])
    excluded_frame_bytes = b"EXCLUDED-FRAME-BYTES-SHOULD-NOT-APPEAR"
    frame_provider = frame_provider_bytes({1000: TINY_JPEG, 2500: TINY_JPEG})

    with caplog.at_level(logging.DEBUG):
        result, recorder = _run(
            windows,
            lambda body, call_no, request: respond_ok(body, tokens=9),
            frame_provider=frame_provider,
            detectors=detector_subset("error"),
            run_id="run-t08",
        )
    assert result.status == "complete"
    assert frame_provider.calls == [(1000, 640), (2500, 640)]
    assert recorder.calls == 1
    request = recorder.http_requests[0]
    assert str(request.url) == BASE_URL
    assert "key=" not in str(request.url)
    assert TEST_KEY not in str(request.url)
    # Key appears only in the dedicated header.
    for name, value in request.headers.items():
        if name.lower() == "x-goog-api-key":
            assert value == TEST_KEY
        else:
            assert TEST_KEY not in value
    raw_body = request.content
    assert TEST_KEY.encode() not in raw_body
    assert PLANTED_PATH.encode() not in raw_body
    assert excluded_frame_bytes not in raw_body
    body = recorder.bodies[0]
    assert len([p for p in body["input"] if p["type"] == "image"]) == 2

    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert TEST_KEY not in logs
    assert PLANTED_PATH not in logs
    dumped = json.dumps(result.to_dict(include_observations=True))
    assert TEST_KEY not in dumped
    assert PLANTED_PATH not in dumped
    # Observations contain only sanitized fields, no image data.
    assert "image" not in dumped.lower() or "image/jpeg" not in dumped


def test_injected_frame_provider_avoids_media_import_and_default_is_lazy(monkeypatch):
    import sys
    import types

    calls = []

    def fake_extract(video_path, pts_ms, max_width=None):
        calls.append((video_path, pts_ms, max_width))
        return TINY_JPEG

    module = types.ModuleType("takefork.media.sampling")
    module.extract_frame_jpeg = fake_extract  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "takefork.media.sampling", module)

    provider = make_frame_provider("/tmp/example.mp4")
    assert calls == []  # lazy: nothing imported/called until requested
    assert provider(1234, 640) == TINY_JPEG
    assert calls == [("/tmp/example.mp4", 1234, 640)]

    # score_windows can use video_path + default frame provider.
    recorder = Recorder(lambda body, call_no, request: respond_ok(body))
    client = make_client(recorder.handler)
    try:
        result = score_windows(
            make_windows([[500]]),
            detector_subset("error"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
            video_path="/tmp/example.mp4",
            client=client,
            max_requests=2,
            reserve_fraction=0.0,
            backoff_policy=FAST_BACKOFF,
            sleeper=SleepRecorder(),
        )
    finally:
        client.close()
    assert result.status == "complete"
    assert calls == [("/tmp/example.mp4", 1234, 640), ("/tmp/example.mp4", 500, 1280)]
    assert recorder.calls == 1


def test_run_scoring_alias_and_injected_clock_duration():
    times = iter([10.0, 10.5])
    recorder = Recorder(lambda body, call_no, request: respond_ok(body))
    client = make_client(recorder.handler)
    try:
        result = run_scoring(
            make_windows([[1000]]),
            detector_subset("error"),
            task="Join the waitlist",
            success_cue="Confirmation of joining",
            frame_provider=frame_provider_bytes(),
            client=client,
            max_requests=2,
            reserve_fraction=0.0,
            backoff_policy=FAST_BACKOFF,
            sleeper=SleepRecorder(),
            clock=lambda: next(times),
        )
    finally:
        client.close()
    assert result.status == "complete"
    assert result.provider_calls[0].duration_ms == pytest.approx(500.0)


def test_progress_and_usage_callback_errors_do_not_break_scoring():
    def bad_progress(event):
        raise RuntimeError("callback boom")

    def bad_usage(snapshot):
        raise RuntimeError("usage boom")

    result, _ = _run(
        make_windows([[1000]]),
        lambda body, call_no, request: respond_ok(body),
        on_progress=bad_progress,
        on_usage=bad_usage,
        detectors=detector_subset("error"),
    )
    assert result.status == "complete"
    assert len(result.observations) == 1
