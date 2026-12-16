"""Adaptive local sampler and budget-aware provider window packing.

Pipeline
--------
``sample_media`` performs the local pass described in PRD section 4.2:

1. Decode the included spans once at low resolution (grayscale, long side
   ``PROBE_MAX_SIDE``) with FFmpeg's ``select`` filter sampling actual native
   frames at roughly 4 Hz (at least 250 ms apart).  Excluded spans are removed
   in the FFmpeg filter expression and again when timestamps are normalized,
   so excluded frames are never measured, hashed or returned.
2. Normalize the selected frames' real PTS relative to the first displayed
   source frame (integer milliseconds).  No frame index or nominal FPS math
   is used.
3. Per included span, compare each probe to the pixel-wise rolling median of
   the previous up-to-2 s of probes.  Record a normalized global
   ``coarse_change`` and the largest 8x8-tile ``tile_change`` so a small toast
   or dialog can register even when the global average barely moves.
4. Retain frames for explicit reasons (``initial``, ``span_start``,
   ``span_end``, ``change``, ``pre_change``, ``periodic``).  Dense change
   detections and cursor-only motion are deduplicated with a local DCT pHash
   (64-bit hex) plus a tiny thumbnail difference, but only against retained
   frames within ``DEDUPE_NEIGHBORHOOD_MS`` (~2 s).  Periodic coverage keeps a
   frame at least every ~2 s inside every included span, and the sample just
   before each meaningful change is kept as ``pre_change``.
5. Pack retained candidates into ordered windows of at most 6 s and 6 frames.
   Dense windows are split when the budget allows, otherwise downsampled to
   six evenly spaced frames.  ``max_requests`` is a hard ceiling: 20% is
   reserved for later refinement (``floor(max_requests * 0.2)``, so a cap of 1
   reserves 0).  If full coverage does not fit, the earliest contiguous prefix
   is kept, remaining included time is reported in ``unscanned_spans`` and a
   clear ``warning`` explains the shortfall.

All FFmpeg work runs as one bounded subprocess per included recording (not
one process per frame).  Numpy/OpenCV are imported lazily so importing the
package stays light.
"""

from __future__ import annotations

import bisect
import hashlib
import math
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from takefork.core.models import (
    CONCURRENCY_LIMIT,
    DEFAULT_SAMPLER_VERSION,
    FrameCandidate,
    PlannedWindow,
    SamplingResult,
    TimeRange,
)

from .errors import (
    CorruptMediaError,
    InvalidMediaRequestError,
    MediaError,
)
from .probe import MediaDetails, media_details
from .spans import (
    complement_spans,
    contains_pts,
    inclusive_spans,
    subtract_spans,
    total_duration_ms,
)
from .timebase import round_ms
from .tools import (
    base_ffprobe_args,
    require_ffmpeg,
    require_ffprobe,
    run_tool,
    validate_source_file,
)

# The provider client runs at most two requests concurrently (v0.1 contract).
CONCURRENCY = CONCURRENCY_LIMIT

#: Low-resolution probe long side in pixels.
PROBE_MAX_SIDE = 160
#: Target spacing between probes (4 Hz).
SAMPLE_INTERVAL_MS = 250
#: Tighter spacing used in the FFmpeg select expression (seconds).
_SAMPLE_INTERVAL_S = SAMPLE_INTERVAL_MS / 1000.0
#: Number of preceding probes in the rolling median window (~2 s).
ROLLING_WINDOW = 8
#: 8x8 tile grid used for local change detection.
TILE_COLS = 8
TILE_ROWS = 8
#: Normalized change thresholds (fraction of full 255 range).
COARSE_CHANGE_THRESHOLD = 0.02
TILE_CHANGE_THRESHOLD = 0.08
#: pHash: 64 bits; Hamming distance <= this is required alongside a tiny
#: 16x16 thumbnail difference for a frame to count as near-identical.
#: (Cursor motion can flip a handful of DCT bits while barely changing the
#: thumbnail; small real UI changes alter the thumbnail far more.)
PHASH_MAX_HAMMING = 24
#: A near-identical frame must also have a tiny 16x16 thumbnail mean difference.
NEAR_IDENTICAL_THUMB_MAX = 0.012
#: Dedupe only against retained frames within this short neighborhood (ms).
DEDUPE_NEIGHBORHOOD_MS = 2000
#: Periodic coverage target.  With ~250 ms sample spacing, selecting a frame
#: once at least 1700 ms have passed keeps consecutive retained frames <= 2 s
#: apart for CFR and VFR alike.
PERIODIC_TARGET_MS = 1700
#: Maximum allowed spacing between periodic coverage frames (documented bound).
PERIODIC_MAX_GAP_MS = 2000

#: Provider window constraints.
WINDOW_MAX_MS = 6000
WINDOW_MAX_FRAMES = 6
#: Fraction of the hard cap reserved for a later refinement pass.
REFINEMENT_RESERVE_FRACTION = 0.2

#: Bounded timeout for the single local decode pass (seconds).
SAMPLING_TIMEOUT_S = 600.0
_MAX_STDERR_BYTES = 8 * 1024 * 1024

_REASON_PRIORITY = {
    "initial": 6,
    "span_start": 5,
    "change": 5,
    "pre_change": 4,
    "periodic": 3,
    "span_end": 2,
}

_SHOWINFO_PTS_RE = re.compile(rb"pts_time:\s*([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)")


@dataclass(frozen=True)
class PackingResult:
    """Pure result of :func:`pack_windows`."""

    included_spans: list[TimeRange]
    excluded_spans: list[TimeRange]
    windows: list[PlannedWindow]
    unscanned_spans: list[TimeRange]
    planned_requests: int
    planned_frames: int
    hard_cap: int
    refinement_reserve: int
    refinement_estimate: int
    warning: str | None


# ---------------------------------------------------------------------------
# Pure packing
# ---------------------------------------------------------------------------


def _coerce_candidate(value: Any) -> FrameCandidate:
    if isinstance(value, FrameCandidate):
        return value
    if isinstance(value, Mapping):
        try:
            return FrameCandidate.model_validate(dict(value))
        except Exception as exc:  # pydantic ValidationError
            raise InvalidMediaRequestError("A candidate frame is invalid.") from exc
    if hasattr(value, "pts_ms"):
        try:
            return FrameCandidate(
                pts_ms=int(getattr(value, "pts_ms")),
                frame_hash=getattr(value, "frame_hash", None),
                phash=getattr(value, "phash", None),
                retained_reason=str(getattr(value, "retained_reason", "periodic")),
                tile_change=getattr(value, "tile_change", None),
                coarse_change=getattr(value, "coarse_change", None),
            )
        except Exception as exc:  # noqa: BLE001
            raise InvalidMediaRequestError("A candidate frame is invalid.") from exc
    raise InvalidMediaRequestError(
        "Candidates must be FrameCandidate instances, mappings or objects with pts_ms."
    )


def _coerce_candidates(
    candidates: Sequence[Any] | None,
    included: Sequence[TimeRange],
) -> list[FrameCandidate]:
    if candidates is None:
        return []
    coerced: list[FrameCandidate] = []
    for raw in candidates:
        candidate = _coerce_candidate(raw)
        if candidate.pts_ms < 0:
            continue
        if not contains_pts(included, candidate.pts_ms):
            continue
        coerced.append(candidate)
    coerced.sort(key=lambda item: item.pts_ms)
    unique: list[FrameCandidate] = []
    seen_pts: set[int] = set()
    for candidate in coerced:
        if candidate.pts_ms in seen_pts:
            continue
        seen_pts.add(candidate.pts_ms)
        unique.append(candidate)
    return unique


def _split_windows(
    frames: Sequence[FrameCandidate],
    seg_start: int,
    seg_end: int,
    max_frames: int,
    next_index: int,
) -> list[PlannedWindow]:
    """Split a base segment's frames into <=max_frames windows that tile it."""
    groups: list[list[FrameCandidate]] = [
        list(frames[i : i + max_frames]) for i in range(0, len(frames), max_frames)
    ]
    windows: list[PlannedWindow] = []
    for group_index, group in enumerate(groups):
        start_ms = seg_start if group_index == 0 else group[0].pts_ms
        end_ms = seg_end if group_index == len(groups) - 1 else groups[group_index + 1][0].pts_ms
        # Defensive ordering for degenerate inputs.
        if end_ms <= start_ms:
            end_ms = min(seg_end, max(start_ms + 1, group[-1].pts_ms + 1))
        if start_ms < 0:
            start_ms = 0
        if end_ms <= start_ms:
            end_ms = start_ms + 1
        # Ensure frames assigned to this group remain in [start_ms, end_ms).
        if any(not (start_ms <= frame.pts_ms < end_ms) for frame in group):
            # Fall back to a minimal-enclosing range clamped to the segment.
            start_ms = min(start_ms, group[0].pts_ms)
            end_ms = max(end_ms, min(seg_end, group[-1].pts_ms + 1))
            if end_ms <= start_ms:
                end_ms = start_ms + 1
        windows.append(
            PlannedWindow(
                index=next_index + len(windows),
                start_ms=start_ms,
                end_ms=end_ms,
                frames=list(group),
            )
        )
    return windows


def _downsample_frames(
    frames: Sequence[FrameCandidate],
    max_frames: int,
) -> list[FrameCandidate]:
    """Pick at most ``max_frames`` evenly spaced candidates, keeping first/last."""
    if len(frames) <= max_frames:
        return list(frames)
    if max_frames == 1:
        return [frames[0]]
    picked: list[FrameCandidate] = []
    seen: set[int] = set()
    for position in range(max_frames):
        index = int(round(position * (len(frames) - 1) / (max_frames - 1)))
        if index not in seen:
            seen.add(index)
            picked.append(frames[index])
    return picked


def _window_from_frames(
    frames: Sequence[FrameCandidate],
    seg_start: int,
    seg_end: int,
    index: int,
) -> PlannedWindow:
    start_ms = min(seg_start, frames[0].pts_ms)
    end_ms = max(seg_end, frames[-1].pts_ms + 1)
    if start_ms < 0:
        start_ms = 0
    if end_ms <= start_ms:
        end_ms = start_ms + 1
    return PlannedWindow(index=index, start_ms=start_ms, end_ms=end_ms, frames=list(frames))


def pack_windows(
    candidates: Sequence[Any] | None,
    included_spans: Sequence[Any] | None,
    duration_ms: int,
    max_requests: int,
    *,
    max_window_ms: int = WINDOW_MAX_MS,
    max_window_frames: int = WINDOW_MAX_FRAMES,
    reserve_fraction: float = REFINEMENT_RESERVE_FRACTION,
    concurrency: int = CONCURRENCY,
) -> PackingResult:
    """Pack retained candidate frames into budgeted provider windows.

    Pure function (no filesystem or FFmpeg access) suitable for unit tests.

    Rules
    -----
    * ``included_spans`` (None/empty = whole recording) are authoritative;
      candidates outside them are discarded.  Candidates are sorted by PTS and
      duplicate timestamps keep the first occurrence.
    * Each window has at most ``max_window_ms`` (<= 6000) ms and at most
      ``max_window_frames`` (<= 6) frames.  Base segments tile each included
      span in <= 6 s chunks.  A segment with more than six candidates is split
      into several windows when the budget allows, or downsampled to six
      evenly spaced frames (first and last preserved) when it does not.
    * ``reserve = floor(max_requests * reserve_fraction)`` (with the default
      0.2 a cap of 1 reserves 0).  Planning uses ``main_budget = max_requests
      - reserve``, so ``planned_requests`` never exceeds it and never exceeds
      the hard cap.
    * If one downsampled window per non-empty segment fits, all included spans
      are covered and any spare budget is spent splitting dense segments from
      the start.  Otherwise the earliest segments are kept (a contiguous
      coverage prefix) using downsampled windows; the remainder is returned in
      ``unscanned_spans`` with a clear ``warning``.
    * ``refinement_estimate`` is ``min(reserve, planned_requests)``; it is an
      estimate only and no refinement request is scheduled here.
    """
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms <= 0:
        raise InvalidMediaRequestError("duration_ms must be a positive integer.")
    if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
        raise InvalidMediaRequestError("max_requests must be an integer >= 1.")
    if isinstance(max_window_ms, bool) or not isinstance(max_window_ms, int) or max_window_ms < 1:
        raise InvalidMediaRequestError("max_window_ms must be a positive integer.")
    if max_window_ms > WINDOW_MAX_MS:
        raise InvalidMediaRequestError("max_window_ms must not exceed 6000 ms.")
    if (
        isinstance(max_window_frames, bool)
        or not isinstance(max_window_frames, int)
        or not (1 <= max_window_frames <= WINDOW_MAX_FRAMES)
    ):
        raise InvalidMediaRequestError("max_window_frames must be between 1 and 6.")
    if (
        isinstance(reserve_fraction, bool)
        or not isinstance(reserve_fraction, (int, float))
        or not math.isfinite(float(reserve_fraction))
        or not (0.0 <= float(reserve_fraction) < 1.0)
    ):
        raise InvalidMediaRequestError("reserve_fraction must be in [0, 1).")
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise InvalidMediaRequestError("concurrency must be a positive integer.")

    included = inclusive_spans(included_spans, duration_ms)
    excluded = complement_spans(included, duration_ms)
    reserve = int(math.floor(max_requests * float(reserve_fraction) + 1e-9))
    reserve = max(0, min(reserve, max_requests - 1))
    main_budget = max_requests - reserve

    filtered = _coerce_candidates(candidates, included)

    @dataclass
    class _Segment:
        start_ms: int
        end_ms: int
        frames: list[FrameCandidate]
        split: list[PlannedWindow]
        downsampled: PlannedWindow | None

    segments: list[_Segment] = []
    cursor = 0
    for span in included:
        seg_start = span.start_ms
        while seg_start < span.end_ms:
            seg_end = min(span.end_ms, seg_start + max_window_ms)
            while cursor < len(filtered) and filtered[cursor].pts_ms < seg_start:
                cursor += 1
            frames: list[FrameCandidate] = []
            probe = cursor
            while probe < len(filtered) and filtered[probe].pts_ms < seg_end:
                frames.append(filtered[probe])
                probe += 1
            cursor = probe
            segments.append(_Segment(seg_start, seg_end, frames, [], None))
            seg_start = seg_end

    for segment in segments:
        if not segment.frames:
            continue
        splits = _split_windows(
            segment.frames,
            segment.start_ms,
            segment.end_ms,
            max_window_frames,
            next_index=0,
        )
        segment.split = splits
        if len(splits) == 1:
            segment.downsampled = splits[0]
        else:
            picked = _downsample_frames(segment.frames, max_window_frames)
            segment.downsampled = _window_from_frames(
                picked, segment.start_ms, segment.end_ms, index=0
            )

    non_empty = [segment for segment in segments if segment.downsampled is not None]
    planned: list[PlannedWindow] = []
    if non_empty:
        if len(non_empty) > main_budget:
            # Full coverage does not fit even downsampled: keep the earliest
            # contiguous prefix of non-empty segments.
            for segment in non_empty[:main_budget]:
                assert segment.downsampled is not None
                planned.append(segment.downsampled)
        else:
            slack = main_budget - len(non_empty)
            for segment in non_empty:
                assert segment.downsampled is not None
                extra = len(segment.split) - 1
                if extra > 0 and extra <= slack:
                    planned.extend(segment.split)
                    slack -= extra
                else:
                    planned.append(segment.downsampled)
    # Defensive hard-cap enforcement.
    if len(planned) > main_budget:
        planned = planned[:main_budget]
    planned.sort(key=lambda window: (window.start_ms, window.end_ms))
    windows = [
        PlannedWindow(
            index=position,
            start_ms=window.start_ms,
            end_ms=window.end_ms,
            frames=list(window.frames),
        )
        for position, window in enumerate(planned)
    ]

    covered = [TimeRange(start_ms=w.start_ms, end_ms=w.end_ms) for w in windows]
    unscanned = subtract_spans(included, covered)
    unscanned_ms = total_duration_ms(unscanned)
    planned_requests = len(windows)
    planned_frames = sum(len(window.frames) for window in windows)
    warning: str | None = None
    if not windows:
        warning = (
            "No frames fit inside the included spans and request budget. "
            "Include more time or raise the request cap."
        )
    elif unscanned:
        warning = (
            f"The request budget of {max_requests} covers only part of the included spans "
            f"({planned_requests} of {main_budget} main requests planned; {reserve} reserved "
            f"for refinement), leaving {unscanned_ms} ms unscanned. "
            "Trim the included range, shorten the selection, or raise max_requests."
        )

    return PackingResult(
        included_spans=included,
        excluded_spans=excluded,
        windows=windows,
        unscanned_spans=unscanned,
        planned_requests=planned_requests,
        planned_frames=planned_frames,
        hard_cap=max_requests,
        refinement_reserve=reserve,
        refinement_estimate=min(reserve, planned_requests),
        warning=warning,
    )


# ---------------------------------------------------------------------------
# Local decode pass
# ---------------------------------------------------------------------------


def _vision() -> tuple[Any, Any]:
    try:
        import cv2  # type: ignore[import-not-found]
        import numpy as np
    except Exception as exc:  # pragma: no cover - exercised only on broken installs
        raise MediaError(
            "OpenCV and numpy are required for local sampling. Reinstall the project dependencies."
        ) from exc
    return np, cv2


def _probe_dimensions(details: MediaDetails) -> tuple[int, int]:
    disp_w = details.width * (details.sar[0] / details.sar[1])
    disp_h = float(details.height)
    longest = max(disp_w, disp_h, 1.0)
    scale = min(1.0, PROBE_MAX_SIDE / longest)
    pw = max(2, int(round(disp_w * scale)))
    ph = max(2, int(round(disp_h * scale)))
    return pw, ph


def _first_video_pts_seconds(source: Path) -> float | None:
    """Fast lookup of the first presented video frame's raw PTS in seconds."""
    ffprobe = require_ffprobe()
    args = base_ffprobe_args(ffprobe) + [
        "-select_streams",
        "v:0",
        "-show_entries",
        "frame=best_effort_timestamp_time",
        "-of",
        "default=nw=1:nk=1",
        "-read_intervals",
        "%+#1",
        str(source),
    ]
    proc = run_tool(
        args,
        timeout=20.0,
        check=False,
        error_cls=CorruptMediaError,
        error_message=f"The frames of '{source.name}' could not be read.",
    )
    if proc.returncode == 0:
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


def _baseline_offset(source: Path, details: MediaDetails) -> float:
    """Offset to subtract from FFmpeg filter timestamps to normalize PTS.

    FFmpeg's default (non-``-copyts``) filter timestamps equal raw PTS minus
    the container's ``start_time``.  Normalizing relative to the first
    displayed video frame therefore requires subtracting
    ``first_video_pts - format_start_time``.
    """
    first_video_pts = _first_video_pts_seconds(source)
    if first_video_pts is None:
        try:
            from .timebase import frame_timeline

            first_video_pts = frame_timeline(source).first_pts_seconds
        except Exception:  # noqa: BLE001 - fall back to container origin
            first_video_pts = details.start_time_s
    return first_video_pts - details.start_time_s


def _select_expression(included: Sequence[TimeRange], baseline_offset: float) -> str:
    clauses = []
    for span in included:
        start_abs = baseline_offset + span.start_ms / 1000.0
        end_abs = baseline_offset + span.end_ms / 1000.0
        clauses.append(f"(gte(t,{start_abs:.9f})*lt(t,{end_abs:.9f}))")
    included_expr = "+".join(clauses) if clauses else "0"
    cadence = f"isnan(prev_selected_t)+gte(t-prev_selected_t,{_SAMPLE_INTERVAL_S:.9f})"
    return f"({included_expr})*({cadence})"


def _decode_probe_samples(
    source: Path,
    details: MediaDetails,
    included: Sequence[TimeRange],
    baseline_offset: float,
    probe_w: int,
    probe_h: int,
    timeout_s: float = SAMPLING_TIMEOUT_S,
) -> tuple[list[int], list[Any]]:
    """Decode low-res grayscale probes and their actual normalized PTS (ms)."""
    np, _ = _vision()
    ffmpeg = require_ffmpeg()
    expr = _select_expression(included, baseline_offset)
    video_filter = (
        f"scale={probe_w}:{probe_h}:flags=fast_bilinear,setsar=1,format=gray,"
        f"select='{expr}',showinfo"
    )
    args = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-loglevel",
        "info",
        "-protocol_whitelist",
        "file",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        video_filter,
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    try:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        from .errors import DependencyError

        raise DependencyError() from exc
    except OSError as exc:
        from .errors import DependencyError

        raise DependencyError("FFmpeg could not be started for local sampling.") from exc

    timed_out = False

    def _on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        try:
            proc.kill()
        except OSError:
            pass

    timer = threading.Timer(timeout_s, _on_timeout)
    timer.daemon = True
    timer.start()

    log_buffer = bytearray()

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(65536)
                if not chunk:
                    break
                if len(log_buffer) < _MAX_STDERR_BYTES:
                    keep = _MAX_STDERR_BYTES - len(log_buffer)
                    log_buffer.extend(chunk[:keep])
        except (OSError, ValueError):
            pass

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    frame_size = probe_w * probe_h
    frames: list[Any] = []
    truncated = False
    assert proc.stdout is not None
    try:
        while True:
            try:
                buf = proc.stdout.read(frame_size)
            except (OSError, ValueError):
                break
            if not buf:
                break
            if len(buf) < frame_size:
                parts = [buf]
                remaining = frame_size - len(buf)
                while remaining > 0:
                    more = proc.stdout.read(remaining)
                    if not more:
                        break
                    parts.append(more)
                    remaining -= len(more)
                buf = b"".join(parts)
                if len(buf) < frame_size:
                    truncated = True
                    break
            frames.append(np.frombuffer(buf, dtype=np.uint8).reshape(probe_h, probe_w).copy())
        try:
            proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=15.0)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
    finally:
        timer.cancel()
        stderr_thread.join(timeout=5.0)
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                pass

    if timed_out:
        raise MediaError(f"Local sampling of '{source.name}' timed out before it could finish.")
    if truncated:
        raise CorruptMediaError(f"The decoded probe stream from '{source.name}' was incomplete.")
    if proc.returncode not in (0, None):
        if not frames:
            raise CorruptMediaError(f"Local sampling could not decode '{source.name}'.")
        raise CorruptMediaError(f"Local sampling stopped while decoding '{source.name}'.")

    raw_log = bytes(log_buffer)
    lines = raw_log.splitlines()
    selected_lines = [line for line in lines if b"pts_time:" in line and b"showinfo" in line]
    if not selected_lines:
        selected_lines = [line for line in lines if b"pts_time:" in line]
    raw_pts: list[float] = []
    for line in selected_lines:
        match = _SHOWINFO_PTS_RE.search(line)
        if match:
            try:
                raw_pts.append(float(match.group(1)))
            except ValueError:
                continue
    if not frames:
        return [], []
    if len(raw_pts) != len(frames):
        raise MediaError(
            f"Local sampling could not match frame timestamps for '{source.name}'."
        )

    normalized: list[int] = []
    previous_ms = -1
    for raw_time in raw_pts:
        relative_ms = round_ms((raw_time - baseline_offset) * 1000.0)
        ms = max(0, relative_ms)
        if ms < previous_ms:
            ms = previous_ms
        previous_ms = ms
        normalized.append(ms)
    return normalized, frames


# ---------------------------------------------------------------------------
# Per-frame analysis and selection
# ---------------------------------------------------------------------------


def _phash_int(frame: Any, np: Any, cv2: Any) -> int:
    """64-bit DCT perceptual hash implemented locally with OpenCV."""
    resized = cv2.resize(frame, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(resized)
    low = dct[:8, :8]
    median = float(np.median(low))
    bits = (low > median).flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | (1 if bool(bit) else 0)
    return value


def _hamming(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def _thumb_diff(left: Any, right: Any, np: Any) -> float:
    return float(np.abs(left.astype(np.int16) - right.astype(np.int16)).mean()) / 255.0


def _add_reason(reasons: dict[int, str], index: int, reason: str) -> None:
    current = reasons.get(index)
    if current is None or _REASON_PRIORITY[reason] > _REASON_PRIORITY[current]:
        reasons[index] = reason


def _analyze_span_samples(
    samples: Sequence[tuple[int, Any]],
    *,
    is_first_span_with_samples: bool,
    np: Any,
    cv2: Any,
) -> list[FrameCandidate]:
    if not samples:
        return []
    points = [pts for pts, _ in samples]
    frames = [frame for _, frame in samples]
    count = len(samples)

    phashes: list[int] = []
    thumbs: list[Any] = []
    coarse: list[float] = [0.0] * count
    tile: list[float] = [0.0] * count
    for index, frame in enumerate(frames):
        phashes.append(_phash_int(frame, np, cv2))
        thumbs.append(cv2.resize(frame, (16, 16), interpolation=cv2.INTER_AREA))
        if index == 0:
            continue
        history = frames[max(0, index - ROLLING_WINDOW) : index]
        stack = np.stack(history)
        median = np.median(stack, axis=0).astype(np.float32)
        diff = np.abs(frame.astype(np.float32) - median)
        coarse[index] = round(float(diff.mean()) / 255.0, 6)
        tiles = cv2.resize(diff, (TILE_COLS, TILE_ROWS), interpolation=cv2.INTER_AREA)
        tile[index] = round(float(tiles.max()) / 255.0, 6)

    meaningful = [
        index > 0
        and (coarse[index] >= COARSE_CHANGE_THRESHOLD or tile[index] >= TILE_CHANGE_THRESHOLD)
        for index in range(count)
    ]

    reasons: dict[int, str] = {}
    retained: list[int] = []
    retained_set: set[int] = set()

    def retain(index: int) -> None:
        if index in retained_set:
            return
        retained_set.add(index)
        bisect.insort(retained, index)

    # Span boundary anchors.
    _add_reason(reasons, 0, "initial" if is_first_span_with_samples else "span_start")
    retain(0)
    if count > 1:
        _add_reason(reasons, count - 1, "span_end")
        retain(count - 1)

    # Periodic coverage: keep a frame once >= PERIODIC_TARGET_MS has elapsed.
    last_periodic_pts = points[0]
    for index in range(1, count):
        if points[index] - last_periodic_pts >= PERIODIC_TARGET_MS:
            _add_reason(reasons, index, "periodic")
            retain(index)
            last_periodic_pts = points[index]

    # Meaningful changes with pHash dedupe in a short neighborhood.
    for index in range(1, count):
        if not meaningful[index]:
            continue
        duplicate = False
        neighbor_position = len(retained) - 1
        # Retained indices are in ascending PTS order (samples are chronological).
        while neighbor_position >= 0:
            other = retained[neighbor_position]
            distance_ms = points[index] - points[other]
            if distance_ms > DEDUPE_NEIGHBORHOOD_MS:
                break
            if other != index and distance_ms >= 0:
                if (
                    _hamming(phashes[index], phashes[other]) <= PHASH_MAX_HAMMING
                    and _thumb_diff(thumbs[index], thumbs[other], np) <= NEAR_IDENTICAL_THUMB_MAX
                ):
                    duplicate = True
                    break
            neighbor_position -= 1
        if duplicate:
            continue
        _add_reason(reasons, index, "change")
        retain(index)
        previous = index - 1
        if previous >= 0:
            _add_reason(reasons, previous, "pre_change")
            retain(previous)

    candidates: list[FrameCandidate] = []
    for index in sorted(reasons, key=lambda i: points[i]):
        if index not in retained_set:
            continue
        candidate = FrameCandidate(
            pts_ms=int(points[index]),
            frame_hash=hashlib.sha256(frames[index].tobytes()).hexdigest(),
            phash=f"{phashes[index]:016x}",
            retained_reason=reasons[index],
            tile_change=float(tile[index]),
            coarse_change=float(coarse[index]),
        )
        candidates.append(candidate)
    candidates.sort(key=lambda item: item.pts_ms)
    return candidates


def _partition_samples_by_span(
    included: Sequence[TimeRange],
    pts_ms: Sequence[int],
    frames: Sequence[Any],
) -> list[list[tuple[int, Any]]]:
    """Assign normalized samples to included spans; drop any outside them."""
    buckets: list[list[tuple[int, Any]]] = [[] for _ in included]
    seen_pts: set[int] = set()
    span_index = 0
    for pts, frame in zip(pts_ms, frames):
        while span_index < len(included) and pts >= included[span_index].end_ms:
            span_index += 1
        if span_index >= len(included):
            break
        span = included[span_index]
        if span.start_ms <= pts < span.end_ms:
            if pts in seen_pts:
                continue
            seen_pts.add(pts)
            buckets[span_index].append((pts, frame))
    return buckets


def _analyze_probe_samples(
    samples: Sequence[tuple[int, Any]],
    *,
    is_first_span_with_samples: bool,
) -> list[FrameCandidate]:
    np, cv2 = _vision()
    return _analyze_span_samples(
        samples,
        is_first_span_with_samples=is_first_span_with_samples,
        np=np,
        cv2=cv2,
    )


# ---------------------------------------------------------------------------
# Public sampler
# ---------------------------------------------------------------------------


def sample_media(
    media_path: str | Path,
    duration_ms: int,
    included_spans: Sequence[Any] | None,
    max_requests: int,
    concurrency: int = CONCURRENCY,
) -> SamplingResult:
    """Run the adaptive local pass and pack provider windows.

    Parameters
    ----------
    media_path:
        Original local video.  Decoded low-resolution, never modified.
    duration_ms:
        Recording duration in milliseconds (normally ``probe_media().duration_ms``).
    included_spans:
        Authoritative half-open included intervals as ``TimeRange`` objects,
        mappings or ``(start, end)`` pairs.  ``None`` or empty means the whole
        recording.  Excluded time is never sampled.
    max_requests:
        Hard ceiling for outbound provider requests.  20% (``floor(cap*0.2)``)
        is reserved for refinement and excluded from window planning.
    concurrency:
        Provider concurrency constant for planning parity (default 2).  The
        local pass itself is a single decode process.

    Returns
    -------
    SamplingResult
        ``candidates`` are all locally retained frames across included spans
        (ordered by PTS, with pHash, probe-frame hash, change metrics and
        retention reason).  ``windows`` are the budgeted provider windows;
        ``total_candidate_frames`` is ``len(candidates)``.  When the budget
        cannot cover everything, ``unscanned_spans`` lists the uncovered part
        of the included spans and ``warning`` explains it.

    Raises
    ------
    MediaError subclasses
        :class:`CorruptMediaError` if decoding fails,
        :class:`InvalidMediaRequestError` for bad arguments and
        :class:`DependencyError` if FFmpeg/ffprobe are missing.
    """
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms <= 0:
        raise InvalidMediaRequestError("duration_ms must be a positive integer.")
    if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
        raise InvalidMediaRequestError("max_requests must be an integer >= 1.")
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise InvalidMediaRequestError("concurrency must be a positive integer.")

    source = validate_source_file(media_path)
    included = inclusive_spans(included_spans, duration_ms)
    excluded = complement_spans(included, duration_ms)
    details = media_details(source)
    baseline = _baseline_offset(source, details)
    probe_w, probe_h = _probe_dimensions(details)

    pts_list, frames = _decode_probe_samples(
        source,
        details,
        included,
        baseline,
        probe_w,
        probe_h,
    )
    buckets = _partition_samples_by_span(included, pts_list, frames)
    del frames

    candidates: list[FrameCandidate] = []
    for bucket in buckets:
        if not bucket:
            continue
        span_candidates = _analyze_probe_samples(
            bucket,
            is_first_span_with_samples=not candidates,
        )
        candidates.extend(span_candidates)
    candidates.sort(key=lambda item: item.pts_ms)

    packing = pack_windows(
        candidates,
        included,
        duration_ms,
        max_requests,
        concurrency=concurrency,
    )
    return SamplingResult(
        sampler_version=DEFAULT_SAMPLER_VERSION,
        duration_ms=duration_ms,
        included_spans=included,
        excluded_spans=excluded,
        candidates=candidates,
        windows=packing.windows,
        unscanned_spans=packing.unscanned_spans,
        total_candidate_frames=len(candidates),
        planned_requests=packing.planned_requests,
        refinement_estimate=packing.refinement_estimate,
        refinement_reserve=packing.refinement_reserve,
        hard_cap=max_requests,
        warning=packing.warning,
    )


# Compatibility aliases used by existing service/cli discovery helpers.
plan_sampling = sample_media
sample_and_plan = sample_media
build_sampling = sample_media
run_sampler = sample_media
sample_local = sample_media


def pack_windows_json(
    candidates: Sequence[Any] | None,
    included_spans: Sequence[Any] | None,
    duration_ms: int,
    max_requests: int,
    **kwargs: Any,
) -> dict[str, Any]:
    """JSON-friendly view of :func:`pack_windows` for diagnostics/tests."""
    result = pack_windows(candidates, included_spans, duration_ms, max_requests, **kwargs)
    return {
        "included_spans": [span.model_dump() for span in result.included_spans],
        "excluded_spans": [span.model_dump() for span in result.excluded_spans],
        "windows": [window.model_dump() for window in result.windows],
        "unscanned_spans": [span.model_dump() for span in result.unscanned_spans],
        "planned_requests": result.planned_requests,
        "planned_frames": result.planned_frames,
        "hard_cap": result.hard_cap,
        "refinement_reserve": result.refinement_reserve,
        "refinement_estimate": result.refinement_estimate,
        "warning": result.warning,
    }


# Re-export for ``takefork.providers.pipeline`` which imports it from here.
from .frames import extract_frame_jpeg  # noqa: E402  (re-export after definitions)

__all__ = [
    "CONCURRENCY",
    "PROBE_MAX_SIDE",
    "SAMPLE_INTERVAL_MS",
    "ROLLING_WINDOW",
    "COARSE_CHANGE_THRESHOLD",
    "TILE_CHANGE_THRESHOLD",
    "PHASH_MAX_HAMMING",
    "DEDUPE_NEIGHBORHOOD_MS",
    "PERIODIC_TARGET_MS",
    "PERIODIC_MAX_GAP_MS",
    "WINDOW_MAX_MS",
    "WINDOW_MAX_FRAMES",
    "REFINEMENT_RESERVE_FRACTION",
    "PackingResult",
    "pack_windows",
    "pack_windows_json",
    "sample_media",
    "plan_sampling",
    "sample_and_plan",
    "build_sampling",
    "run_sampler",
    "sample_local",
    "extract_frame_jpeg",
]
