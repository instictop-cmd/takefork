"""Small pure helpers for half-open millisecond intervals.

Source intervals are ``[start_ms, end_ms)``.  Included spans are authoritative:
everything outside them is excluded.  Functions here accept either
:class:`takefork.core.models.TimeRange` instances, mappings or ``(start, end)``
pairs so callers can pass plain data in tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from takefork.core.models import TimeRange

from .errors import InvalidMediaRequestError


def coerce_span(value: Any) -> TimeRange:
    """Convert a TimeRange, mapping or ``(start_ms, end_ms)`` pair."""
    if isinstance(value, TimeRange):
        return value
    if isinstance(value, dict):
        try:
            return TimeRange(start_ms=int(value["start_ms"]), end_ms=int(value["end_ms"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidMediaRequestError("Each span needs integer start_ms and end_ms.") from exc
    if isinstance(value, (tuple, list)) and len(value) == 2:
        start, end = value
        if isinstance(start, bool) or isinstance(end, bool):
            raise InvalidMediaRequestError("Span bounds must be integers.")
        if not isinstance(start, int) or not isinstance(end, int):
            raise InvalidMediaRequestError("Span bounds must be integers.")
        if start < 0 or end <= start:
            raise InvalidMediaRequestError("Span bounds must satisfy 0 <= start_ms < end_ms.")
        return TimeRange(start_ms=start, end_ms=end)
    raise InvalidMediaRequestError("Each span must be a TimeRange, mapping or (start, end) pair.")


def coerce_spans(values: Iterable[Any] | None) -> list[TimeRange]:
    if values is None:
        return []
    return [coerce_span(value) for value in values]


def merge_spans(values: Sequence[TimeRange]) -> list[TimeRange]:
    """Sort and merge overlapping or adjacent half-open spans."""
    ordered = sorted(
        (s for s in values if s.end_ms > s.start_ms), key=lambda s: (s.start_ms, s.end_ms)
    )
    merged: list[TimeRange] = []
    for span in ordered:
        if merged and span.start_ms <= merged[-1].end_ms:
            if span.end_ms > merged[-1].end_ms:
                merged[-1] = TimeRange(start_ms=merged[-1].start_ms, end_ms=span.end_ms)
        else:
            merged.append(TimeRange(start_ms=span.start_ms, end_ms=span.end_ms))
    return merged


def clamp_spans(values: Sequence[TimeRange], duration_ms: int) -> list[TimeRange]:
    """Clamp spans to ``[0, duration_ms)`` then merge."""
    if duration_ms <= 0:
        raise InvalidMediaRequestError("duration_ms must be positive.")
    clamped: list[TimeRange] = []
    for span in values:
        start = max(0, span.start_ms)
        end = min(duration_ms, span.end_ms)
        if end > start:
            clamped.append(TimeRange(start_ms=start, end_ms=end))
    return merge_spans(clamped)


def inclusive_spans(
    included_spans: Sequence[Any] | None,
    duration_ms: int,
) -> list[TimeRange]:
    """Normalize included spans; ``None`` or empty means the full recording."""
    if duration_ms <= 0:
        raise InvalidMediaRequestError("duration_ms must be positive.")
    if not included_spans:
        return [TimeRange(start_ms=0, end_ms=duration_ms)]
    raw = coerce_spans(included_spans)
    clamped = clamp_spans(raw, duration_ms)
    if not clamped:
        raise InvalidMediaRequestError("The included spans do not overlap the recording duration.")
    return clamped


def complement_spans(included: Sequence[TimeRange], duration_ms: int) -> list[TimeRange]:
    """Return ``[0, duration_ms)`` minus the merged included spans."""
    merged = clamp_spans(list(included), duration_ms)
    gaps: list[TimeRange] = []
    cursor = 0
    for span in merged:
        if span.start_ms > cursor:
            gaps.append(TimeRange(start_ms=cursor, end_ms=span.start_ms))
        cursor = max(cursor, span.end_ms)
    if cursor < duration_ms:
        gaps.append(TimeRange(start_ms=cursor, end_ms=duration_ms))
    return gaps


def subtract_spans(base: Sequence[TimeRange], covered: Sequence[TimeRange]) -> list[TimeRange]:
    """Return the parts of ``base`` not covered by ``covered`` (half-open)."""
    base_merged = merge_spans(list(base))
    covered_merged = merge_spans(list(covered))
    result: list[TimeRange] = []
    for span in base_merged:
        cursor = span.start_ms
        for cover in covered_merged:
            if cover.end_ms <= cursor:
                continue
            if cover.start_ms >= span.end_ms:
                break
            if cover.start_ms > cursor:
                result.append(TimeRange(start_ms=cursor, end_ms=min(cover.start_ms, span.end_ms)))
            cursor = max(cursor, cover.end_ms)
            if cursor >= span.end_ms:
                break
        if cursor < span.end_ms:
            result.append(TimeRange(start_ms=cursor, end_ms=span.end_ms))
    return result


def total_duration_ms(spans: Sequence[TimeRange]) -> int:
    return sum(span.end_ms - span.start_ms for span in spans)


def contains_pts(spans: Sequence[TimeRange], pts_ms: int) -> bool:
    return any(span.start_ms <= pts_ms < span.end_ms for span in spans)


__all__ = [
    "coerce_span",
    "coerce_spans",
    "merge_spans",
    "clamp_spans",
    "inclusive_spans",
    "complement_spans",
    "subtract_spans",
    "total_duration_ms",
    "contains_pts",
]
