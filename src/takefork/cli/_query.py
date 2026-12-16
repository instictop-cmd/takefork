"""``takefork query``: offline queries over stored observations."""

from __future__ import annotations

import os
from typing import Any

from takefork.cli import _backend, _io
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    CliError,
    cli_error_from,
)
from takefork.cli.durations import (
    DurationError,
    format_range,
    format_timecode,
    parse_duration_ms,
)

_FORMATS = {"json", "table"}


def _format_score(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def render_query_table(data: dict[str, Any]) -> None:
    project_id = data.get("project_id", "")
    query = data.get("query", "")
    run_id = data.get("run_id")
    before_ms = data.get("before_ms", 0) or 0
    after_ms = data.get("after_ms", 0) or 0
    _io.out_line(f"Project: {project_id}")
    _io.out_line(f"Query: {query}")
    _io.out_line(f"Run: {run_id if run_id else 'latest'}")
    _io.out_line(f"Padding: before {before_ms} ms, after {after_ms} ms")

    matches = data.get("matches") or []
    _io.out_line(f"Matches: {len(matches)}")
    if matches:
        rows: list[tuple[str, str, str]] = []
        for match in matches:
            pts = match.get("pts_ms", 0)
            scores = match.get("scores") or {}
            score_text = (
                " ".join(f"{key}={_format_score(scores[key])}" for key in sorted(scores))
                or "-"
            )
            rows.append(
                (
                    format_timecode(int(pts)),
                    str(match.get("run_id") or run_id or "-"),
                    score_text,
                )
            )
        time_width = max(len("TIME"), *(len(row[0]) for row in rows))
        run_width = max(len("RUN"), *(len(row[1]) for row in rows))
        _io.out_line(f"{'TIME':<{time_width}}  {'RUN':<{run_width}}  SCORES")
        for time_text, run_text, scores_text in rows:
            _io.out_line(f"{time_text:<{time_width}}  {run_text:<{run_width}}  {scores_text}")
    else:
        _io.out_line("(no matches)")

    intervals = data.get("intervals") or []
    _io.out_line(f"Intervals: {len(intervals)}")
    if intervals:
        for interval in intervals:
            _io.out_line(f"  {format_range(interval)}")
    else:
        _io.out_line("  none")


def run_query(
    project_id: str,
    where: str,
    *,
    before: str = "0",
    after: str = "0",
    output_format: str = "table",
    run_id: str | None = None,
) -> int:
    project_id = (project_id or "").strip()
    if not project_id:
        raise CliError("PROJECT must not be empty.", EXIT_INVALID)
    if where is None or not str(where).strip():
        raise CliError("--where must not be empty.", EXIT_INVALID)
    where_expr = str(where).strip()

    try:
        before_ms = parse_duration_ms(before, field="--before")
    except DurationError as exc:
        raise CliError(str(exc), EXIT_INVALID) from None
    try:
        after_ms = parse_duration_ms(after, field="--after")
    except DurationError as exc:
        raise CliError(str(exc), EXIT_INVALID) from None

    fmt = (output_format or "").strip().lower()
    if fmt not in _FORMATS:
        raise CliError("--format must be 'json' or 'table'.", EXIT_INVALID)

    resolved_run_id: str | None = None
    if run_id is not None:
        resolved_run_id = str(run_id).strip()
        if not resolved_run_id:
            raise CliError("--run-id must not be empty when provided.", EXIT_INVALID)

    service = _backend.get_service()
    try:
        response = service.query(
            project_id,
            where_expr,
            before_ms=before_ms,
            after_ms=after_ms,
            run_id=resolved_run_id,
        )
    except Exception as exc:
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        raise cli_error_from(exc, default_exit=EXIT_INVALID) from None

    data = _io.jsonable(response)
    if not isinstance(data, dict):
        raise CliError("Query service returned an unexpected response.", EXIT_INVALID)

    if fmt == "json":
        _io.emit_json(data)
    else:
        render_query_table(data)
    return EXIT_OK
