from __future__ import annotations

import threading
from datetime import UTC, datetime

import pytest
from _helpers import default_detectors

from takefork.core.models import DetectorDef
from takefork.providers.budget import (
    BackoffPolicy,
    Budget,
    parse_retry_after_header,
    reserve_for_budget,
)
from takefork.providers.cache import (
    DEFAULT_PREPROCESSING_VERSION,
    CachedAnswer,
    CachedWindowResponse,
    FrameKey,
    MemoryResponseCache,
    ResponseCache,
    coerce_cached_response,
    make_window_cache_key,
)
from takefork.providers.prompt import PROMPT_VERSION

FRAMES = [
    FrameKey(pts_ms=1000, label="F1 at 1000 ms", frame_hash="hash-a"),
    FrameKey(pts_ms=3000, label="F2 at 3000 ms", frame_hash="hash-b"),
]


def _key(**overrides):
    params = dict(
        frames=FRAMES,
        model="gemini-decision-2",
        resolution="high",
        task="Join the waitlist",
        success_cue="Confirmation of joining",
        detectors=default_detectors(),
        preprocessing_version=DEFAULT_PREPROCESSING_VERSION,
    )
    params.update(overrides)
    return make_window_cache_key(**params)


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


def test_budget_reserve_default_60_is_12_scoring_limit_48():
    budget = Budget()
    assert budget.max_requests == 60
    assert budget.reserve_requests == 12
    assert budget.scoring_limit == 48
    assert budget.requests == 0 and budget.retries == 0
    assert budget.remaining == 60 and budget.scoring_remaining == 48
    assert reserve_for_budget(60) == 12
    assert reserve_for_budget(10) == 2
    assert reserve_for_budget(1) == 0


def test_budget_scoring_and_refinement_never_exceed_cap():
    budget = Budget(5, reserve_fraction=0.2)
    assert budget.reserve_requests == 1
    assert budget.scoring_limit == 4
    acquired = [budget.try_acquire() for _ in range(6)]
    assert acquired == [True, True, True, True, False, False]
    assert budget.requests == 4
    assert budget.remaining == 1
    assert budget.reserve_remaining == 1
    # Refinement may use the stored reserve plus any unused cap, never above max.
    assert budget.try_acquire(phase="refinement") is True
    assert budget.requests == 5
    assert budget.try_acquire(phase="refinement") is False
    assert budget.remaining == 0


def test_budget_retries_count_and_release_unused():
    budget = Budget(3, reserve_fraction=0.0)
    assert budget.try_acquire() is True
    assert budget.try_acquire(retry=True) is True
    assert budget.requests == 2 and budget.retries == 1
    budget.release_unused_request(retry=True)
    assert budget.requests == 1 and budget.retries == 0
    assert budget.snapshot().requests == 1
    assert budget.snapshot().remaining == 2


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "5"])
def test_budget_invalid_max_requests(value):
    with pytest.raises(ValueError):
        Budget(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("fraction", [-0.1, 1.1, float("nan"), True])
def test_budget_invalid_reserve_fraction(fraction):
    with pytest.raises(ValueError):
        Budget(10, reserve_fraction=fraction)


def test_budget_thread_safe_cap_never_exceeded():
    budget = Budget(25, reserve_fraction=0.0)
    results: list[bool] = []
    lock = threading.Lock()

    def worker():
        local = []
        for _ in range(20):
            local.append(budget.try_acquire())
        with lock:
            results.extend(local)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == 25
    assert budget.requests == 25
    assert budget.remaining == 0


# ---------------------------------------------------------------------------
# Backoff / Retry-After
# ---------------------------------------------------------------------------


def test_backoff_exponential_capped_and_jittered():
    policy = BackoffPolicy(
        max_retries=2, base_delay_s=0.5, max_delay_s=8.0, jitter_fraction=0.0
    )
    assert policy.max_retries == 2
    assert policy.compute_delay(1) == pytest.approx(0.5)
    assert policy.compute_delay(2) == pytest.approx(1.0)
    assert policy.compute_delay(3) == pytest.approx(2.0)
    assert policy.compute_delay(20) == pytest.approx(8.0)

    jittered = BackoffPolicy(
        base_delay_s=1.0,
        max_delay_s=10.0,
        jitter_fraction=0.25,
        jitter_source=lambda: 1.0,
    )
    assert jittered.compute_delay(1) == pytest.approx(1.25)
    assert jittered.compute_delay(2) == pytest.approx(2.5)
    # Bounded by max_delay regardless of exponential growth or jitter.
    assert jittered.compute_delay(10) == pytest.approx(10.0)

    # Out-of-range jitter samples are clamped, never produce negative/NaN.
    weird = BackoffPolicy(jitter_fraction=0.5, jitter_source=lambda: 10.0)
    assert weird.compute_delay(1) == pytest.approx(0.75)
    neg = BackoffPolicy(jitter_fraction=0.5, jitter_source=lambda: -5.0)
    assert neg.compute_delay(1) == pytest.approx(0.5)


def test_retry_after_is_respected_and_capped():
    policy = BackoffPolicy(base_delay_s=0.5, max_delay_s=5.0, jitter_fraction=0.0)
    assert policy.compute_delay(1, retry_after_seconds=3.0) == pytest.approx(3.0)
    assert policy.compute_delay(1, retry_after_seconds=30.0) == pytest.approx(5.0)
    # Retry-After smaller than computed delay does not lower the backoff.
    assert policy.compute_delay(3, retry_after_seconds=0.1) == pytest.approx(2.0)
    # Invalid Retry-After values are ignored.
    assert policy.compute_delay(1, retry_after_seconds=float("nan")) == pytest.approx(0.5)
    assert policy.compute_delay(1, retry_after_seconds=-2.0) == pytest.approx(0.5)


def test_backoff_validation():
    with pytest.raises(ValueError):
        BackoffPolicy(max_retries=-1)
    with pytest.raises(ValueError):
        BackoffPolicy(base_delay_s=float("inf"))
    with pytest.raises(ValueError):
        BackoffPolicy().compute_delay(0)


def test_parse_retry_after_seconds_and_http_date():
    assert parse_retry_after_header(None) is None
    assert parse_retry_after_header("") is None
    assert parse_retry_after_header("12") == 12.0
    assert parse_retry_after_header("1.5") == 1.5
    assert parse_retry_after_header("-3") is None
    assert parse_retry_after_header("nan") is None
    assert parse_retry_after_header("not-a-date") is None
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
    assert parse_retry_after_header("Wed, 16 Dec 2026 12:00:05 GMT", now=lambda: now) == 5.0
    assert parse_retry_after_header("Wed, 16 Dec 2026 11:59:55 GMT", now=lambda: now) == 0.0


# ---------------------------------------------------------------------------
# Cache keys and memory cache
# ---------------------------------------------------------------------------


def test_cache_key_is_deterministic_and_accepts_equivalent_frame_forms():
    frames_as_tuples = [("F1 at 1000 ms", "hash-a"), ("F2 at 3000 ms", "hash-b")]
    frames_as_mappings = [
        {"pts_ms": 1000, "label": "F1 at 1000 ms", "frame_hash": "hash-a"},
        {"pts_ms": 3000, "label": "F2 at 3000 ms", "frame_hash": "hash-b"},
    ]
    key = _key()
    assert key == _key()
    assert len(key) == 64
    assert _key(frames=frames_as_tuples) == key
    assert _key(frames=frames_as_mappings) == key
    # cue alias matches success_cue
    assert _key(success_cue=None, cue="Confirmation of joining") == key
    # FrameCandidate-like objects derive the same labels the pipeline sends.
    from takefork.core.models import FrameCandidate

    candidates = [
        FrameCandidate(pts_ms=1000, frame_hash="hash-a"),
        FrameCandidate(pts_ms=3000, frame_hash="hash-b"),
    ]
    assert _key(frames=candidates) == key


def test_cache_key_invalidates_on_any_contract_input():
    base = _key()
    detectors = default_detectors()

    variants = {
        "frame_hash": _key(frames=[FRAMES[0], FrameKey(3000, "F2 at 3000 ms", "hash-c")]),
        "frame_order": _key(frames=[FRAMES[1], FRAMES[0]]),
        "frame_label": _key(frames=[FRAMES[0], FrameKey(3000, "F2 at 3001 ms", "hash-b")]),
        "frame_label_with_pts": _key(
            frames=[FRAMES[0], FrameKey(3000, "F2 at 3500 ms", "hash-b")]
        ),
        "model": _key(model="gemini-decision-3"),
        "resolution": _key(resolution="low"),
        "task": _key(task="Join the newsletter"),
        "cue": _key(success_cue="A different confirmation"),
        "question": _key(
            detectors=[
                DetectorDef(id=detectors[0].id, question=detectors[0].question + " Extra?")
            ]
            + detectors[1:]
        ),
        "yes_means": _key(
            detectors=[
                DetectorDef(
                    id=detectors[0].id,
                    question=detectors[0].question,
                    yes_means="changed",
                )
            ]
            + detectors[1:]
        ),
        "detector_order": _key(detectors=list(reversed(detectors))),
        "detector_removed": _key(detectors=detectors[:-1]),
        "preprocessing": _key(preprocessing_version="jpeg-high-v2"),
        "prompt_version": _key(prompt_version=PROMPT_VERSION + "-next"),
        "adapter_version": _key(adapter_version="decisions-v1beta-2"),
    }
    for name, variant in variants.items():
        assert variant != base, f"expected cache key invalidation for {name}"
    assert len(set(variants.values())) == len(variants)

    # Thresholds trigger local recomputation, not a new provider request.
    changed_threshold = [
        DetectorDef(id=d.id, question=d.question, threshold=0.55, builtin=d.builtin,
                    yes_means=d.yes_means, hard_negative=d.hard_negative)
        for d in detectors
    ]
    assert _key(detectors=changed_threshold) == base


def test_cache_key_validation():
    with pytest.raises(ValueError):
        _key(frames=[])
    with pytest.raises(ValueError):
        _key(detectors=[])
    with pytest.raises(ValueError):
        make_window_cache_key(
            FRAMES,
            task="t",
            detectors=default_detectors(),
        )
    with pytest.raises(ValueError):
        _key(task="")
    with pytest.raises(ValueError):
        _key(success_cue="one", cue="two")
    with pytest.raises(ValueError):
        _key(frames=[FrameKey(1000, "", "hash")])
    with pytest.raises(ValueError):
        _key(frames=[FrameKey(1000, "F1", "")])
    with pytest.raises(ValueError):
        _key(frames=[("label-only",)])


def test_memory_cache_protocol_copy_isolation_and_serialization():
    cache = MemoryResponseCache()
    assert isinstance(cache, ResponseCache)
    response = CachedWindowResponse(
        answers={
            "f1_error": CachedAnswer(probability=0.9, confidence=0.8),
            "f1_success": CachedAnswer(probability=None, probability_error="missing_answer"),
        },
        input_tokens=321,
        usage_available=True,
    )
    cache.put("k1", response)
    # Mutating the original or returned value must not affect stored data.
    response.answers["f1_error"] = CachedAnswer(probability=0.0)  # type: ignore[index]
    first = cache.get("k1")
    assert first is not None
    assert first.answers["f1_error"].probability == 0.9
    first.answers["f1_error"] = CachedAnswer(probability=0.1)  # type: ignore[index]
    second = cache.get("k1")
    assert second is not None
    assert second.answers["f1_error"].probability == 0.9
    assert cache.get("missing") is None
    assert "k1" in cache and len(cache) == 1
    assert cache.keys == ["k1"]

    # Round-trip through plain JSON-compatible dict (SQLite adapter shape).
    serialized = second.to_dict()
    restored = coerce_cached_response(serialized)
    assert restored == second
    cache.put("k2", serialized)  # type: ignore[arg-type]
    assert cache.get("k2") == second

    # Corrupt or non-cache values are ignored/miss, not trusted.
    assert coerce_cached_response("nope") is None
    assert coerce_cached_response({"answers": {"x": {"probability": "bad"}}}) is not None
    raw = coerce_cached_response({"answers": {"x": {"probability": True, "confidence": 2}}})
    assert raw is not None
    assert raw.answers["x"].probability is None
    assert raw.answers["x"].confidence is None

    cache.clear()
    assert len(cache) == 0 and cache.get("k1") is None
