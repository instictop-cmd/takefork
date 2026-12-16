"""Deterministic cache keys for local provider-response caching.

PRD §4.5: cache by exact ordered media/frame hashes and labels, model,
resolution, task, success cue, question definitions and preprocessing version.
Changing any of these invalidates the key; threshold/query changes do not (they
recompute locally). Keys are SHA-256 over canonical sorted JSON.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from takefork.store.util import jsonable


def build_cache_key(kind: str, payload: Any) -> str:
    """Return a stable SHA-256 key over ``kind`` and a canonical JSON payload."""
    encoded = json.dumps(
        {"kind": str(kind), "payload": jsonable(payload)},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def observation_cache_key(
    *,
    frame_hashes: Sequence[str],
    labels: Sequence[str] | None = None,
    model: str = "",
    resolution: str = "",
    task: str = "",
    success_cue: str = "",
    questions: Any = None,
    question_defs: Any = None,
    preprocessing_version: str = "",
    detector_hash: str = "",
    adapter_version: str = "",
    extra: Mapping[str, Any] | None = None,
) -> str:
    """Cache key for one provider decision request.

    ``frame_hashes`` is the exact ordered list of content hashes; ``labels`` is
    the exact ordered list of frame labels (e.g. ``F2 at 10250 ms``). Ordered
    inputs are preserved, never sorted. Question definitions may be passed as a
    list of mappings/models, a mapping, or YAML text via ``questions`` /
    ``question_defs``.
    """
    qdefs = question_defs if question_defs is not None else questions
    payload = {
        "frame_hashes": list(frame_hashes),
        "labels": list(labels) if labels is not None else [],
        "model": model,
        "resolution": resolution,
        "task": task,
        "success_cue": success_cue,
        "question_defs": jsonable(qdefs),
        "preprocessing_version": preprocessing_version,
        "detector_hash": detector_hash,
        "adapter_version": adapter_version,
        "extra": jsonable(dict(extra)) if extra else {},
    }
    return build_cache_key("provider_observations", payload)


__all__ = ["build_cache_key", "observation_cache_key"]
