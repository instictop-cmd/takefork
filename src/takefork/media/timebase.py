"""Actual decoded presentation timestamps (PTS) and millisecond normalization.

The PRD requires timing to come from real presentation timestamps, never from
``frame_index / nominal_fps``:

* :func:`frame_timeline` asks ffprobe for every decoded video frame's native
  timestamp and stream time base, then normalizes each frame relative to the
  first displayed frame into integer milliseconds.
* The native time base string and tick values are retained in
  :class:`FrameTimeline` so callers can map back to source PTS.
* Variable frame rate (VFR) sources keep their true timestamps; interval
  boundaries and sampling all consume these values.

Normalization rounds to the nearest millisecond (half up).  A frame that is
displayed from ``pts_ms`` to the next frame's ``pts_ms`` is addressed by its
start timestamp; source intervals are half-open ``[start_ms, end_ms)``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from .errors import CorruptMediaError
from .tools import (
    DEFAULT_PROBE_TIMEOUT,
    base_ffprobe_args,
    require_ffprobe,
    run_tool,
    validate_source_file,
)


def first_frame_pts_seconds(path: str | Path) -> float | None:
    """Fast lookup of the first displayed video frame's raw PTS in seconds.

    Uses ``-read_intervals %+#1`` so only the first video frame is read.
    Returns ``None`` when the value cannot be obtained.
    """
    source = validate_source_file(path)
    try:
        ffprobe = require_ffprobe()
    except Exception:  # noqa: BLE001 - dependency errors are handled by callers
        return None
    proc = run_tool(
        base_ffprobe_args(ffprobe)
        + [
            "-select_streams",
            "v:0",
            "-show_entries",
            "frame=best_effort_timestamp_time",
            "-of",
            "default=nw=1:nk=1",
            "-read_intervals",
            "%+#1",
            str(source),
        ],
        timeout=20.0,
        check=False,
        error_cls=CorruptMediaError,
        error_message=f"The frames of '{source.name}' could not be read.",
    )
    if proc.returncode != 0:
        return None
    for raw_line in proc.stdout.decode("utf-8", "replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            value = float(line)
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return None


def timestamp_offset_seconds(path: str | Path, format_start_time_s: float) -> float:
    """Offset to add to normalized PTS to obtain FFmpeg input-relative seconds.

    FFmpeg input seeking and filter timestamps are relative to the container
    ``start_time``.  TakeFork timestamps are relative to the first displayed
    video frame, so the conversion offset is
    ``first_video_frame_pts - container_start_time``.  Falls back to the time
    of the first decoded frame (or 0) when the fast lookup is unavailable.
    """
    first = first_frame_pts_seconds(path)
    if first is None:
        try:
            first = frame_timeline(path).first_pts_seconds
        except Exception:  # noqa: BLE001 - best effort fallback
            first = format_start_time_s
    return first - format_start_time_s


def round_ms(value: float) -> int:
    """Round non-negative milliseconds half up (0.5 ms -> 1 ms)."""
    if not math.isfinite(value):
        raise ValueError("timestamp must be finite")
    return int(math.floor(value + 0.5))


def parse_timebase(value: str | None) -> Fraction | None:
    """Parse an ffprobe rational time base such as ``"1/30000"``."""
    if not value or not isinstance(value, str):
        return None
    if "/" not in value:
        try:
            den = int(value)
        except ValueError:
            return None
        return Fraction(1, den) if den > 0 else None
    num_s, den_s = value.split("/", 1)
    try:
        num, den = int(num_s), int(den_s)
    except ValueError:
        return None
    if num <= 0 or den <= 0:
        return None
    return Fraction(num, den)


def normalize_pts_seconds(values: list[float], *, origin: float | None = None) -> list[int]:
    """Normalize raw PTS seconds relative to the first value into integer ms."""
    if not values:
        return []
    base = values[0] if origin is None else origin
    return [max(0, round_ms((value - base) * 1000.0)) for value in values]


@dataclass(frozen=True)
class FrameStamp:
    """One decoded video frame in presentation order."""

    index: int
    pts_ms: int
    pts_seconds: float
    raw_pts: int | None
    duration_ms: float | None
    keyframe: bool
    pict_type: str | None
    #: Exact source-relative seconds (native timebase rational converted to float).
    relative_seconds: float = 0.0


@dataclass(frozen=True)
class FrameTimeline:
    """Decoded frame timing for a source video.

    ``frames`` are in presentation order with ``pts_ms`` normalized to the
    first displayed frame (which is at 0 ms).  ``time_base`` is the native
    ffprobe time base string; ``first_pts_seconds`` is the first frame's raw
    presentation time in the container timeline.
    """

    source: str
    time_base: str | None
    time_base_fraction: Fraction | None
    first_pts_seconds: float
    frames: tuple[FrameStamp, ...]
    duration_ms: int
    vfr: bool
    fps_avg: float | None = None

    def __len__(self) -> int:
        return len(self.frames)

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def pts_ms(self) -> list[int]:
        return [frame.pts_ms for frame in self.frames]

    @property
    def first_pts_ms(self) -> int:
        return self.frames[0].pts_ms if self.frames else 0

    @property
    def last_pts_ms(self) -> int:
        return self.frames[-1].pts_ms if self.frames else 0

    def frame_span_ms(self, index: int) -> tuple[int, int]:
        """Half-open display interval ``[start_ms, end_ms)`` of a frame."""
        frame = self.frames[index]
        start = frame.pts_ms
        if index + 1 < len(self.frames):
            end = self.frames[index + 1].pts_ms
        elif frame.duration_ms is not None and frame.duration_ms > 0:
            end = start + max(1, round_ms(frame.duration_ms))
        else:
            prev = self.frames[index - 1].pts_ms if index > 0 else start
            end = start + max(1, start - prev)
        if end <= start:
            end = start + 1
        return start, end

    def nearest_index(self, pts_ms: int) -> int:
        """Index of the frame nearest ``pts_ms``; ties go to the earlier frame."""
        if not self.frames:
            raise CorruptMediaError("The video has no decodable frames.")
        if pts_ms <= self.frames[0].pts_ms:
            return 0
        if pts_ms >= self.frames[-1].pts_ms:
            # If pts is beyond the last frame's start but within its display
            # span, the last frame is still on screen; otherwise it is nearest.
            return len(self.frames) - 1
        # Binary search for the insertion point.
        lo, hi = 0, len(self.frames) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if self.frames[mid].pts_ms <= pts_ms:
                lo = mid
            else:
                hi = mid
        before = self.frames[lo].pts_ms
        after = self.frames[hi].pts_ms
        if pts_ms - before <= after - pts_ms:
            return lo
        return hi

    def nearest_pts_ms(self, pts_ms: int) -> int:
        return self.frames[self.nearest_index(pts_ms)].pts_ms

    def at_or_before(self, pts_ms: int) -> FrameStamp:
        """Latest frame whose PTS is <= ``pts_ms`` (clamped to first/last)."""
        if not self.frames:
            raise CorruptMediaError("The video has no decodable frames.")
        if pts_ms < self.frames[0].pts_ms:
            return self.frames[0]
        lo, hi = 0, len(self.frames) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.frames[mid].pts_ms <= pts_ms:
                lo = mid
            else:
                hi = mid - 1
        return self.frames[lo]

    def at_or_after(self, pts_ms: int) -> FrameStamp:
        """Earliest frame whose PTS is >= ``pts_ms`` (clamped to first/last)."""
        if not self.frames:
            raise CorruptMediaError("The video has no decodable frames.")
        if pts_ms <= self.frames[0].pts_ms:
            return self.frames[0]
        if pts_ms >= self.frames[-1].pts_ms:
            return self.frames[-1]
        lo, hi = 0, len(self.frames) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self.frames[mid].pts_ms >= pts_ms:
                hi = mid
            else:
                lo = mid + 1
        return self.frames[lo]

    def frames_in_range(self, start_ms: int, end_ms: int) -> list[FrameStamp]:
        """Frames whose start PTS lies in the half-open ``[start_ms, end_ms)``."""
        return [frame for frame in self.frames if start_ms <= frame.pts_ms < end_ms]


def _frame_field_time(frame: dict, time_base: Fraction | None) -> tuple[float | None, int | None]:
    raw: int | None = None
    for key in ("best_effort_timestamp", "pts", "pkt_pts"):
        value = frame.get(key)
        if isinstance(value, int):
            raw = value
            break
    if raw is not None and time_base is not None:
        return float(Fraction(raw) * time_base), raw
    for key in ("best_effort_timestamp_time", "pts_time", "pkt_pts_time"):
        value = frame.get(key)
        if value is None:
            continue
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(seconds):
            return seconds, raw
    return None, raw


def _parse_duration_ms(frame: dict) -> float | None:
    value = frame.get("duration_time")
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds * 1000.0


@lru_cache(maxsize=16)
def _timeline_cached(source_str: str, mtime_ns: int, size_bytes: int) -> FrameTimeline:
    del mtime_ns, size_bytes
    source = Path(source_str)
    name = source.name
    ffprobe = require_ffprobe()
    args = base_ffprobe_args(ffprobe) + [
        "-select_streams",
        "v:0",
        "-show_entries",
        (
            "stream=time_base,avg_frame_rate:"
            "frame=best_effort_timestamp,best_effort_timestamp_time,pts,pts_time,"
            "duration_time,key_frame,pict_type"
        ),
        "-of",
        "json",
        str(source),
    ]
    proc = run_tool(
        args,
        timeout=max(DEFAULT_PROBE_TIMEOUT, 120.0),
        check=False,
        error_cls=CorruptMediaError,
        error_message=f"The frames of '{name}' could not be read.",
    )
    if proc.returncode != 0:
        raise CorruptMediaError(f"The frames of '{name}' could not be decoded.")
    try:
        payload = json.loads(proc.stdout.decode("utf-8", "replace"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorruptMediaError(f"The frames of '{name}' could not be read.") from exc

    streams = payload.get("streams") or []
    stream = streams[0] if streams and isinstance(streams[0], dict) else {}
    time_base_str = stream.get("time_base")
    time_base = parse_timebase(time_base_str)
    fps_avg: float | None = None
    avg = stream.get("avg_frame_rate")
    if isinstance(avg, str) and "/" in avg:
        try:
            num, den = avg.split("/", 1)
            if float(den) != 0:
                fps_avg = float(num) / float(den)
        except (ValueError, ZeroDivisionError):
            fps_avg = None

    raw_frames = payload.get("frames") or []
    if not isinstance(raw_frames, list) or not raw_frames:
        raise CorruptMediaError(f"The video '{name}' has no decodable frames.")

    collected: list[tuple[float, int | None, float | None, bool, str | None]] = []
    for frame in raw_frames:
        if not isinstance(frame, dict):
            continue
        seconds, raw = _frame_field_time(frame, time_base)
        if seconds is None:
            continue
        collected.append(
            (
                seconds,
                raw,
                _parse_duration_ms(frame),
                bool(frame.get("key_frame")),
                frame.get("pict_type") if isinstance(frame.get("pict_type"), str) else None,
            )
        )
    if not collected:
        raise CorruptMediaError(f"The video '{name}' has no timestamped frames.")

    first_seconds = collected[0][0]
    stamps: list[FrameStamp] = []
    previous_ms = -1
    for index, (seconds, raw, duration_ms, keyframe, pict_type) in enumerate(collected):
        relative_seconds = seconds - first_seconds
        ms = max(0, round_ms(relative_seconds * 1000.0))
        # Presentation timestamps must never go backwards after normalization.
        if ms < previous_ms:
            ms = previous_ms
        previous_ms = ms
        stamps.append(
            FrameStamp(
                index=index,
                pts_ms=ms,
                pts_seconds=seconds,
                raw_pts=raw,
                duration_ms=duration_ms,
                keyframe=keyframe,
                pict_type=pict_type,
                relative_seconds=relative_seconds,
            )
        )

    # Detect VFR from uneven frame intervals in real timestamps.
    intervals = [
        stamps[i + 1].relative_seconds - stamps[i].relative_seconds
        for i in range(len(stamps) - 1)
        if stamps[i + 1].relative_seconds > stamps[i].relative_seconds
    ]
    vfr = False
    if len(intervals) >= 3:
        ordered = sorted(intervals)
        median = ordered[len(ordered) // 2]
        if ordered[-1] - ordered[0] > max(0.002, 0.12 * median):
            vfr = True

    last = stamps[-1]
    if last.duration_ms is not None and last.duration_ms > 0:
        end_ms = last.pts_ms + round_ms(last.duration_ms)
    elif len(stamps) >= 2:
        end_ms = last.pts_ms + max(1, last.pts_ms - stamps[-2].pts_ms)
    else:
        end_ms = last.pts_ms + 1
    duration_ms = max(stamps[-1].pts_ms + 1, end_ms, 1)
    return FrameTimeline(
        source=source_str,
        time_base=time_base_str,
        time_base_fraction=time_base,
        first_pts_seconds=first_seconds,
        frames=tuple(stamps),
        duration_ms=duration_ms,
        vfr=vfr,
        fps_avg=fps_avg,
    )


def frame_timeline(path: str | Path) -> FrameTimeline:
    """Enumerate decoded video frames and normalize their PTS to integer ms.

    Results are cached by path, size and mtime.  This reads the full frame
    list with ffprobe; use :func:`frame_stamp_near` for convenience lookups.
    """
    source = validate_source_file(path)
    try:
        stat = source.stat()
    except OSError as exc:
        raise CorruptMediaError(f"The frames of '{source.name}' could not be read.") from exc
    return _timeline_cached(str(source), stat.st_mtime_ns, stat.st_size)


def frame_pts_ms(path: str | Path) -> list[int]:
    """Return all displayed frame start timestamps in integer ms from 0."""
    return frame_timeline(path).pts_ms


def frame_pts_at_or_before(path: str | Path, pts_ms: int) -> int:
    """Latest displayed frame PTS at or before ``pts_ms``."""
    return frame_timeline(path).at_or_before(int(pts_ms)).pts_ms


def frame_pts_at_or_after(path: str | Path, pts_ms: int) -> int:
    """Earliest displayed frame PTS at or after ``pts_ms``."""
    return frame_timeline(path).at_or_after(int(pts_ms)).pts_ms


def frame_pts_nearest(path: str | Path, pts_ms: int) -> int:
    """Nearest displayed frame PTS to ``pts_ms`` (ties choose the earlier frame)."""
    return frame_timeline(path).nearest_pts_ms(int(pts_ms))


def clear_timebase_cache() -> None:
    """Drop cached frame timelines (tests / long-lived processes)."""
    _timeline_cached.cache_clear()


__all__ = [
    "FrameStamp",
    "FrameTimeline",
    "round_ms",
    "parse_timebase",
    "normalize_pts_seconds",
    "first_frame_pts_seconds",
    "timestamp_offset_seconds",
    "frame_timeline",
    "frame_pts_ms",
    "frame_pts_at_or_before",
    "frame_pts_at_or_after",
    "frame_pts_nearest",
    "clear_timebase_cache",
]
