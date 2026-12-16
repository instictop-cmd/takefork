"""Portable manifest construction from a reviewed project.

The manifest mirrors PRD section 4.5: stable identifiers, relative output
filenames only, no raw frames, task text, absolute paths or secrets.  It is
deterministic for a given ``ReviewState`` and canonical output ordering.

Output filenames come from each ``OutputSpec.filename`` (the canonical sample
uses ``demo.mp4`` and ``evidence/attempt-a.mp4``); multiple evidence clips are
therefore never collapsed into a single guessed name.  Filenames are
validated as safe relative POSIX paths: absolute paths, drive prefixes,
backslashes, control characters, empty segments and ``..`` traversal are
rejected with :class:`UnsafeOutputPathError`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from takefork.core.models import (
    ManifestAttempt,
    ManifestOutput,
    ManifestPair,
    OutputSpec,
    PortableManifest,
    ReviewState,
)

from .errors import InvalidMediaRequestError, UnsafeOutputPathError

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_ATTEMPT_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def default_output_filename(kind: str, attempt_id: str) -> str:
    """Canonical relative filename when an ``OutputSpec`` gives none."""
    if kind == "demo":
        return "demo.mp4"
    safe_id = _SAFE_ATTEMPT_ID_RE.sub("-", str(attempt_id)).strip(".-") or "unknown"
    return f"evidence/attempt-{safe_id}.mp4"


def validate_output_relpath(filename: Any, *, allow_empty: bool = False) -> str:
    """Validate and return a safe relative output path (POSIX separators).

    Rejects non-strings, NUL/control characters, backslashes, absolute paths,
    Windows drive prefixes, empty / ``.`` / ``..`` segments and paths that
    resolve outside the export root.  Characters such as ``|``, ``[`` and
    ``]`` are valid filename characters and are escaped by the report layer.
    """
    if not isinstance(filename, str):
        raise UnsafeOutputPathError("An output filename must be a string.")
    if not filename.strip():
        if allow_empty:
            return ""
        raise UnsafeOutputPathError("An output filename must not be empty.")
    if filename != filename.strip():
        raise UnsafeOutputPathError("An output filename must not start or end with whitespace.")
    if _CONTROL_RE.search(filename):
        raise UnsafeOutputPathError("An output filename contains control characters.")
    if "\\" in filename:
        raise UnsafeOutputPathError("Output filenames must use relative POSIX '/' separators.")
    if filename.startswith("/") or _DRIVE_RE.match(filename):
        raise UnsafeOutputPathError("Output filenames must be relative paths.")
    parts = filename.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise UnsafeOutputPathError(
                "Output filenames must not contain empty, '.' or '..' segments."
            )
        if part != part.strip() or part.endswith("."):
            raise UnsafeOutputPathError(
                "Output filename segments must not end with dots or spaces."
            )
        if len(part) > 200:
            raise UnsafeOutputPathError("An output filename segment is too long.")
    return "/".join(parts)


def _resolve_output_name(spec: OutputSpec, kind: str) -> str:
    raw = spec.filename
    fallback = default_output_filename(spec.kind, spec.attempt_id)
    if not isinstance(raw, str) or not raw.strip():
        raw = fallback
    return validate_output_relpath(raw)


def _output_specs(review: ReviewState) -> list[tuple[OutputSpec, str]]:
    specs: list[tuple[OutputSpec, str]] = []
    if review.demo is not None and review.demo.enabled:
        specs.append((review.demo, "demo"))
    for spec in review.evidence:
        if spec.enabled:
            specs.append((spec, "evidence"))
    return specs


def _manifest_output_from_spec(spec: OutputSpec, kind: str) -> ManifestOutput:
    filename = _resolve_output_name(spec, kind)
    if spec.end_ms <= spec.start_ms or spec.start_ms < 0:
        raise InvalidMediaRequestError(
            f"The output range for '{filename}' is invalid: end_ms must be greater than start_ms."
        )
    return ManifestOutput(
        file=filename,
        source=spec.attempt_id,
        range_ms=[int(spec.start_ms), int(spec.end_ms)],
    )


def _manifest_output_from_any(item: Any) -> ManifestOutput | None:
    """Coerce a CLI/context output mapping or OutputSpec into ManifestOutput."""
    if isinstance(item, ManifestOutput):
        return ManifestOutput(
            file=validate_output_relpath(item.file),
            source=item.source,
            range_ms=[int(item.range_ms[0]), int(item.range_ms[1])],
        )
    if isinstance(item, OutputSpec):
        return _manifest_output_from_spec(item, item.kind)
    if isinstance(item, Mapping):
        kind = str(item.get("kind") or "")
        if kind and kind not in ("demo", "evidence"):
            return None
        raw_file = item.get("file", item.get("filename"))
        attempt_id = item.get("source", item.get("attempt_id"))
        range_ms = item.get("range_ms")
        if range_ms is None and "start_ms" in item and "end_ms" in item:
            range_ms = [item.get("start_ms"), item.get("end_ms")]
        if raw_file is None or attempt_id is None or range_ms is None:
            raise InvalidMediaRequestError(
                "Each exported output needs file, source/attempt_id and range_ms."
            )
        try:
            start, end = int(range_ms[0]), int(range_ms[1])
            source = str(attempt_id)
            filename = validate_output_relpath(str(raw_file))
        except (TypeError, ValueError, IndexError) as exc:
            raise InvalidMediaRequestError("An exported output entry is malformed.") from exc
        if end <= start or start < 0:
            raise InvalidMediaRequestError(
                f"The output range for '{filename}' is invalid: end_ms must be greater than start_ms."
            )
        return ManifestOutput(file=filename, source=source, range_ms=[start, end])
    # Generic object with attributes.
    if hasattr(item, "file") and hasattr(item, "source"):
        return _manifest_output_from_any(
            {
                "file": item.file,
                "source": item.source,
                "range_ms": getattr(item, "range_ms", None),
            }
        )
    raise InvalidMediaRequestError("Unsupported output entry for the portable manifest.")


def _select_pair(review: ReviewState):
    if review.recommended_pair_id is not None:
        for pair in review.pairs:
            if pair.id == review.recommended_pair_id:
                return pair
    if review.pairs:
        return review.pairs[0]
    return None


def _manifest_duration(review: ReviewState) -> int:
    project_duration = int(review.project.duration_ms or 0)
    if project_duration > 0:
        return project_duration
    candidates = [0]
    candidates.extend(int(attempt.end_ms) for attempt in review.attempts)
    candidates.extend(int(spec.end_ms) for spec, _ in _output_specs(review))
    candidates.extend(int(span.end_ms) for span in review.included_spans)
    duration = max(candidates)
    if duration <= 0:
        raise InvalidMediaRequestError("The review has no positive recording duration.")
    return duration


def manifest_from_review(
    review: ReviewState,
    *,
    outputs: Sequence[Any] | None = None,
) -> PortableManifest:
    """Build the deterministic portable manifest for ``review``.

    Parameters
    ----------
    review:
        Effective reviewed state (baseline plus edits).
    outputs:
        Optional sequence of exported outputs (``OutputSpec``, ``ManifestOutput``
        or mappings with ``file``/``filename``, ``source``/``attempt_id`` and
        ``range_ms`` or ``start_ms``/``end_ms``) used by the CLI to describe
        exactly what was exported.  When omitted (``None``), outputs come from
        ``review.demo`` followed by ``review.evidence`` (enabled entries only).
        An explicit list — including an empty list for a report/manifest-only
        export — replaces the review's outputs verbatim.

    The result uses ``review.origin``, the project duration, attempts in their
    stored order, the recommended pair (falling back to the first pair when
    none is recommended), and canonical output ordering: demo first, then
    evidence in review order.
    """
    if not isinstance(review, ReviewState):
        raise InvalidMediaRequestError("review must be a ReviewState.")

    attempts = [
        ManifestAttempt(
            id=attempt.id,
            start_ms=attempt.start_ms,
            end_ms=attempt.end_ms,
            anchor_ms=attempt.anchor_ms,
            outcome_ms=attempt.outcome_ms,
            outcome=attempt.outcome,
        )
        for attempt in review.attempts
    ]

    pair_model: ManifestPair | None = None
    pair = _select_pair(review)
    if pair is not None:
        pair_model = ManifestPair(left=pair.left, right=pair.right, offset_ms=pair.offset_ms)

    manifest_outputs: list[ManifestOutput] = []
    if outputs is not None:
        for item in outputs:
            converted = _manifest_output_from_any(item)
            if converted is not None:
                manifest_outputs.append(converted)
    else:
        for spec, kind in _output_specs(review):
            manifest_outputs.append(_manifest_output_from_spec(spec, kind))

    return PortableManifest(
        schema_version=1,
        origin=review.origin,
        duration_ms=_manifest_duration(review),
        attempts=attempts,
        pair=pair_model,
        outputs=manifest_outputs,
    )


def manifest_to_json(manifest: PortableManifest) -> str:
    """Serialize a manifest deterministically (stable field order, 2-space indent)."""
    import json

    payload = manifest.model_dump(mode="json")
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


# Aliases discovered by CLI integration helpers.
build_manifest = manifest_from_review
build_portable_manifest = manifest_from_review
portable_manifest = manifest_from_review


__all__ = [
    "default_output_filename",
    "validate_output_relpath",
    "manifest_from_review",
    "manifest_to_json",
    "build_manifest",
    "build_portable_manifest",
    "portable_manifest",
]
