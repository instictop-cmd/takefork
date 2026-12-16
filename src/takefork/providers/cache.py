"""Canonical window cache keys and a small in-memory response cache.

Cache identity (PRD §4.5) is the SHA-256 of canonical JSON over:

* the exact ordered frame hashes and frame labels (labels embed timestamps),
* model and image resolution,
* task text and success cue (exact strings),
* ordered question definitions (id, question, yes-means, hard negative,
  builtin flag; thresholds are excluded because they only affect local
  recomputation, not model output),
* preprocessing version, adapter version and prompt template version.

A change to any of those inputs produces a different key.  Only parsed,
sanitized probabilities/confidence/usage are stored; raw provider bodies, raw
frames, task text and credentials are never placed in cache values.  The task
text only influences the cache key hash.

Public API
----------
``make_window_cache_key(frames, *, model, resolution, task, success_cue (or
cue alias), detectors, preprocessing_version, adapter_version, prompt_version)
    -> str``
``FrameKey(pts_ms, label, frame_hash)``
``CachedAnswer``, ``CachedWindowResponse``
``ResponseCache`` (Protocol: ``get(key)`` / ``put(key, response)``)
``MemoryResponseCache()``
``coerce_cached_response(value) -> CachedWindowResponse | None``

``ResponseCache.get`` may return a ``CachedWindowResponse`` or a plain dict
(so a SQLite/JSON store can implement the protocol by deserializing JSON).
The pipeline normalizes dicts with ``coerce_cached_response`` and treats an
unreadable cache entry as a miss.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from takefork.core.models import (
    DEFAULT_ADAPTER_VERSION,
    GEMINI_MODEL,
    DetectorDef,
)

from .prompt import PROMPT_VERSION, label_for_frame

CACHE_SCHEMA_VERSION = 1
DEFAULT_PREPROCESSING_VERSION = "jpeg-high-v1"


@dataclass(frozen=True)
class FrameKey:
    """One ordered frame in a cache key."""

    pts_ms: int
    label: str
    frame_hash: str


@dataclass(frozen=True)
class CachedAnswer:
    """Sanitized per-question result retained in the cache."""

    probability: float | None = None
    confidence: float | None = None
    probability_error: str | None = None
    confidence_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "probability": self.probability,
            "confidence": self.confidence,
            "probability_error": self.probability_error,
            "confidence_error": self.confidence_error,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CachedAnswer:
        return cls(
            probability=_valid_probability_or_none(data.get("probability")),
            confidence=_valid_probability_or_none(data.get("confidence")),
            probability_error=_safe_label(data.get("probability_error")),
            confidence_error=_safe_label(data.get("confidence_error")),
        )


@dataclass(frozen=True)
class CachedWindowResponse:
    """Parsed provider response stored for a window (no raw content)."""

    answers: dict[str, CachedAnswer] = field(default_factory=dict)
    input_tokens: int | None = None
    usage_available: bool = False
    schema_version: int = CACHE_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "answers": {key: value.to_dict() for key, value in self.answers.items()},
            "input_tokens": self.input_tokens,
            "usage_available": self.usage_available,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CachedWindowResponse:
        raw_answers = data.get("answers")
        answers: dict[str, CachedAnswer] = {}
        if isinstance(raw_answers, Mapping):
            for key, value in raw_answers.items():
                if isinstance(key, str) and isinstance(value, Mapping):
                    answers[key] = CachedAnswer.from_dict(value)
                elif isinstance(key, str) and isinstance(value, CachedAnswer):
                    answers[key] = value
        raw_tokens = data.get("input_tokens")
        tokens: int | None = None
        if type(raw_tokens) is int and raw_tokens >= 0:
            tokens = raw_tokens
        usage_available = raw_tokens is not None and tokens is not None
        if "usage_available" in data and isinstance(data.get("usage_available"), bool):
            usage_available = data["usage_available"] and tokens is not None
        return cls(
            answers=answers,
            input_tokens=tokens,
            usage_available=usage_available,
            schema_version=CACHE_SCHEMA_VERSION,
        )

    def copy(self) -> CachedWindowResponse:
        return CachedWindowResponse(
            answers={key: copy.copy(value) for key, value in self.answers.items()},
            input_tokens=self.input_tokens,
            usage_available=self.usage_available,
            schema_version=self.schema_version,
        )


def _valid_probability_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    if not math.isfinite(result) or result < 0.0 or result > 1.0:
        return None
    return result


def _safe_label(value: Any) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 64 and value.isascii():
        return value
    return None


def coerce_cached_response(value: Any) -> CachedWindowResponse | None:
    """Normalize a cache value; return ``None`` when it is not usable."""
    if value is None:
        return None
    if isinstance(value, CachedWindowResponse):
        return value.copy()
    if isinstance(value, Mapping):
        try:
            return CachedWindowResponse.from_dict(value)
        except Exception:  # noqa: BLE001 - corrupt cache entry is a miss
            return None
    return None


@runtime_checkable
class ResponseCache(Protocol):
    """Storage protocol implemented by ``MemoryResponseCache`` and SQLite caches."""

    def get(self, key: str) -> CachedWindowResponse | Mapping[str, Any] | None:
        ...

    def put(self, key: str, response: CachedWindowResponse) -> None:
        ...


class MemoryResponseCache:
    """Thread-safe in-memory cache; copies values on get/put."""

    def __init__(self, initial: Mapping[str, CachedWindowResponse | Mapping[str, Any]] | None = None) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, CachedWindowResponse] = {}
        if initial:
            for key, value in initial.items():
                normalized = coerce_cached_response(value)
                if normalized is not None:
                    self._data[str(key)] = normalized

    def get(self, key: str) -> CachedWindowResponse | None:
        with self._lock:
            value = self._data.get(key)
            return value.copy() if value is not None else None

    def put(self, key: str, response: CachedWindowResponse) -> None:
        if not isinstance(key, str) or not key:
            raise ValueError("cache key must be a non-empty string")
        if isinstance(response, CachedWindowResponse):
            normalized = response.copy()
        else:
            normalized = coerce_cached_response(response)
            if normalized is None:
                raise ValueError("cache value must be a CachedWindowResponse or compatible mapping")
        with self._lock:
            self._data[key] = normalized

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return key in self._data

    @property
    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data)


def _normalize_frame_key(item: Any, position: int = 1) -> FrameKey:
    pts_ms: Any
    label: Any
    frame_hash: Any
    if isinstance(item, FrameKey):
        pts_ms, label, frame_hash = item.pts_ms, item.label, item.frame_hash
    elif isinstance(item, Mapping):
        pts_ms = item.get("pts_ms")
        label = item.get("label")
        if label is None and isinstance(pts_ms, int) and not isinstance(pts_ms, bool):
            label = label_for_frame(position, pts_ms)
        frame_hash = item.get("frame_hash")
    elif isinstance(item, (tuple, list)) and len(item) == 2:
        label, frame_hash = item
        pts_ms = None
    elif isinstance(item, (tuple, list)) and len(item) == 3:
        pts_ms, label, frame_hash = item
    elif hasattr(item, "frame_hash") and hasattr(item, "pts_ms"):
        # Tolerate FrameCandidate-like objects; derive the label sent by the
        # pipeline when the object does not carry one.
        pts_ms = getattr(item, "pts_ms", None)
        frame_hash = getattr(item, "frame_hash", None)
        label = getattr(item, "label", None)
        if label is None and isinstance(pts_ms, int) and not isinstance(pts_ms, bool):
            label = label_for_frame(position, pts_ms)
    else:
        raise ValueError(
            "each frame must be FrameKey, FrameCandidate-like, mapping with label/frame_hash, "
            "or (label, frame_hash) / (pts_ms, label, frame_hash)"
        )
    if pts_ms is not None and (isinstance(pts_ms, bool) or not isinstance(pts_ms, int) or pts_ms < 0):
        raise ValueError("frame pts_ms must be a non-negative integer or None")
    if not isinstance(label, str) or not label:
        raise ValueError("frame label must be a non-empty string")
    if not isinstance(frame_hash, str) or not frame_hash:
        raise ValueError("frame_hash must be a non-empty string")
    return FrameKey(
        pts_ms=pts_ms if pts_ms is not None else -1,
        label=label,
        frame_hash=frame_hash,
    )


def _normalize_detector(detector: DetectorDef | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(detector, DetectorDef):
        return {
            "id": detector.id,
            "question": detector.question,
            "yes_means": detector.yes_means,
            "hard_negative": detector.hard_negative,
            "builtin": detector.builtin,
        }
    if isinstance(detector, Mapping):
        return {
            "id": detector.get("id"),
            "question": detector.get("question"),
            "yes_means": detector.get("yes_means"),
            "hard_negative": detector.get("hard_negative"),
            "builtin": bool(detector.get("builtin", False)),
        }
    raise ValueError("detectors must be DetectorDef instances or mappings")


def make_window_cache_key(
    frames: Sequence[Any],
    *,
    model: str = GEMINI_MODEL,
    resolution: str = "high",
    task: str,
    success_cue: str | None = None,
    cue: str | None = None,
    detectors: Sequence[DetectorDef | Mapping[str, Any]],
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
    adapter_version: str = DEFAULT_ADAPTER_VERSION,
    prompt_version: str = PROMPT_VERSION,
) -> str:
    """Return a deterministic cache key for one provider window request.

    ``success_cue`` is the canonical parameter; ``cue`` is accepted as an
    alias.  Supplying both with different values raises ``ValueError``.
    """
    if success_cue is None and cue is None:
        raise ValueError("success_cue (or cue) is required")
    if success_cue is not None and cue is not None and success_cue != cue:
        raise ValueError("success_cue and cue disagree")
    resolved_cue = success_cue if success_cue is not None else cue
    if not isinstance(task, str) or not task:
        raise ValueError("task must be a non-empty string")
    if not isinstance(resolved_cue, str) or not resolved_cue:
        raise ValueError("success_cue must be a non-empty string")
    if not isinstance(model, str) or not model:
        raise ValueError("model must be a non-empty string")
    if not isinstance(resolution, str) or not resolution:
        raise ValueError("resolution must be a non-empty string")
    if not isinstance(preprocessing_version, str) or not preprocessing_version:
        raise ValueError("preprocessing_version must be a non-empty string")
    if not isinstance(adapter_version, str) or not adapter_version:
        raise ValueError("adapter_version must be a non-empty string")
    if not isinstance(prompt_version, str) or not prompt_version:
        raise ValueError("prompt_version must be a non-empty string")
    if not frames:
        raise ValueError("frames must not be empty")
    if not detectors:
        raise ValueError("detectors must not be empty")

    normalized_frames = [
        _normalize_frame_key(frame, position) for position, frame in enumerate(frames, start=1)
    ]
    payload = {
        "cache_schema_version": CACHE_SCHEMA_VERSION,
        "frames": [
            {"label": frame.label, "frame_hash": frame.frame_hash}
            for frame in normalized_frames
        ],
        "model": model,
        "resolution": resolution,
        "task": task,
        "success_cue": resolved_cue,
        "detectors": [_normalize_detector(detector) for detector in detectors],
        "preprocessing_version": preprocessing_version,
        "adapter_version": adapter_version,
        "prompt_version": prompt_version,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
