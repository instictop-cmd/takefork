"""Synchronous, bounded orchestration of Gemini window scoring.

``score_windows(...)`` (alias ``run_scoring(...)``) scores ordered windows
with at most two concurrent outbound provider requests, a hard request
budget (default 60, 20% reserved for refinement), response caching,
pause/resume/cancel controls and explicit partial-result accounting.

Key behaviors
-------------
* Every outbound request, including retries, is counted against ``Budget``.
  The cap is never exceeded.  Retries use bounded exponential backoff with
  jitter and honour ``Retry-After`` (max ``BackoffPolicy.max_retries``,
  default two).
* 401/403 stops scheduling immediately, records a clear key/access error and
  marks never-attempted windows unscanned.  Non-retryable 4xx, safety
  refusals, malformed responses and request timeouts never trigger blind
  retries (timeouts *are* bounded-retryable; 4xx/malformed 200 are not).
* ``pause_event`` stops scheduling new windows after active work; clearing it
  resumes.  ``cancel_event`` stops scheduling immediately, discards late
  answers (no observations, no cache writes) and marks the run cancelled.
* Cache hits make zero provider requests.  Successful responses are cached
  immediately; cache values contain only parsed probabilities, confidence and
  usage.
* Windows that are not scored are marked ``failed``, ``unscanned`` or
  ``cancelled`` with sanitized fixed messages.  A run is never reported
  ``complete`` when any window was not scored.
* Frame extraction lazily imports ``takefork.media.sampling.extract_frame_jpeg``
  through ``make_frame_provider(video_path)``; tests inject
  ``frame_provider(pts_ms, max_width) -> jpeg_bytes``.
* No alternate provider fallback and no fixture replay live in this module.

Public API
----------
``WindowFrame(pts_ms, frame_hash=None)``, ``WindowSpec(index, start_ms, end_ms,
frames)``, ``coerce_windows(windows)``
``score_windows(windows, detectors, *, task, success_cue, frame_provider=None,
video_path=None, client, cache=None, budget=None, max_requests=60,
reserve_fraction=0.2, concurrency=2, phase="scoring", max_retries=2,
backoff_policy=None, pause_event=None, cancel_event=None,
on_progress=None, on_usage=None, sleeper=None, clock=None,
frame_max_width=1280, resolution="high", preprocessing_version=...,
adapter_version=..., prompt_version=..., run_id=None, poll_interval_s=0.02)
    -> ScoringResult``
``run_scoring(...)`` (same signature)
``make_frame_provider(video_path)``
Result models: ``WindowResult``, ``ProviderCallRecord``, ``UsageSnapshot``,
``ProgressEvent``, ``ScoringResult``.

Result status values
--------------------
Window: ``complete`` | ``cached`` | ``failed`` | ``unscanned`` | ``cancelled``
Run: ``complete`` | ``partial`` | ``failed`` | ``cancelled``

``processed_windows`` in ``ProgressEvent`` counts windows with a terminal
``WindowResult`` (including failed/unscanned/cancelled);
``remaining_windows = total_windows - processed_windows``.

Integration notes for E/D
-------------------------
* Pass ``budget=Budget(...)`` to share one budget between base scoring
  (``phase="scoring"``) and refinement (``phase="refinement"``).  A fresh
  ``Budget(max_requests, reserve_fraction=0.2)`` allows base scoring
  ``max_requests - reserve_requests`` requests and refinement up to the full
  cap.
* ``ScoringResult.provider_calls`` lists every outbound call with a
  generated request id; ``result.observations`` contains only windows with
  status ``complete`` or ``cached``.  Observations from a cache hit keep
  ``origin=Origin.LIVE_GEMINI`` and have ``request_id=None``.
* Usage: ``UsageSnapshot.input_tokens`` is a sum only when at least one
  provider call succeeded and every successful provider response supplied
  ``usage.total_input_tokens``; otherwise it is ``None`` and
  ``usage_unavailable_count`` records missing-usage responses.  Cache hits
  never add tokens.  Zero provider calls yields ``input_tokens=None``.
* ``client`` is normally a ``GeminiDecisionClient``; any object exposing a
  non-empty ``model`` string and ``send_request(body, request_id=...)`` is
  accepted for service/test injection.  Cache ``get``/``put`` calls are
  serialized by the orchestrator so a SQLite-backed adapter need not be
  thread-safe.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import importlib
import inspect
import logging
import math
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from takefork.core.models import (
    CONCURRENCY_LIMIT,
    DEFAULT_ADAPTER_VERSION,
    DEFAULT_MAX_REQUESTS,
    DetectorDef,
    Observation,
    Origin,
    TimeRange,
)

from .budget import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_RESERVE_FRACTION,
    BackoffPolicy,
    Budget,
    BudgetPhase,
)
from .cache import (
    DEFAULT_PREPROCESSING_VERSION,
    CachedAnswer,
    CachedWindowResponse,
    FrameKey,
    ResponseCache,
    coerce_cached_response,
    make_window_cache_key,
)
from .errors import (
    AuthError,
    PromptValidationError,
    ProviderError,
    RequestRejectedError,
    RequestTimeoutError,
    ResponseFormatError,
)
from .gemini import GeminiDecisionClient, ParsedAnswer
from .prompt import (
    MAX_FRAMES_PER_WINDOW,
    MAX_QUESTIONS_PER_REQUEST,
    PROMPT_VERSION,
    SUPPORTED_RESOLUTIONS,
    FrameInput,
    PreparedWindowRequest,
    label_for_frame,
    prepare_window_request,
    sanitize_untrusted_text,
)

logger = logging.getLogger("takefork.providers.pipeline")

FrameProvider = Callable[[int, int], bytes]

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_SAFE_ERROR_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CALLABLE_CLOCK = Callable[[], float]
_SLEEPER = Callable[[float], None]


def make_frame_provider(
    video_path: str | Path,
    *,
    max_width: int = 1280,
) -> FrameProvider:
    """Return a lazy frame provider backed by ``takefork.media.sampling``.

    ``takefork.media.sampling`` is imported only when the first frame is
    requested.  ``extract_frame_jpeg`` may accept ``(path, pts_ms, max_width)``
    or ``(path, pts_ms, max_width=...)``; both shapes are adapted.
    """
    path = str(video_path)

    def provider(pts_ms: int, width: int) -> bytes:
        # Lazy import: the media layer is only touched when a frame is needed.
        fn: Any
        try:
            from takefork.media.sampling import extract_frame_jpeg as sampling_fn

            fn = sampling_fn
        except ModuleNotFoundError as exc:
            if exc.name not in ("takefork.media.sampling", "takefork.media"):
                raise
            try:
                from takefork.media.frames import extract_frame_jpeg as frame_fn

                fn = frame_fn
            except (ImportError, AttributeError):
                media_module = importlib.import_module("takefork.media")
                fn = media_module.extract_frame_jpeg
        params: Any
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        effective_width = width or max_width
        if "max_width" in params:
            return fn(path, pts_ms, max_width=effective_width)
        if "width" in params:
            return fn(path, pts_ms, width=effective_width)
        if len(params) >= 3:
            return fn(path, pts_ms, effective_width)
        return fn(path, pts_ms)

    return provider


@dataclass(frozen=True)
class WindowFrame:
    pts_ms: int
    frame_hash: str | None = None


@dataclass(frozen=True)
class WindowSpec:
    index: int
    start_ms: int
    end_ms: int
    frames: tuple[WindowFrame, ...]

    @property
    def window_id(self) -> str:
        return f"w{self.index}"


def coerce_windows(windows: Sequence[Any]) -> list[WindowSpec]:
    """Accept ``WindowSpec``, ``PlannedWindow``-like objects or mappings."""
    specs: list[WindowSpec] = []
    seen_indices: set[int] = set()
    for position, raw in enumerate(windows):
        index: Any
        start_ms: Any
        end_ms: Any
        raw_frames: Any
        if isinstance(raw, WindowSpec):
            index = raw.index
            start_ms = raw.start_ms
            end_ms = raw.end_ms
            raw_frames = raw.frames
        elif isinstance(raw, Mapping):
            index = raw.get("index", position)
            start_ms = raw.get("start_ms")
            end_ms = raw.get("end_ms")
            raw_frames = raw.get("frames", ())
        else:
            index = getattr(raw, "index", position)
            start_ms = getattr(raw, "start_ms", None)
            end_ms = getattr(raw, "end_ms", None)
            raw_frames = getattr(raw, "frames", ())
        for name, value in (("index", index), ("start_ms", start_ms), ("end_ms", end_ms)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise PromptValidationError(f"window {position} has invalid {name}")
        if index < 0:
            raise PromptValidationError(f"window {position} has a negative index")
        if start_ms < 0 or end_ms <= start_ms:
            raise PromptValidationError(
                f"window {index} must satisfy 0 <= start_ms < end_ms"
            )
        if index in seen_indices:
            raise PromptValidationError(f"duplicate window index {index}")
        seen_indices.add(index)
        if isinstance(raw_frames, (str, bytes)) or not isinstance(raw_frames, Iterable):
            raise PromptValidationError(f"window {index} frames must be a sequence")
        frames: list[WindowFrame] = []
        for frame_pos, raw_frame in enumerate(list(raw_frames), start=1):
            pts_ms: Any
            frame_hash: Any
            if isinstance(raw_frame, WindowFrame):
                pts_ms, frame_hash = raw_frame.pts_ms, raw_frame.frame_hash
            elif isinstance(raw_frame, bool):
                raise PromptValidationError(f"window {index} frame {frame_pos} has invalid pts_ms")
            elif isinstance(raw_frame, int):
                pts_ms, frame_hash = raw_frame, None
            elif isinstance(raw_frame, Mapping):
                pts_ms = raw_frame.get("pts_ms")
                frame_hash = raw_frame.get("frame_hash")
            else:
                pts_ms = getattr(raw_frame, "pts_ms", None)
                frame_hash = getattr(raw_frame, "frame_hash", None)
            if isinstance(pts_ms, bool) or not isinstance(pts_ms, int) or pts_ms < 0:
                raise PromptValidationError(
                    f"window {index} frame {frame_pos} pts_ms must be a non-negative integer"
                )
            if frame_hash is not None and (
                not isinstance(frame_hash, str) or not frame_hash.strip()
            ):
                raise PromptValidationError(
                    f"window {index} frame {frame_pos} frame_hash must be a non-empty string or None"
                )
            frames.append(WindowFrame(pts_ms=pts_ms, frame_hash=frame_hash))
        if not frames:
            raise PromptValidationError(f"window {index} has no frames")
        if len(frames) > MAX_FRAMES_PER_WINDOW:
            raise PromptValidationError(
                f"window {index} has {len(frames)} frames; maximum is {MAX_FRAMES_PER_WINDOW}"
            )
        seen_pts: set[int] = set()
        for frame in frames:
            if frame.pts_ms in seen_pts:
                raise PromptValidationError(
                    f"window {index} repeats frame timestamp {frame.pts_ms} ms"
                )
            seen_pts.add(frame.pts_ms)
        specs.append(
            WindowSpec(
                index=index,
                start_ms=start_ms,
                end_ms=end_ms,
                frames=tuple(frames),
            )
        )
    return specs


def _validate_inputs(
    specs: Sequence[WindowSpec],
    detectors: Sequence[DetectorDef],
    task: str,
    success_cue: str,
    resolution: str,
    prompt_version: str,
) -> list[DetectorDef]:
    if not detectors:
        raise PromptValidationError("at least one detector is required")
    normalized: list[DetectorDef] = []
    seen_ids: set[str] = set()
    for detector in detectors:
        if not isinstance(detector, DetectorDef):
            raise PromptValidationError("detectors must be DetectorDef instances")
        if not _ID_RE.fullmatch(detector.id):
            raise PromptValidationError(f"unsafe detector id {detector.id!r}")
        if detector.id in seen_ids:
            raise PromptValidationError(f"duplicate detector id {detector.id!r}")
        if not sanitize_untrusted_text(detector.question, max_length=1200):
            raise PromptValidationError(f"detector {detector.id!r} has a blank question")
        seen_ids.add(detector.id)
        normalized.append(detector)
    if not isinstance(task, str) or not sanitize_untrusted_text(task, max_length=500):
        raise PromptValidationError("task must be a non-blank string")
    if not isinstance(success_cue, str) or not sanitize_untrusted_text(success_cue, max_length=500):
        raise PromptValidationError("success_cue must be a non-blank string")
    if resolution not in SUPPORTED_RESOLUTIONS:
        raise PromptValidationError(
            f"resolution must be one of {', '.join(SUPPORTED_RESOLUTIONS)}"
        )
    if not isinstance(prompt_version, str) or not prompt_version.strip():
        raise PromptValidationError("prompt_version must be a non-empty string")
    for spec in specs:
        question_count = len(spec.frames) * len(normalized)
        if question_count > MAX_QUESTIONS_PER_REQUEST:
            raise PromptValidationError(
                f"window {spec.window_id} would contain {question_count} questions; "
                f"maximum is {MAX_QUESTIONS_PER_REQUEST}"
            )
    return normalized


def _merge_spans(spans: Iterable[tuple[int, int]]) -> list[TimeRange]:
    ordered = sorted((start, end) for start, end in spans if end > start)
    merged: list[tuple[int, int]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return [TimeRange(start_ms=start, end_ms=end) for start, end in merged]


@dataclass
class WindowResult:
    window_id: str
    index: int
    start_ms: int
    end_ms: int
    status: Literal["complete", "cached", "failed", "unscanned", "cancelled"]
    cache_hit: bool = False
    attempts: int = 0
    observations: list[Observation] = field(default_factory=list)
    error_code: str | None = None
    error: str | None = None
    request_ids: list[str] = field(default_factory=list)
    frame_labels: tuple[str, ...] = ()
    frame_hashes: tuple[str, ...] = ()
    cache_key: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("complete", "cached")

    def to_dict(self, *, include_observations: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "window_id": self.window_id,
            "index": self.index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "status": self.status,
            "ok": self.ok,
            "cache_hit": self.cache_hit,
            "attempts": self.attempts,
            "error_code": self.error_code,
            "error": self.error,
            "request_ids": list(self.request_ids),
            "frame_labels": list(self.frame_labels),
            "frame_hashes": list(self.frame_hashes),
            "cache_key": self.cache_key,
            "observation_count": len(self.observations),
        }
        if include_observations:
            data["observations"] = [
                obs.model_dump(mode="json") for obs in self.observations
            ]
        return data


@dataclass(frozen=True)
class ProviderCallRecord:
    request_id: str
    window_index: int
    window_id: str
    attempt: int
    phase: str
    status_code: int | None = None
    outcome: str = "success"
    error_code: str | None = None
    retryable: bool = False
    duration_ms: float | None = None
    input_tokens: int | None = None
    usage_available: bool = False
    retry_after_s: float | None = None

    @property
    def is_retry(self) -> bool:
        return self.attempt > 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "window_index": self.window_index,
            "window_id": self.window_id,
            "attempt": self.attempt,
            "is_retry": self.is_retry,
            "phase": self.phase,
            "status_code": self.status_code,
            "outcome": self.outcome,
            "error_code": self.error_code,
            "retryable": self.retryable,
            "duration_ms": self.duration_ms,
            "input_tokens": self.input_tokens,
            "usage_available": self.usage_available,
            "retry_after_s": self.retry_after_s,
        }


@dataclass(frozen=True)
class UsageSnapshot:
    requests: int = 0
    retries: int = 0
    input_tokens: int | None = None
    usage_unavailable_count: int = 0
    cache_hits: int = 0
    windows_total: int = 0
    processed_windows: int = 0
    remaining_windows: int = 0
    complete_windows: int = 0
    failed_windows: int = 0
    unscanned_windows: int = 0
    cancelled_windows: int = 0

    @property
    def usage_available(self) -> bool:
        return self.input_tokens is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "retries": self.retries,
            "input_tokens": self.input_tokens,
            "usage_available": self.usage_available,
            "usage_unavailable_count": self.usage_unavailable_count,
            "cache_hits": self.cache_hits,
            "windows_total": self.windows_total,
            "processed_windows": self.processed_windows,
            "remaining_windows": self.remaining_windows,
            "complete_windows": self.complete_windows,
            "failed_windows": self.failed_windows,
            "unscanned_windows": self.unscanned_windows,
            "cancelled_windows": self.cancelled_windows,
        }


@dataclass(frozen=True)
class ProgressEvent:
    stage: str
    processed_windows: int
    total_windows: int
    remaining_windows: int
    usage: UsageSnapshot
    window: WindowResult | None = None
    error_code: str | None = None
    error: str | None = None

    def to_dict(self, *, include_window_observations: bool = False) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "processed_windows": self.processed_windows,
            "total_windows": self.total_windows,
            "remaining_windows": self.remaining_windows,
            "usage": self.usage.to_dict(),
            "window": (
                self.window.to_dict(include_observations=include_window_observations)
                if self.window is not None
                else None
            ),
            "error_code": self.error_code,
            "error": self.error,
        }


@dataclass
class ScoringResult:
    run_id: str
    status: Literal["complete", "partial", "failed", "cancelled"]
    windows: list[WindowResult]
    observations: list[Observation]
    provider_calls: list[ProviderCallRecord]
    usage: UsageSnapshot
    error_code: str | None = None
    error: str | None = None
    failed_window_indices: list[int] = field(default_factory=list)
    unscanned_window_indices: list[int] = field(default_factory=list)
    cancelled_window_indices: list[int] = field(default_factory=list)
    failed_spans: list[TimeRange] = field(default_factory=list)
    unscanned_spans: list[TimeRange] = field(default_factory=list)
    cancelled_spans: list[TimeRange] = field(default_factory=list)
    partial: bool = False

    @property
    def complete(self) -> bool:
        return self.status == "complete"

    @property
    def incomplete_spans(self) -> list[TimeRange]:
        return _merge_spans(
            [
                (span.start_ms, span.end_ms)
                for span in (
                    self.failed_spans + self.unscanned_spans + self.cancelled_spans
                )
            ]
        )

    def to_dict(self, *, include_observations: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "run_id": self.run_id,
            "status": self.status,
            "complete": self.complete,
            "partial": self.partial,
            "error_code": self.error_code,
            "error": self.error,
            "usage": self.usage.to_dict(),
            "windows": [
                window.to_dict(include_observations=include_observations)
                for window in self.windows
            ],
            "provider_calls": [call.to_dict() for call in self.provider_calls],
            "failed_window_indices": list(self.failed_window_indices),
            "unscanned_window_indices": list(self.unscanned_window_indices),
            "cancelled_window_indices": list(self.cancelled_window_indices),
            "failed_spans": [span.model_dump() for span in self.failed_spans],
            "unscanned_spans": [span.model_dump() for span in self.unscanned_spans],
            "cancelled_spans": [span.model_dump() for span in self.cancelled_spans],
            "observation_count": len(self.observations),
        }
        if include_observations:
            data["observations"] = [
                obs.model_dump(mode="json") for obs in self.observations
            ]
        return data


class _RunTracker:
    """Thread-safe call/window accounting used for callbacks."""

    def __init__(
        self,
        total_windows: int,
        *,
        on_usage: Callable[[UsageSnapshot], None] | None,
    ) -> None:
        self._lock = threading.RLock()
        self._total = total_windows
        self._on_usage = on_usage
        self._records: list[ProviderCallRecord] = []
        self._known_tokens = 0
        self._success_responses = 0
        self._missing_usage_responses = 0
        self._statuses: dict[int, WindowResult] = {}

    def _snapshot_locked(self) -> UsageSnapshot:
        requests = len(self._records)
        retries = sum(1 for record in self._records if record.attempt > 1)
        if self._success_responses == 0 or self._missing_usage_responses > 0:
            input_tokens: int | None = None
        else:
            input_tokens = self._known_tokens
        complete = sum(1 for r in self._statuses.values() if r.ok)
        failed = sum(1 for r in self._statuses.values() if r.status == "failed")
        unscanned = sum(1 for r in self._statuses.values() if r.status == "unscanned")
        cancelled = sum(1 for r in self._statuses.values() if r.status == "cancelled")
        finalized = len(self._statuses)
        return UsageSnapshot(
            requests=requests,
            retries=retries,
            input_tokens=input_tokens,
            usage_unavailable_count=self._missing_usage_responses,
            cache_hits=sum(1 for r in self._statuses.values() if r.cache_hit),
            windows_total=self._total,
            processed_windows=finalized,
            remaining_windows=max(0, self._total - finalized),
            complete_windows=complete,
            failed_windows=failed,
            unscanned_windows=unscanned,
            cancelled_windows=cancelled,
        )

    def _notify_locked(self) -> None:
        if self._on_usage is None:
            return
        try:
            self._on_usage(self._snapshot_locked())
        except Exception as exc:  # noqa: BLE001 - observer must not break scoring
            logger.warning("usage callback failed (%s)", type(exc).__name__)

    def add_call(
        self,
        record: ProviderCallRecord,
        *,
        response_success: bool,
        input_tokens: int | None,
    ) -> None:
        with self._lock:
            self._records.append(record)
            if response_success:
                self._success_responses += 1
                if input_tokens is None:
                    self._missing_usage_responses += 1
                else:
                    self._known_tokens += input_tokens
            self._notify_locked()

    def note_window(self, result: WindowResult) -> None:
        with self._lock:
            self._statuses[result.index] = result

    def snapshot(self) -> UsageSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def notify_usage(self) -> None:
        with self._lock:
            self._notify_locked()

    @property
    def records(self) -> list[ProviderCallRecord]:
        with self._lock:
            return list(self._records)


def _safe_callback(callback: Callable[[Any], None] | None, payload: Any, label: str) -> None:
    if callback is None:
        return
    try:
        callback(payload)
    except Exception as exc:  # noqa: BLE001 - observer must not break scoring
        logger.warning("%s callback failed (%s)", label, type(exc).__name__)


def _safe_error_code(value: Any, fallback: str = "unknown_error") -> str:
    if isinstance(value, str) and _SAFE_ERROR_RE.fullmatch(value):
        return value
    return fallback


def _record_outcome(error: ProviderError) -> str:
    if isinstance(error, AuthError):
        return "auth_error"
    if isinstance(error, (RequestTimeoutError,)) or error.code == "timeout":
        return "timeout"
    if error.retryable:
        return "retryable_error"
    if isinstance(error, (RequestRejectedError, ResponseFormatError)):
        return "request_error"
    return "provider_error"


def _duration_ms(start: float, end: float) -> float | None:
    delta = end - start
    if not isinstance(delta, (int, float)) or isinstance(delta, bool) or not math.isfinite(delta):
        return None
    return round(max(0.0, float(delta)) * 1000.0, 3)


def _sleep_for_retry(
    delay: float,
    sleeper: _SLEEPER | None,
    cancel_event: threading.Event,
) -> bool:
    """Sleep for a retry; return False when cancelled."""
    if cancel_event.is_set():
        return False
    if delay <= 0:
        return not cancel_event.is_set()
    if sleeper is not None:
        sleeper(delay)
    else:
        if cancel_event.wait(delay):
            return False
    return not cancel_event.is_set()


def _wait_poll(interval: float, cancel_event: threading.Event) -> None:
    if interval <= 0:
        return
    cancel_event.wait(interval)


def _observations_from_answers(
    prepared: PreparedWindowRequest,
    answers: Mapping[str, ParsedAnswer],
    frame_hashes: Mapping[int, str],
    window_id: str,
    *,
    run_id: str,
    request_id: str | None,
) -> list[Observation]:
    observations: list[Observation] = []
    for question in prepared.questions:
        answer = answers.get(question.key)
        if answer is None:
            probability: float | None = None
            confidence: float | None = None
            prob_error: str | None = "missing_answer"
        else:
            probability = answer.probability
            confidence = answer.confidence
            prob_error = answer.probability_error
        if probability is None:
            error_text = _safe_error_code(prob_error, "unknown_answer_error")
        else:
            error_text = None
        observations.append(
            Observation(
                run_id=run_id,
                pts_ms=question.pts_ms,
                frame_hash=frame_hashes.get(question.frame_number),
                question_id=question.detector_id,
                question_hash=question.question_hash,
                probability=probability,
                confidence=confidence,
                request_id=request_id,
                error=error_text,
                origin=Origin.LIVE_GEMINI,
                frame_label=question.frame_label,
                window_id=window_id,
            )
        )
    return observations


def score_windows(
    windows: Sequence[Any],
    detectors: Sequence[DetectorDef],
    *,
    task: str,
    success_cue: str,
    frame_provider: FrameProvider | None = None,
    video_path: str | Path | None = None,
    client: GeminiDecisionClient,
    cache: ResponseCache | None = None,
    budget: Budget | None = None,
    max_requests: int = DEFAULT_MAX_REQUESTS,
    reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
    concurrency: int = CONCURRENCY_LIMIT,
    phase: BudgetPhase = "scoring",
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_policy: BackoffPolicy | None = None,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[ProgressEvent], None] | None = None,
    on_usage: Callable[[UsageSnapshot], None] | None = None,
    sleeper: _SLEEPER | None = None,
    clock: _CALLABLE_CLOCK | None = None,
    frame_max_width: int = 1280,
    resolution: str = "high",
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    adapter_version: str = DEFAULT_ADAPTER_VERSION,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    poll_interval_s: float = 0.02,
) -> ScoringResult:
    """Score ordered windows with bounded concurrency, budget and controls."""
    if not callable(getattr(client, "send_request", None)):
        raise TypeError(
            "client must provide send_request(body, request_id=None) (normally GeminiDecisionClient)"
        )
    if not isinstance(getattr(client, "model", None), str) or not client.model.strip():
        raise TypeError("client must expose a non-empty model string")
    if phase not in ("scoring", "refinement"):
        raise ValueError("phase must be 'scoring' or 'refinement'")
    if pause_event is not None and not isinstance(pause_event, threading.Event):
        raise TypeError("pause_event must be a threading.Event or None")
    if cancel_event is not None and not isinstance(cancel_event, threading.Event):
        raise TypeError("cancel_event must be a threading.Event or None")
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise ValueError("concurrency must be a positive integer")
    effective_concurrency = min(concurrency, CONCURRENCY_LIMIT)
    if isinstance(frame_max_width, bool) or not isinstance(frame_max_width, int) or frame_max_width < 1:
        raise ValueError("frame_max_width must be a positive integer")
    if not isinstance(poll_interval_s, (int, float)) or isinstance(poll_interval_s, bool) or poll_interval_s <= 0:
        raise ValueError("poll_interval_s must be positive")
    if frame_provider is None:
        if video_path is None:
            raise ValueError("frame_provider or video_path is required")
        frame_provider = make_frame_provider(video_path, max_width=frame_max_width)
    if not callable(frame_provider):
        raise TypeError("frame_provider must be callable")
    if cache is not None and (
        not callable(getattr(cache, "get", None)) or not callable(getattr(cache, "put", None))
    ):
        raise TypeError("cache must implement get(key) and put(key, response)")
    if budget is not None and not isinstance(budget, Budget):
        raise TypeError("budget must be a Budget instance")

    specs = coerce_windows(windows)
    normalized_detectors = _validate_inputs(
        specs, detectors, task, success_cue, resolution, prompt_version
    )
    if not isinstance(preprocessing_version, str) or not preprocessing_version:
        raise ValueError("preprocessing_version must be a non-empty string")
    if not isinstance(adapter_version, str) or not adapter_version:
        raise ValueError("adapter_version must be a non-empty string")

    active_budget = (
        budget
        if budget is not None
        else Budget(max_requests, reserve_fraction=reserve_fraction)
    )
    backoff = backoff_policy if backoff_policy is not None else BackoffPolicy(max_retries=max_retries)
    if not isinstance(backoff, BackoffPolicy):
        raise TypeError("backoff_policy must be a BackoffPolicy instance")
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise ValueError("max_retries must be a non-negative integer")

    pause_ev = pause_event if pause_event is not None else threading.Event()
    cancel_ev = cancel_event if cancel_event is not None else threading.Event()
    clock_fn: _CALLABLE_CLOCK = clock if clock is not None else time.monotonic
    resolved_run_id = run_id if run_id is not None else uuid.uuid4().hex
    if not isinstance(resolved_run_id, str) or not resolved_run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    total = len(specs)

    tracker = _RunTracker(total, on_usage=on_usage)
    auth_lock = threading.Lock()
    auth_state: dict[str, str | None] = {"message": None}
    auth_abort_event = threading.Event()
    cache_lock = threading.Lock()

    def _labels_for(spec: WindowSpec) -> tuple[str, ...]:
        return tuple(
            label_for_frame(i, frame.pts_ms)
            for i, frame in enumerate(spec.frames, start=1)
        )

    def _base_result(spec: WindowSpec, status: str) -> WindowResult:
        return WindowResult(
            window_id=spec.window_id,
            index=spec.index,
            start_ms=spec.start_ms,
            end_ms=spec.end_ms,
            status=status,  # type: ignore[arg-type]
            frame_labels=_labels_for(spec),
        )

    def _worker(spec: WindowSpec) -> WindowResult:
        labels = _labels_for(spec)

        def fail(
            code: str,
            message: str,
            *,
            attempts: int = 0,
            request_ids: list[str] | None = None,
            cache_key: str | None = None,
            status: str = "failed",
            frame_hashes: tuple[str, ...] = (),
        ) -> WindowResult:
            return WindowResult(
                window_id=spec.window_id,
                index=spec.index,
                start_ms=spec.start_ms,
                end_ms=spec.end_ms,
                status=status,  # type: ignore[arg-type]
                attempts=attempts,
                error_code=code,
                error=message,
                request_ids=list(request_ids or []),
                frame_labels=labels,
                frame_hashes=frame_hashes,
                cache_key=cache_key,
            )

        def cancelled_result(
            attempts: int = 0,
            request_ids: list[str] | None = None,
            cache_key: str | None = None,
        ) -> WindowResult:
            return fail(
                "cancelled",
                "Analysis was cancelled; this answer was discarded or not scored.",
                attempts=attempts,
                request_ids=request_ids,
                cache_key=cache_key,
                status="cancelled",
            )

        if cancel_ev.is_set():
            return cancelled_result()
        if auth_abort_event.is_set():
            return fail(
                "auth_error",
                "Not attempted: Gemini key/access error stopped the queue.",
                status="unscanned",
            )

        frame_inputs: list[FrameInput] = []
        frame_keys: list[FrameKey] = []
        frame_hashes_list: list[str] = []
        hash_by_number: dict[int, str] = {}
        for position, frame in enumerate(spec.frames, start=1):
            if cancel_ev.is_set():
                return cancelled_result()
            try:
                raw = frame_provider(frame.pts_ms, frame_max_width)
            except Exception as exc:  # noqa: BLE001 - sanitize, never include paths
                logger.info(
                    "frame extraction failed for %s at %d ms (%s)",
                    spec.window_id,
                    frame.pts_ms,
                    type(exc).__name__,
                )
                return fail(
                    "frame_extraction_failed",
                    f"Could not extract a frame at {frame.pts_ms} ms for window {spec.window_id} "
                    f"({type(exc).__name__}).",
                )
            if not isinstance(raw, (bytes, bytearray, memoryview)):
                return fail(
                    "frame_extraction_failed",
                    f"Frame provider returned invalid image bytes at {frame.pts_ms} ms for "
                    f"window {spec.window_id}.",
                )
            data = bytes(raw)
            if not data:
                return fail(
                    "frame_extraction_failed",
                    f"Frame provider returned no image bytes at {frame.pts_ms} ms for "
                    f"window {spec.window_id}.",
                )
            if frame.frame_hash is not None:
                frame_hash = frame.frame_hash
            else:
                frame_hash = hashlib.sha256(data).hexdigest()
            label = labels[position - 1]
            frame_inputs.append(FrameInput(pts_ms=frame.pts_ms, jpeg_bytes=data))
            frame_keys.append(FrameKey(pts_ms=frame.pts_ms, label=label, frame_hash=frame_hash))
            frame_hashes_list.append(frame_hash)
            hash_by_number[position] = frame_hash

        if cancel_ev.is_set():
            return cancelled_result()

        frame_hashes_tuple = tuple(frame_hashes_list)
        try:
            prepared = prepare_window_request(
                frames=frame_inputs,
                detectors=normalized_detectors,
                task=task,
                success_cue=success_cue,
                model=client.model,
                resolution=resolution,
                window_start_ms=spec.start_ms,
                window_end_ms=spec.end_ms,
                prompt_version=prompt_version,
            )
        except PromptValidationError as exc:
            return fail(
                "invalid_request",
                f"Window failed prompt validation before sending: {exc}",
                frame_hashes=frame_hashes_tuple,
            )

        cache_key: str | None = None
        if cache is not None:
            try:
                cache_key = make_window_cache_key(
                    frame_keys,
                    model=client.model,
                    resolution=resolution,
                    task=task,
                    success_cue=success_cue,
                    detectors=normalized_detectors,
                    preprocessing_version=preprocessing_version,
                    adapter_version=adapter_version,
                    prompt_version=prompt_version,
                )
            except Exception as exc:  # noqa: BLE001 - cache/local issue must not leak
                logger.warning("cache key failed for %s (%s)", spec.window_id, type(exc).__name__)
                cache_key = None
            if cache_key is not None:
                cached_value: Any = None
                try:
                    with cache_lock:
                        cached_value = cache.get(cache_key)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("cache get failed for %s (%s)", spec.window_id, type(exc).__name__)
                normalized_cached = coerce_cached_response(cached_value)
                if normalized_cached is not None:
                    if cancel_ev.is_set():
                        return cancelled_result(cache_key=cache_key)
                    observations = _observations_from_answers(
                        prepared,
                        {
                            key: ParsedAnswer(
                                probability=answer.probability,
                                confidence=answer.confidence,
                                probability_error=answer.probability_error,
                                confidence_error=answer.confidence_error,
                                present=True,
                            )
                            for key, answer in normalized_cached.answers.items()
                        },
                        hash_by_number,
                        spec.window_id,
                        run_id=resolved_run_id,
                        request_id=None,
                    )
                    return WindowResult(
                        window_id=spec.window_id,
                        index=spec.index,
                        start_ms=spec.start_ms,
                        end_ms=spec.end_ms,
                        status="cached",
                        cache_hit=True,
                        attempts=0,
                        observations=observations,
                        frame_labels=labels,
                        frame_hashes=frame_hashes_tuple,
                        cache_key=cache_key,
                    )

        attempts = 0
        request_ids: list[str] = []
        attempt_number = 1
        last_error: ProviderError | None = None
        while True:
            if cancel_ev.is_set():
                return cancelled_result(
                    attempts=attempts,
                    request_ids=request_ids,
                    cache_key=cache_key,
                )
            if auth_abort_event.is_set():
                if attempts == 0:
                    return fail(
                        "auth_error",
                        "Not attempted: Gemini key/access error stopped the queue.",
                        status="unscanned",
                        cache_key=cache_key,
                        frame_hashes=frame_hashes_tuple,
                    )
                return fail(
                    "auth_error",
                    "Stopped after a Gemini key/access error was reported by another request.",
                    attempts=attempts,
                    request_ids=request_ids,
                    cache_key=cache_key,
                    frame_hashes=frame_hashes_tuple,
                )
            is_retry = attempt_number > 1
            if not active_budget.try_acquire(retry=is_retry, phase=phase):
                if attempts == 0:
                    return fail(
                        "budget_exhausted",
                        "Request budget exhausted before this window was scored.",
                        attempts=0,
                        request_ids=request_ids,
                        cache_key=cache_key,
                        status="unscanned",
                        frame_hashes=frame_hashes_tuple,
                    )
                suffix = f" (last error: {last_error.code})" if last_error is not None else ""
                return fail(
                    "budget_exhausted",
                    f"Request budget exhausted before retry{suffix}.",
                    attempts=attempts,
                    request_ids=request_ids,
                    cache_key=cache_key,
                    frame_hashes=frame_hashes_tuple,
                )
            if cancel_ev.is_set():
                active_budget.release_unused_request(retry=is_retry)
                return cancelled_result(
                    attempts=attempts,
                    request_ids=request_ids,
                    cache_key=cache_key,
                )

            request_id = uuid.uuid4().hex
            request_ids.append(request_id)
            attempt_number_started = attempt_number
            attempts = attempt_number_started
            started = clock_fn()
            response = None
            error: ProviderError | None = None
            try:
                response = client.send_request(prepared.body, request_id=request_id)
            except ProviderError as exc:
                error = exc
            except Exception as exc:  # noqa: BLE001 - never leak raw exception content
                error = ProviderError(
                    f"Unexpected provider client error ({type(exc).__name__}).",
                    code="client_error",
                    retryable=False,
                )
            elapsed = _duration_ms(started, clock_fn())

            if error is None and response is not None:
                record = ProviderCallRecord(
                    request_id=request_id,
                    window_index=spec.index,
                    window_id=spec.window_id,
                    attempt=attempt_number_started,
                    phase=phase,
                    status_code=response.status_code,
                    outcome="success",
                    error_code=None,
                    retryable=False,
                    duration_ms=elapsed,
                    input_tokens=response.input_tokens,
                    usage_available=response.usage_available,
                    retry_after_s=None,
                )
                tracker.add_call(
                    record,
                    response_success=True,
                    input_tokens=response.input_tokens if response.usage_available else None,
                )
                if cancel_ev.is_set():
                    return cancelled_result(
                        attempts=attempts,
                        request_ids=request_ids,
                        cache_key=cache_key,
                    )
                observations = _observations_from_answers(
                    prepared,
                    response.answers,
                    hash_by_number,
                    spec.window_id,
                    run_id=resolved_run_id,
                    request_id=request_id,
                )
                if cache is not None and cache_key is not None:
                    cached_payload = CachedWindowResponse(
                        answers={
                            key: CachedAnswer(
                                probability=answer.probability,
                                confidence=answer.confidence,
                                probability_error=answer.probability_error,
                                confidence_error=answer.confidence_error,
                            )
                            for key, answer in response.answers.items()
                        },
                        input_tokens=response.input_tokens,
                        usage_available=response.usage_available,
                    )
                    if cancel_ev.is_set():
                        return cancelled_result(
                            attempts=attempts,
                            request_ids=request_ids,
                            cache_key=cache_key,
                        )
                    try:
                        with cache_lock:
                            cache.put(cache_key, cached_payload)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "cache put failed for %s (%s)", spec.window_id, type(exc).__name__
                        )
                    if cancel_ev.is_set():
                        return cancelled_result(
                            attempts=attempts,
                            request_ids=request_ids,
                            cache_key=cache_key,
                        )
                return WindowResult(
                    window_id=spec.window_id,
                    index=spec.index,
                    start_ms=spec.start_ms,
                    end_ms=spec.end_ms,
                    status="complete",
                    cache_hit=False,
                    attempts=attempts,
                    observations=observations,
                    request_ids=request_ids,
                    frame_labels=labels,
                    frame_hashes=frame_hashes_tuple,
                    cache_key=cache_key,
                )

            assert error is not None
            record = ProviderCallRecord(
                request_id=request_id,
                window_index=spec.index,
                window_id=spec.window_id,
                attempt=attempt_number_started,
                phase=phase,
                status_code=error.status_code,
                outcome=_record_outcome(error),
                error_code=error.code,
                retryable=error.retryable,
                duration_ms=elapsed,
                input_tokens=None,
                usage_available=False,
                retry_after_s=error.retry_after_seconds,
            )
            tracker.add_call(record, response_success=False, input_tokens=None)
            last_error = error
            if isinstance(error, AuthError):
                with auth_lock:
                    if auth_state["message"] is None:
                        auth_state["message"] = error.message
                auth_abort_event.set()
                return fail(
                    error.code,
                    error.message,
                    attempts=attempts,
                    request_ids=request_ids,
                    cache_key=cache_key,
                    frame_hashes=frame_hashes_tuple,
                )
            if error.retryable and attempt_number <= backoff.max_retries:
                delay = backoff.compute_delay(attempt_number, error.retry_after_seconds)
                if not _sleep_for_retry(delay, sleeper, cancel_ev):
                    return cancelled_result(
                        attempts=attempts,
                        request_ids=request_ids,
                        cache_key=cache_key,
                    )
                attempt_number += 1
                continue
            return fail(
                error.code,
                error.message,
                attempts=attempts,
                request_ids=request_ids,
                cache_key=cache_key,
                frame_hashes=frame_hashes_tuple,
            )

    results_by_index: dict[int, WindowResult] = {}
    pending: deque[int] = deque(range(total))
    active: dict[concurrent.futures.Future[WindowResult], int] = {}
    cancel_handled = False
    paused_announced = False

    def emit_progress(stage: str, window: WindowResult | None = None) -> None:
        snap = tracker.snapshot()
        event = ProgressEvent(
            stage=stage,
            processed_windows=snap.processed_windows,
            total_windows=total,
            remaining_windows=snap.remaining_windows,
            usage=snap,
            window=window,
        )
        _safe_callback(on_progress, event, "progress")

    def record_result(result: WindowResult) -> None:
        results_by_index[result.index] = result
        tracker.note_window(result)
        stage = "paused" if pause_ev.is_set() and not cancel_ev.is_set() else "scoring"
        emit_progress(stage, result)
        if on_usage is not None:
            tracker.notify_usage()

    def synthetic_result(spec: WindowSpec, status: str, code: str, message: str) -> WindowResult:
        return WindowResult(
            window_id=spec.window_id,
            index=spec.index,
            start_ms=spec.start_ms,
            end_ms=spec.end_ms,
            status=status,  # type: ignore[arg-type]
            error_code=code,
            error=message,
            frame_labels=_labels_for(spec),
        )

    if total == 0:
        emit_progress("done")
        usage_snapshot = tracker.snapshot()
        if on_usage is not None:
            tracker.notify_usage()
        return ScoringResult(
            run_id=resolved_run_id,
            status="complete",
            windows=[],
            observations=[],
            provider_calls=[],
            usage=usage_snapshot,
            partial=False,
        )

    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=effective_concurrency,
        thread_name_prefix="takefork-score",
    )
    try:
        emit_progress("scoring")
        while pending or active:
            if cancel_ev.is_set() and not cancel_handled:
                cancel_handled = True
                while pending:
                    idx = pending.popleft()
                    record_result(
                        synthetic_result(
                            specs[idx],
                            "cancelled",
                            "cancelled",
                            "Analysis was cancelled before this window was scored.",
                        )
                    )
            elif not cancel_handled:
                if pause_ev.is_set():
                    if not paused_announced:
                        paused_announced = True
                        emit_progress("paused")
                else:
                    if paused_announced:
                        paused_announced = False
                        emit_progress("scoring")
                    if auth_abort_event.is_set():
                        while pending:
                            idx = pending.popleft()
                            record_result(
                                synthetic_result(
                                    specs[idx],
                                    "unscanned",
                                    "auth_error",
                                    "Not attempted: Gemini key/access error stopped the queue.",
                                )
                            )
                    elif not active_budget.can_acquire(phase=phase):
                        while pending:
                            idx = pending.popleft()
                            record_result(
                                synthetic_result(
                                    specs[idx],
                                    "unscanned",
                                    "budget_exhausted",
                                    "Request budget exhausted before this window was scored.",
                                )
                            )
                    else:
                        while (
                            pending
                            and len(active) < effective_concurrency
                            and not cancel_ev.is_set()
                            and not auth_abort_event.is_set()
                        ):
                            if not active_budget.can_acquire(phase=phase):
                                break
                            idx = pending.popleft()
                            future = executor.submit(_worker, specs[idx])
                            active[future] = idx

            if active:
                done, _ = concurrent.futures.wait(
                    list(active.keys()),
                    timeout=poll_interval_s,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for future in done:
                    idx = active.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:  # noqa: BLE001 - defensive, sanitized
                        logger.error(
                            "worker crashed for window %s (%s)",
                            specs[idx].window_id,
                            type(exc).__name__,
                        )
                        result = synthetic_result(
                            specs[idx],
                            "failed",
                            "internal_error",
                            "Scoring worker failed unexpectedly.",
                        )
                    record_result(result)
            elif pending:
                if cancel_ev.is_set():
                    continue
                if pause_ev.is_set():
                    _wait_poll(poll_interval_s, cancel_ev)
                else:
                    continue
    finally:
        executor.shutdown(wait=True, cancel_futures=True)

    for spec in specs:
        if spec.index not in results_by_index:
            results_by_index[spec.index] = synthetic_result(
                spec,
                "failed",
                "internal_error",
                "Window produced no result.",
            )
    final_windows = [results_by_index[spec.index] for spec in specs]
    for window in final_windows:
        tracker.note_window(window)

    ok_windows = [w for w in final_windows if w.ok]
    failed_indices = [w.index for w in final_windows if w.status == "failed"]
    unscanned_indices = [w.index for w in final_windows if w.status == "unscanned"]
    cancelled_indices = [w.index for w in final_windows if w.status == "cancelled"]
    any_cancelled = bool(cancelled_indices) or cancel_handled
    auth_message = auth_state["message"]
    has_auth_failure = any(w.error_code == "auth_error" for w in final_windows)

    error_code: str | None = None
    error_message: str | None = None
    if any_cancelled:
        status: Literal["complete", "partial", "failed", "cancelled"] = "cancelled"
        error_code = "cancelled"
        error_message = (
            "Analysis was cancelled; completed windows are partial results and remaining "
            "windows were not scored."
        )
    elif auth_message is not None or has_auth_failure:
        status = "failed"
        error_code = "auth_error"
        error_message = auth_message or (
            "Gemini rejected the API key or access (HTTP 401/403). Check GEMINI_API_KEY or the "
            "session key and retry."
        )
    elif not any(not w.ok for w in final_windows):
        status = "complete"
    else:
        incomplete = [w for w in final_windows if not w.ok]
        first = incomplete[0]
        if ok_windows:
            status = "partial"
            error_code = _safe_error_code(first.error_code, "partial")
            error_message = (
                f"Partial results: {len(ok_windows)} of {total} windows scored, "
                f"{len(failed_indices)} failed, {len(unscanned_indices)} unscanned."
            )
        else:
            status = "failed"
            error_code = _safe_error_code(first.error_code, "failed")
            error_message = first.error or "No windows were scored."

    observations: list[Observation] = []
    for window in ok_windows:
        observations.extend(window.observations)
    provider_calls = tracker.records
    failed_spans = _merge_spans(
        (w.start_ms, w.end_ms) for w in final_windows if w.status == "failed"
    )
    unscanned_spans = _merge_spans(
        (w.start_ms, w.end_ms) for w in final_windows if w.status == "unscanned"
    )
    cancelled_spans = _merge_spans(
        (w.start_ms, w.end_ms) for w in final_windows if w.status == "cancelled"
    )
    usage_snapshot = tracker.snapshot()
    partial = status in ("partial", "cancelled") or (
        status == "failed" and bool(ok_windows)
    )
    scoring_result = ScoringResult(
        run_id=resolved_run_id,
        status=status,
        windows=final_windows,
        observations=observations,
        provider_calls=provider_calls,
        usage=usage_snapshot,
        error_code=error_code,
        error=error_message,
        failed_window_indices=failed_indices,
        unscanned_window_indices=unscanned_indices,
        cancelled_window_indices=cancelled_indices,
        failed_spans=failed_spans,
        unscanned_spans=unscanned_spans,
        cancelled_spans=cancelled_spans,
        partial=partial,
    )
    final_stage = {
        "complete": "done",
        "partial": "partial",
        "failed": "failed",
        "cancelled": "cancelled",
    }[status]
    final_event = ProgressEvent(
        stage=final_stage,
        processed_windows=usage_snapshot.processed_windows,
        total_windows=total,
        remaining_windows=usage_snapshot.remaining_windows,
        usage=usage_snapshot,
        window=None,
        error_code=error_code,
        error=error_message,
    )
    _safe_callback(on_progress, final_event, "progress")
    if on_usage is not None:
        tracker.notify_usage()
    return scoring_result


def run_scoring(
    windows: Sequence[Any],
    detectors: Sequence[DetectorDef],
    **kwargs: Any,
) -> ScoringResult:
    """Alias for ``score_windows`` with an identical signature."""
    return score_windows(windows, detectors, **kwargs)


__all__ = [
    "FrameProvider",
    "ProgressEvent",
    "ProviderCallRecord",
    "ScoringResult",
    "UsageSnapshot",
    "WindowFrame",
    "WindowResult",
    "WindowSpec",
    "coerce_windows",
    "make_frame_provider",
    "run_scoring",
    "score_windows",
]
