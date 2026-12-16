"""Reader for the canonical, hand-labeled sample observations.

This module is deliberately isolated from the live Gemini client and
pipeline.  Live modules never import it and never fall back to fixture data
when a key is missing or a request fails.  Only an explicit offline sample
replay may call ``load_fixture_observations``.

Public API
----------
``FixtureError(ValueError)``
``FixtureRun`` (frozen dataclass: ``run_id``, ``origin``, ``model``,
``adapter_version``, ``created_at``, ``task``, ``success_cue``,
``duration_ms``, ``fixture_version``, ``metadata``, ``observations``)
``load_fixture_observations(sample_dir, *, filename="fixture_observations.json")
    -> FixtureRun``

Expected shape (tolerant of flat or ``run``-nested metadata and of ISO/date/
epoch timestamps)::

    {
      "schema_version": 1,
      "origin": "sample_hand_labeled",
      "run_id": "sample-fixture-v1",
      "model": "hand_labeled",
      "created_at": "2026-12-16T00:00:00Z",
      "observations": [
        {"id": "obs-1", "run_id": "sample-fixture-v1", "pts_ms": 10000,
         "question_id": "error", "probability": 1.0, "confidence": 1.0,
         "origin": "sample_hand_labeled"}
      ]
    }

Also accepted: ``{"run": {"id": ..., "origin": ..., "date": ...},
"observations": [...]}``; per-observation ``origin``/``run_id`` may be
omitted and are filled from validated run metadata.  Observations are
validated with the shared ``Observation`` model, IDs must be non-empty and
unique, and any origin other than ``sample_hand_labeled`` is rejected.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from takefork.core.models import Observation, Origin

FIXTURE_FILENAME = "fixture_observations.json"
MAX_FIXTURE_BYTES = 16 * 1024 * 1024


class FixtureError(ValueError):
    """Raised when the sample fixture is missing or invalid."""


@dataclass(frozen=True)
class FixtureRun:
    run_id: str
    origin: Origin
    model: str | None
    adapter_version: str | None
    created_at: str | None
    task: str | None
    success_cue: str | None
    duration_ms: int | None
    fixture_version: int | None
    metadata: dict[str, Any]
    observations: list[Observation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "origin": self.origin.value,
            "model": self.model,
            "adapter_version": self.adapter_version,
            "created_at": self.created_at,
            "task": self.task,
            "success_cue": self.success_cue,
            "duration_ms": self.duration_ms,
            "fixture_version": self.fixture_version,
            "metadata": dict(self.metadata),
            "observations": [
                obs.model_dump(mode="json") for obs in self.observations
            ],
        }


def _normalize_date(value: Any) -> str | None:
    """Best-effort, non-failing normalization of a date-like field."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if abs(seconds) >= 1e11:  # milliseconds since epoch
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            return str(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return text
    return str(value)


def _first_present(mappings: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> Any:
    for mapping in mappings:
        for key in keys:
            if key in mapping and mapping[key] is not None:
                return mapping[key]
    return None


def _extract_observations(raw: Mapping[str, Any]) -> list[Any]:
    for key in ("observations", "fixture_observations", "items"):
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            return value
        if isinstance(value, Mapping):
            items: list[Any] = []
            for obs_id, entry in value.items():
                if isinstance(entry, Mapping):
                    copied = dict(entry)
                    copied.setdefault("id", obs_id)
                    items.append(copied)
                else:
                    items.append(entry)
            return items
        raise FixtureError(f"fixture field '{key}' must be a list or mapping")
    raise FixtureError("fixture is missing an 'observations' list")


def _parse_observation(
    entry: Any,
    *,
    position: int,
    run_id: str,
    seen_ids: set[str],
) -> Observation:
    if not isinstance(entry, Mapping):
        raise FixtureError(f"observation at position {position} must be an object")
    raw_origin = entry.get("origin")
    if (
        raw_origin is not None
        and str(raw_origin) != Origin.SAMPLE_HAND_LABELED.value
        and raw_origin != Origin.SAMPLE_HAND_LABELED
    ):
        raise FixtureError(
            f"observation at position {position} has origin {raw_origin!r}; "
            f"fixture origin must be {Origin.SAMPLE_HAND_LABELED.value!r}"
        )
    obs_id = entry.get("id")
    if not isinstance(obs_id, str) or not obs_id.strip():
        raise FixtureError(f"observation at position {position} must have a non-empty string id")
    if obs_id in seen_ids:
        raise FixtureError(f"duplicate observation id {obs_id!r}")
    seen_ids.add(obs_id)
    entry_run_id = entry.get("run_id")
    if entry_run_id is not None and str(entry_run_id) != run_id:
        raise FixtureError(
            f"observation {obs_id!r} run_id does not match fixture run_id {run_id!r}"
        )
    question_id = entry.get("question_id")
    if not isinstance(question_id, str) or not question_id.strip():
        raise FixtureError(f"observation {obs_id!r} must have a non-empty question_id")
    pts_ms = entry.get("pts_ms")
    if isinstance(pts_ms, bool) or not isinstance(pts_ms, int):
        raise FixtureError(f"observation {obs_id!r} pts_ms must be an integer")
    for field_name in ("probability", "confidence"):
        value = entry.get(field_name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise FixtureError(
                f"observation {obs_id!r} {field_name} must be a number or null"
            )
        if not math.isfinite(float(value)):
            raise FixtureError(f"observation {obs_id!r} {field_name} must be finite")
    cleaned = dict(entry)
    cleaned["id"] = obs_id
    cleaned["run_id"] = run_id
    cleaned["origin"] = Origin.SAMPLE_HAND_LABELED
    try:
        return Observation.model_validate(cleaned)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ())) or "observation"
        raise FixtureError(
            f"observation {obs_id!r} is invalid at {location}: {first.get('msg', 'validation failed')}"
        ) from None


def load_fixture_observations(
    sample_dir: str | Path,
    *,
    filename: str = FIXTURE_FILENAME,
) -> FixtureRun:
    """Load and validate hand-labeled fixture observations from ``sample_dir``.

    Missing files are an error; there is no synthetic fallback and no
    provider call.  Dates are normalized on a best-effort basis and never
    cause validation failure by themselves.
    """
    candidate = Path(sample_dir)
    if candidate.is_file():
        path = candidate
        display_name = candidate.name
    else:
        path = candidate / filename
        display_name = filename
    if not path.is_file():
        raise FixtureError(f"{display_name} was not found in the sample directory")
    try:
        stat = path.stat()
    except OSError:
        raise FixtureError(f"{display_name} could not be read") from None
    if stat.st_size > MAX_FIXTURE_BYTES:
        raise FixtureError(f"{display_name} is larger than {MAX_FIXTURE_BYTES // (1024 * 1024)} MiB")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise FixtureError(f"{display_name} must be readable UTF-8 JSON") from None
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError:
        raise FixtureError(f"{display_name} is not valid JSON") from None
    if not isinstance(raw, Mapping):
        raise FixtureError(f"{display_name} must contain a JSON object")

    run_value = raw.get("run")
    metadata_value = raw.get("metadata")
    if isinstance(run_value, Mapping):
        run_dict: Mapping[str, Any] = run_value
    elif isinstance(run_value, str) and run_value.strip():
        run_dict = {"run_id": run_value}
    elif run_value is None:
        run_dict = {}
    else:
        raise FixtureError("fixture 'run' must be an object or run id string")
    meta_dict: Mapping[str, Any] = metadata_value if isinstance(metadata_value, Mapping) else {}

    layering = (run_dict, meta_dict, raw)
    origin_values = [
        mapping.get("origin")
        for mapping in layering
        if mapping.get("origin") is not None
    ]
    if not origin_values:
        raise FixtureError(
            f"fixture is missing origin; expected {Origin.SAMPLE_HAND_LABELED.value!r}"
        )
    for origin_value in origin_values:
        if origin_value != Origin.SAMPLE_HAND_LABELED and str(origin_value) != Origin.SAMPLE_HAND_LABELED.value:
            raise FixtureError(
                f"fixture origin must be {Origin.SAMPLE_HAND_LABELED.value!r}, got {origin_value!r}"
            )

    run_id_value = _first_present(layering, ("run_id", "id"))
    if not isinstance(run_id_value, str) or not run_id_value.strip():
        raise FixtureError("fixture is missing a non-empty string run_id")
    run_id = run_id_value.strip()

    raw_observations = _extract_observations(raw)
    seen_ids: set[str] = set()
    observations: list[Observation] = []
    for position, entry in enumerate(raw_observations):
        observations.append(
            _parse_observation(entry, position=position, run_id=run_id, seen_ids=seen_ids)
        )

    model_value = _first_present(layering, ("model", "model_id"))
    adapter_value = _first_present(layering, ("adapter_version",))
    task_value = _first_present(layering, ("task",))
    cue_value = _first_present(layering, ("success_cue", "cue"))
    created_value = _first_present(layering, ("created_at", "created", "date", "generated_at"))
    duration_value = _first_present(layering, ("duration_ms",))
    if duration_value is not None and (
        isinstance(duration_value, bool)
        or not isinstance(duration_value, int)
        or duration_value < 0
    ):
        raise FixtureError("fixture duration_ms must be a non-negative integer")
    version_value = _first_present(layering, ("schema_version", "fixture_version", "version"))
    if version_value is not None and (
        isinstance(version_value, bool) or not isinstance(version_value, int)
    ):
        version_value = None

    metadata: dict[str, Any] = {}
    for key, value in raw.items():
        if key in ("observations", "fixture_observations", "items"):
            continue
        metadata[key] = value
    for key, value in meta_dict.items():
        metadata.setdefault(key, value)
    for key, value in run_dict.items():
        metadata.setdefault(key, value)
    if "created_at" in metadata:
        metadata["created_at"] = _normalize_date(metadata.get("created_at"))
    if "date" in metadata:
        metadata["date"] = _normalize_date(metadata.get("date"))

    return FixtureRun(
        run_id=run_id,
        origin=Origin.SAMPLE_HAND_LABELED,
        model=str(model_value) if model_value is not None else None,
        adapter_version=str(adapter_value) if adapter_value is not None else None,
        created_at=_normalize_date(created_value),
        task=str(task_value) if task_value is not None else None,
        success_cue=str(cue_value) if cue_value is not None else None,
        duration_ms=duration_value,
        fixture_version=version_value,
        metadata=metadata,
        observations=observations,
    )


__all__ = [
    "FIXTURE_FILENAME",
    "FixtureError",
    "FixtureRun",
    "load_fixture_observations",
]
