"""Built-in detector pack and safe custom-detector YAML loading.

Detector packs are versioned independently of the sampler and outcome
policy. Built-in detectors drive attempt outcomes; custom detectors add
queryable scores and never override outcome logic in v0.1.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from takefork.core.models import (
    DEFAULT_DETECTOR_PACK_VERSION,
    CustomDetectorInput,
    DetectorDef,
)

MAX_DETECTOR_FILE_BYTES = 256 * 1024
MAX_CUSTOM_DETECTORS = 32


class DetectorConfigError(ValueError):
    """Raised when a custom detector file is invalid or unsafe."""


# question templates are rendered with the typed task and success cue.
# The Yes means / hard negative columns mirror the product contract.
_DEFAULT_SPECS: list[dict[str, str]] = [
    {
        "id": "task_start",
        "question": (
            "In the designated frame, is the initial actionable interface for this task "
            "visible: {task}? A similar unrelated form does not count."
        ),
        "yes_means": "The task's initial actionable UI is visible",
        "hard_negative": "A similar unrelated form",
    },
    {
        "id": "action",
        "question": (
            "In the designated frame, did a visible transition indicate the target action "
            "was attempted: {task}? Hovering over the control alone does not count."
        ),
        "yes_means": "A visible transition indicates the target action was attempted",
        "hard_negative": "Hovering over the button",
    },
    {
        "id": "waiting",
        "question": (
            "In the designated frame, is a pending indicator visibly related to this action: "
            "{task}? Decorative looping motion does not count."
        ),
        "yes_means": "A pending indicator relates to this action",
        "hard_negative": "Decorative looping motion",
    },
    {
        "id": "error",
        "question": (
            "In the designated frame, is there an explicit failure message associated with "
            "this task: {task}? Ignore red branding, hover states and old unrelated toasts."
        ),
        "yes_means": "An explicit failure is associated with this task",
        "hard_negative": "Red branding or an old unrelated toast",
    },
    {
        "id": "success",
        "question": (
            "In the designated frame, is this specified result visibly confirmed: "
            "{success_cue}? A filled input, pending state or tutorial describing success is "
            "insufficient."
        ),
        "yes_means": "The specified result is visibly confirmed",
        "hard_negative": "Filled input, pending state or a tutorial describing success",
    },
    {
        "id": "reset",
        "question": (
            "In the designated frame, does the sequence visibly return to the starting state? "
            "Scrolling within the same form does not count."
        ),
        "yes_means": "The sequence visibly returns to the starting state",
        "hard_negative": "Scrolling within the same form",
    },
    {
        "id": "clear",
        "question": (
            "In the designated frame, is the task-relevant result readable and unobstructed? "
            "A toast or another window covering the result means no."
        ),
        "yes_means": "Task-relevant UI is readable and unobstructed",
        "hard_negative": "A toast or another window covers the result",
    },
]

BUILTIN_DETECTOR_IDS: tuple[str, ...] = tuple(spec["id"] for spec in _DEFAULT_SPECS)


def get_default_detectors(
    task: str = "the recorded task",
    success_cue: str = "the specified success confirmation",
    threshold: float = 0.8,
) -> list[DetectorDef]:
    """Render the versioned default pack with contextual wording."""
    rendered_task = task.strip() or "the recorded task"
    rendered_cue = success_cue.strip() or "the specified success confirmation"
    detectors: list[DetectorDef] = []
    for spec in _DEFAULT_SPECS:
        question = spec["question"].format(task=rendered_task, success_cue=rendered_cue)
        detectors.append(
            DetectorDef(
                id=spec["id"],
                question=question,
                threshold=threshold,
                builtin=True,
                yes_means=spec["yes_means"],
                hard_negative=spec["hard_negative"],
            )
        )
    return detectors


def detector_pack_version() -> str:
    return DEFAULT_DETECTOR_PACK_VERSION


def detector_hash(detectors: list[DetectorDef]) -> str:
    """Stable hash over ordered detector definitions."""
    payload = [
        {
            "id": detector.id,
            "question": detector.question,
            "threshold": detector.threshold,
            "builtin": detector.builtin,
            "yes_means": detector.yes_means,
            "hard_negative": detector.hard_negative,
        }
        for detector in detectors
    ]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def custom_inputs_to_detectors(custom: list[CustomDetectorInput]) -> list[DetectorDef]:
    """Validate API-supplied custom detectors and convert to definitions."""
    seen: set[str] = set()
    if len(custom) > MAX_CUSTOM_DETECTORS:
        raise DetectorConfigError(f"at most {MAX_CUSTOM_DETECTORS} custom detectors are allowed")
    result: list[DetectorDef] = []
    for item in custom:
        if item.id in BUILTIN_DETECTOR_IDS:
            raise DetectorConfigError(
                f"custom detector '{item.id}' cannot override a built-in detector"
            )
        if item.id in seen:
            raise DetectorConfigError(f"duplicate detector id '{item.id}'")
        seen.add(item.id)
        result.append(
            DetectorDef(
                id=item.id,
                question=item.question.strip(),
                threshold=item.threshold,
                builtin=False,
            )
        )
    return result


class _StrictSafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects aliases and duplicate mapping keys."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise DetectorConfigError(
                f"YAML aliases are not allowed (line {event.start_mark.line + 1})"
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise DetectorConfigError("detector YAML mapping keys must be strings")
            if key in mapping:
                raise DetectorConfigError(f"duplicate YAML key '{key}'")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_custom_detectors(path: str | Path) -> list[DetectorDef]:
    """Load and validate a ``version: 1`` custom detector YAML file.

    Rejects oversized files, duplicate keys, aliases, unknown fields, duplicate
    or built-in IDs, non-numeric thresholds and unbounded text.
    """
    file_path = Path(path)
    try:
        stat = file_path.stat()
    except OSError as exc:
        raise DetectorConfigError(f"cannot read detector file: {exc.strerror or exc}") from exc
    if not file_path.is_file():
        raise DetectorConfigError("detector path is not a regular file")
    if stat.st_size > MAX_DETECTOR_FILE_BYTES:
        raise DetectorConfigError(
            f"detector file is larger than {MAX_DETECTOR_FILE_BYTES // 1024} KiB"
        )
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise DetectorConfigError("detector file must be readable UTF-8 text") from exc
    return parse_custom_detectors(raw_text)


def parse_custom_detectors(raw_text: str) -> list[DetectorDef]:
    """Parse custom detector YAML text with the safe strict loader."""
    if len(raw_text.encode("utf-8")) > MAX_DETECTOR_FILE_BYTES:
        raise DetectorConfigError(
            f"detector file is larger than {MAX_DETECTOR_FILE_BYTES // 1024} KiB"
        )
    try:
        data = yaml.load(raw_text, Loader=_StrictSafeLoader)  # noqa: S506 - safe loader
    except DetectorConfigError:
        raise
    except yaml.YAMLError as exc:
        raise DetectorConfigError(f"invalid YAML: {type(exc).__name__}") from exc

    if not isinstance(data, dict):
        raise DetectorConfigError("detector file must be a mapping")
    unknown_top = set(data) - {"version", "detectors"}
    if unknown_top:
        raise DetectorConfigError(f"unknown top-level fields: {sorted(unknown_top)}")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise DetectorConfigError("detector file must declare 'version: 1'")
    raw_detectors = data.get("detectors")
    if not isinstance(raw_detectors, dict) or not raw_detectors:
        raise DetectorConfigError("'detectors' must be a non-empty mapping of id to definition")
    if len(raw_detectors) > MAX_CUSTOM_DETECTORS:
        raise DetectorConfigError(f"at most {MAX_CUSTOM_DETECTORS} custom detectors are allowed")

    seen: set[str] = set()
    detectors: list[DetectorDef] = []
    for detector_id, definition in raw_detectors.items():
        if not isinstance(detector_id, str):
            raise DetectorConfigError("detector ids must be strings")
        if detector_id in BUILTIN_DETECTOR_IDS:
            raise DetectorConfigError(
                f"custom detector '{detector_id}' cannot override a built-in detector"
            )
        if detector_id in seen:
            raise DetectorConfigError(f"duplicate detector id '{detector_id}'")
        seen.add(detector_id)
        if not isinstance(definition, dict):
            raise DetectorConfigError(f"detector '{detector_id}' must be a mapping")
        unknown_fields = set(definition) - {"question", "threshold"}
        if unknown_fields:
            raise DetectorConfigError(
                f"detector '{detector_id}' has unknown fields: {sorted(unknown_fields)}"
            )
        threshold = definition.get("threshold", 0.8)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise DetectorConfigError(f"detector '{detector_id}' threshold must be a number")
        question = definition.get("question")
        if not isinstance(question, str):
            raise DetectorConfigError(f"detector '{detector_id}' question must be a string")
        try:
            detector = DetectorDef(
                id=detector_id,
                question=question.strip(),
                threshold=float(threshold),
                builtin=False,
            )
        except ValidationError as exc:
            first = exc.errors()[0]
            location = ".".join(str(part) for part in first.get("loc", ()) if part != "__root__")
            field_label = f" field '{location}'" if location else ""
            raise DetectorConfigError(
                f"detector '{detector_id}'{field_label} is invalid: "
                f"{first.get('msg', 'validation failed')}"
            ) from exc
        detectors.append(detector)
    return detectors


def merged_pack(
    custom: list[CustomDetectorInput] | list[DetectorDef] | None, task: str, cue: str
) -> list[DetectorDef]:
    """Return built-ins followed by validated custom detectors."""
    defaults = get_default_detectors(task=task, success_cue=cue)
    if not custom:
        return defaults
    converted: list[DetectorDef] = []
    if isinstance(custom[0], CustomDetectorInput):
        converted = custom_inputs_to_detectors(custom)  # type: ignore[arg-type]
    else:
        for item in custom:
            if not isinstance(item, DetectorDef):
                raise DetectorConfigError("unsupported custom detector")
            if item.builtin or item.id in BUILTIN_DETECTOR_IDS:
                raise DetectorConfigError(
                    f"detector '{item.id}' cannot override a built-in detector"
                )
            converted.append(item)
        ids = [item.id for item in converted]
        if len(ids) != len(set(ids)):
            raise DetectorConfigError("duplicate detector id")
    return defaults + converted
