"""``takefork sample``: load the bundled offline sample project."""

from __future__ import annotations

import contextlib
import os

from takefork.cli import _backend, _io
from takefork.cli._errors import (
    EXIT_OK,
    EXIT_UNAVAILABLE,
    CliError,
    classify_service_error,
    clean_message,
)
from takefork.cli._validation import validate_project_id
from takefork.cli.durations import format_duration_short


def _get(obj, name, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def run_sample(project_id: str = "sample") -> int:
    project_id = validate_project_id(project_id, flag="--project")
    service = _backend.get_service()
    try:
        state = service.load_sample(project_id)
    except Exception as exc:
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = classify_service_error(exc, default_exit=EXIT_UNAVAILABLE)
        if converted is None:
            message = clean_message(str(exc)) or type(exc).__name__
            converted = CliError(
                f"Could not load the bundled sample: {message}", EXIT_UNAVAILABLE
            )
        raise converted from None

    state_project = _get(state, "project")
    actual_id = _get(state_project, "id") or project_id
    attempts = _get(state, "attempts") or []
    pairs = _get(state, "pairs") or []
    duration = _get(state_project, "duration_ms")
    if duration is None:
        duration = _get(state, "duration_ms")
    origin = _get(state, "origin") or _get(state_project, "origin")

    summary_bits = []
    if duration:
        with contextlib.suppress(TypeError, ValueError):
            summary_bits.append(f"duration {format_duration_short(int(duration))}")
    summary_bits.append(f"{len(attempts)} attempt(s)")
    summary_bits.append(f"{len(pairs)} pair(s)")
    if origin:
        origin_text = getattr(origin, "value", origin)
        summary_bits.append(f"origin {origin_text}")

    _io.out_line(
        f"Sample project '{actual_id}' is ready (offline replay; no API key or network needed)."
    )
    _io.out_line("  " + ", ".join(summary_bits))
    _io.out_line("Next steps:")
    _io.out_line(f"  takefork review {actual_id}")
    _io.out_line(
        f'  takefork query {actual_id} --where "error >= 0.85" --format json'
    )
    _io.out_line(
        f"  takefork export {actual_id} --demo --evidence --report --out ./takefork-output"
    )
    return EXIT_OK
