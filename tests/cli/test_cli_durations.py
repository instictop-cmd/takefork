from __future__ import annotations

import pytest

from takefork.cli.durations import (
    DurationError,
    format_range,
    format_ranges,
    format_timecode,
    normalize_ranges,
    parse_clock_ms,
    parse_duration_ms,
    parse_include_range,
)
from takefork.core.models import TimeRange


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", 0),
        ("500", 500),
        ("500ms", 500),
        ("5s", 5000),
        ("2m", 120000),
        ("1.5s", 1500),
        ("0.25m", 15000),
        (" 5s ", 5000),
        ("5S", 5000),
        ("100MS", 100),
    ],
)
def test_parse_duration_ms_accepts_ms_s_m(text, expected):
    assert parse_duration_ms(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "-5s",
        "+5s",
        "5x",
        "abc",
        "s",
        "1e3ms",
        "nan",
        "inf",
        "1.0005ms",
        "1.5.2s",
        "5 s 3",
    ],
)
def test_parse_duration_ms_rejects_invalid(text):
    with pytest.raises(DurationError):
        parse_duration_ms(text, field="--before")


def test_parse_duration_error_names_field():
    with pytest.raises(DurationError) as excinfo:
        parse_duration_ms("nope", field="--before")
    assert "--before" in str(excinfo.value)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0:10", 10000),
        ("00:10", 10000),
        ("0:10.5", 10500),
        ("0:10.250", 10250),
        ("1:02:03", 3723000),
        ("01:02:03.004", 3723004),
    ],
)
def test_parse_clock_ms(text, expected):
    assert parse_clock_ms(text) == expected


@pytest.mark.parametrize("text", ["1:60", "1:60:00", "1:00:60", "abc", "1:", ":10", ""])
def test_parse_clock_ms_rejects_invalid(text):
    with pytest.raises(DurationError):
        parse_clock_ms(text)


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("0-10s", 0, 10000),
        ("18s-32s", 18000, 32000),
        ("0:10-0:32", 10000, 32000),
        ("0-10000ms", 0, 10000),
        ("1000-2000", 1000, 2000),
        ("0-10", 0, 10),
        ("0:00:01-0:00:03", 1000, 3000),
        (" 5s - 10s ", 5000, 10000),
    ],
)
def test_parse_include_range(text, start, end):
    parsed = parse_include_range(text)
    assert (parsed.start_ms, parsed.end_ms) == (start, end)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "10s-5s",
        "10s-10s",
        "0-10s-20s",
        "-5s-10s",
        "0-1x",
        "0:99-1:00",
        "nope",
    ],
)
def test_parse_include_range_rejects_invalid(text):
    with pytest.raises(DurationError) as excinfo:
        parse_include_range(text)
    assert "include" in str(excinfo.value)


def test_normalize_ranges_sorts_merges_and_preserves():
    ranges = [
        TimeRange(start_ms=18000, end_ms=32000),
        TimeRange(start_ms=0, end_ms=10000),
        TimeRange(start_ms=5000, end_ms=15000),
        TimeRange(start_ms=15000, end_ms=16000),
    ]
    merged = normalize_ranges(ranges)
    assert [(item.start_ms, item.end_ms) for item in merged] == [
        (0, 16000),
        (18000, 32000),
    ]


def test_format_timecode_and_ranges():
    assert format_timecode(0) == "00:00.000"
    assert format_timecode(10000) == "00:10.000"
    assert format_timecode(3600000 + 61000) == "1:01:01.000"
    assert format_range(TimeRange(start_ms=3000, end_ms=13000)) == "[00:03.000-00:13.000)"
    assert format_ranges([]) == "none"
    assert format_ranges([TimeRange(start_ms=0, end_ms=1000)]) == "[00:00.000-00:01.000)"
