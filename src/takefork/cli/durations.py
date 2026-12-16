"""Duration, clock, range parsing and time formatting for the CLI."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from takefork.core.models import TimeRange

_DURATION_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)?)(?P<unit>ms|s|m)?$", re.IGNORECASE)
_FACTORS = {"ms": Decimal(1), "s": Decimal(1000), "m": Decimal(60_000)}
_CLOCK_RE = re.compile(r"^(?P<clock>\d+(?::\d+){1,2})(?:\.(?P<frac>\d{1,3}))?$")


class DurationError(ValueError):
    """Raised when a user-supplied duration, clock or range is invalid."""


def parse_duration_ms(text: str, *, field: str = "duration") -> int:
    """Parse ``500ms``, ``5s``, ``2m`` or a bare integer millisecond value.

    Negative values, exponents, NaN/infinity, unknown units and fractions of
    a millisecond are rejected.
    """
    if not isinstance(text, str):
        raise DurationError(f"invalid {field}: expected a duration like 5s, 500ms or 2m")
    raw = text.strip()
    if not raw:
        raise DurationError(f"invalid {field}: value must not be empty")
    match = _DURATION_RE.match(raw)
    if not match:
        raise DurationError(
            f"invalid {field} '{text}': use a non-negative duration such as 5s, "
            "500ms, 2m, or a bare millisecond integer"
        )
    try:
        number = Decimal(match.group("num"))
    except InvalidOperation as exc:  # pragma: no cover - regex constrains input
        raise DurationError(f"invalid {field} '{text}'") from exc
    unit = (match.group("unit") or "ms").lower()
    value = number * _FACTORS[unit]
    if value < 0:  # pragma: no cover - regex disallows sign
        raise DurationError(f"invalid {field} '{text}': must not be negative")
    if value != value.to_integral_value():
        raise DurationError(
            f"invalid {field} '{text}': must resolve to a whole number of milliseconds"
        )
    return int(value)


def parse_clock_ms(text: str, *, field: str = "time") -> int:
    """Parse ``MM:SS(.mmm)`` or ``HH:MM:SS(.mmm)`` clock notation to ms."""
    raw = text.strip()
    match = _CLOCK_RE.match(raw)
    if not match:
        raise DurationError(
            f"invalid {field} '{text}': use MM:SS or HH:MM:SS (for example 0:10)"
        )
    parts = [int(part) for part in match.group("clock").split(":")]
    frac = match.group("frac") or ""
    milliseconds = int((frac + "000")[:3]) if frac else 0
    if len(parts) == 2:
        minutes, seconds = parts
        if seconds >= 60:
            raise DurationError(f"invalid {field} '{text}': seconds must be below 60")
        total = (minutes * 60 + seconds) * 1000
    else:
        hours, minutes, seconds = parts
        if minutes >= 60 or seconds >= 60:
            raise DurationError(
                f"invalid {field} '{text}': minutes and seconds must be below 60"
            )
        total = (hours * 3600 + minutes * 60 + seconds) * 1000
    return total + milliseconds


def is_clock(text: str) -> bool:
    return ":" in text


def _parse_range_endpoint(text: str, *, original: str) -> int:
    value = text.strip()
    if not value:
        raise DurationError(
            f"invalid --include range '{original}': missing start or end"
        )
    try:
        if is_clock(value):
            return parse_clock_ms(value, field="--include time")
        return parse_duration_ms(value, field="--include time")
    except DurationError as exc:
        raise DurationError(f"invalid --include range '{original}': {exc}") from exc


def parse_include_range(text: str) -> TimeRange:
    """Parse one ``--include`` range.

    Examples: ``0-10s``, ``18s-32s``, ``0:10-0:32``, ``0-10000ms``,
    ``1000-2000`` (bare numbers are milliseconds).
    """
    if not isinstance(text, str):
        raise DurationError("invalid --include range")
    raw = text.strip()
    if not raw:
        raise DurationError("invalid --include range: value must not be empty")
    parts = raw.split("-")
    if len(parts) != 2:
        raise DurationError(
            f"invalid --include range '{text}': expected START-END such as "
            "0-10s, 18s-32s, 0:10-0:32 or 0-10000ms"
        )
    start = _parse_range_endpoint(parts[0], original=text)
    end = _parse_range_endpoint(parts[1], original=text)
    if end <= start:
        raise DurationError(
            f"invalid --include range '{text}': end must be greater than start"
        )
    return TimeRange(start_ms=start, end_ms=end)


def normalize_ranges(ranges: list[TimeRange]) -> list[TimeRange]:
    """Sort and merge overlapping/adjacent ranges into canonical order."""
    ordered = sorted(ranges, key=lambda item: (item.start_ms, item.end_ms))
    merged: list[TimeRange] = []
    for item in ordered:
        if merged and item.start_ms <= merged[-1].end_ms:
            last = merged[-1]
            if item.end_ms > last.end_ms:
                merged[-1] = TimeRange(start_ms=last.start_ms, end_ms=item.end_ms)
        else:
            merged.append(TimeRange(start_ms=item.start_ms, end_ms=item.end_ms))
    return merged


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------


def format_timecode(ms: int) -> str:
    """Format milliseconds as a source timecode: ``MM:SS.mmm`` or ``H:MM:SS.mmm``."""
    sign = "-" if ms < 0 else ""
    value = abs(int(ms))
    hours, remainder = divmod(value, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    if hours:
        return f"{sign}{hours}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    return f"{sign}{minutes:02d}:{seconds:02d}.{millis:03d}"


def format_duration_short(ms: int | None) -> str:
    if ms is None:
        return "unknown"
    if ms % 1000 == 0:
        return f"{ms // 1000}s"
    return f"{ms / 1000:.3f}s".rstrip("0").rstrip(".") + "s"


def format_range(time_range) -> str:
    start = _get(time_range, "start_ms", 0)
    end = _get(time_range, "end_ms", 0)
    return f"[{format_timecode(int(start))}-{format_timecode(int(end))})"


def format_ranges(ranges, *, empty: str = "none") -> str:
    items = list(ranges or [])
    if not items:
        return empty
    return ", ".join(format_range(item) for item in items)


def _get(obj, name: str, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)
