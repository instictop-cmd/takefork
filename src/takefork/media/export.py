"""Frame-accurate silent clip rendering from the original recording.

``render_clip(original, start_ms, end_ms, destination, overwrite=False,
probe=None)`` renders the half-open source range ``[start_ms, end_ms)`` to a
silent, browser-compatible H.264/yuv420p MP4 with ``faststart`` metadata.

Accuracy strategy
-----------------
* Times are TakeFork's normalized presentation timestamps (milliseconds
  relative to the first displayed frame).  Source files whose container
  timeline differs (nonzero ``start_time`` or delayed video relative to
  audio) are converted using the actual first video frame PTS.
* FFmpeg seeks near ``start_ms`` for speed (bounded pre-roll), then a
  ``trim`` filter selects exactly the frames whose normalized millisecond
  timestamp lies in ``[start_ms, end_ms)`` using the half-up millisecond
  rounding rule of :mod:`takefork.media.timebase`.  ``setpts=PTS-STARTPTS``
  rebases the output to zero while preserving VFR intervals.  This is a full
  re-encode at the boundaries, never a keyframe stream copy.
* Rotation metadata is applied (FFmpeg auto-rotation) and the output carries
  no rotation matrix.  Non-square pixels are normalized to square pixels and
  odd dimensions are padded to even sizes for H.264.
* Audio, subtitle and data tracks plus source metadata are omitted.
* Output goes to a same-directory temp file, is probed, and is atomically
  published.  Existing destinations are refused unless ``overwrite=True``;
  no temp files leak on failure.

Call compatibility
------------------
The documented signature is ``render_clip(original, start_ms, end_ms,
destination, *, overwrite=False, probe=None)``.  For integration with current
service/CLI adapters, ``source=...`` may replace the first argument and the
legacy positional order ``(source, destination, start_ms, end_ms)`` is also
recognized.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from takefork.core.models import ProbeResult

from .errors import CollisionError, InvalidMediaRequestError, MediaError, RenderError
from .probe import MediaDetails, media_details, probe_media
from .timebase import frame_timeline, timestamp_offset_seconds
from .tools import (
    base_ffmpeg_args,
    make_temp_path,
    publish_temp,
    require_ffmpeg,
    run_tool,
    validate_source_file,
)

#: Pre-roll before the requested start used for fast input seeking (seconds).
#: Larger than the 0.5 ms normalization boundary plus timestamp rounding.
SEEK_PREROLL_S = 0.020
#: Half of the half-up millisecond boundary (seconds).
_ROUND_BOUNDARY_S = 0.0005


@dataclass(frozen=True)
class RenderedClip:
    """Result of :func:`render_clip` after probing the final file."""

    path: Path
    start_ms: int
    end_ms: int
    duration_ms: int
    sha256: str
    size_bytes: int
    width: int
    height: int

    @property
    def duration(self) -> int:
        """Alias for ``duration_ms``."""
        return self.duration_ms

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "duration_ms": self.duration_ms,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "width": self.width,
            "height": self.height,
        }


def _resolve_arguments(
    original: str | os.PathLike[str] | None,
    start_ms: Any,
    end_ms: Any,
    destination: str | os.PathLike[str] | None,
    source: str | os.PathLike[str] | None,
) -> tuple[Path, int, int, Path]:
    if original is None:
        original = source
    if original is None:
        raise InvalidMediaRequestError("An original media path is required.")
    # Legacy positional order: render_clip(source, destination, start_ms, end_ms)
    if isinstance(start_ms, (str, os.PathLike)):
        legacy_destination = start_ms
        legacy_start = end_ms
        legacy_end = destination
        if (
            isinstance(legacy_start, bool)
            or not isinstance(legacy_start, int)
            or isinstance(legacy_end, bool)
            or not isinstance(legacy_end, int)
        ):
            raise InvalidMediaRequestError("start_ms and end_ms must be integers.")
        start_value, end_value, dest_value = legacy_start, legacy_end, legacy_destination
    else:
        start_value, end_value, dest_value = start_ms, end_ms, destination
    if dest_value is None or isinstance(dest_value, bool):
        raise InvalidMediaRequestError("A destination path is required.")
    if isinstance(start_value, bool) or not isinstance(start_value, int):
        raise InvalidMediaRequestError("start_ms must be an integer.")
    if isinstance(end_value, bool) or not isinstance(end_value, int):
        raise InvalidMediaRequestError("end_ms must be an integer.")
    if start_value < 0 or end_value <= start_value:
        raise InvalidMediaRequestError("Clip range must satisfy 0 <= start_ms < end_ms.")
    return Path(original), start_value, end_value, Path(dest_value)


def _dimension_filter(details: MediaDetails) -> tuple[str | None, int, int]:
    """Return ``(filter_or_none, output_width, output_height)`` for export.

    Displayed dimensions (rotation applied) are kept; SAR is normalized to
    square pixels for anamorphic input; odd dimensions are padded by up to
    one pixel so H.264 yuv420p is always even-sized without cropping.
    """
    sar_num, sar_den = details.sar
    if (sar_num, sar_den) != (1, 1):
        disp_w = details.width * (sar_num / sar_den)
        disp_h = float(details.height)
        out_w = max(2, 2 * int(round(disp_w / 2.0)))
        out_h = max(2, 2 * int(round(disp_h / 2.0)))
        return f"scale={out_w}:{out_h}:flags=bicubic,setsar=1", out_w, out_h
    if details.width % 2 or details.height % 2:
        out_w = details.width + (details.width % 2)
        out_h = details.height + (details.height % 2)
        return "pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0:color=black", out_w, out_h
    return None, details.width, details.height


def _duration_tolerance_ms(
    source: Path,
    details: MediaDetails,
    start_ms: int,
    end_ms: int,
) -> float:
    frame_ms = 50.0
    if details.fps is not None and details.fps > 0 and math.isfinite(details.fps):
        frame_ms = 1000.0 / details.fps
    if details.vfr:
        try:
            timeline = frame_timeline(source)
            for index, frame in enumerate(timeline.frames):
                if start_ms - 1 <= frame.pts_ms < end_ms + 1:
                    span_start, span_end = timeline.frame_span_ms(index)
                    frame_ms = max(frame_ms, float(span_end - span_start))
        except Exception:  # noqa: BLE001 - tolerance still has the 50 ms floor
            pass
    return max(frame_ms, 50.0)


def render_clip(
    original: str | os.PathLike[str] | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    destination: str | os.PathLike[str] | None = None,
    *,
    overwrite: bool = False,
    probe: ProbeResult | None = None,
    source: str | os.PathLike[str] | None = None,
) -> RenderedClip:
    """Render ``[start_ms, end_ms)`` from the original as a silent MP4.

    Parameters
    ----------
    original:
        Original local video (never the review proxy).
    start_ms, end_ms:
        Half-open source range in normalized milliseconds, validated to lie
        within ``[0, duration_ms]``.
    destination:
        Output MP4 path.  Parent directories are created.  An existing file
        raises :class:`CollisionError` unless ``overwrite=True``.
    overwrite:
        Explicitly allow replacing an existing destination file.
    probe:
        Optional pre-computed probe of ``original`` (compatibility hint; the
        source is still verified through the bounded probe cache).
    source:
        Keyword alias for ``original`` used by integration callers.

    Returns
    -------
    RenderedClip
        Path, range, probed duration, SHA-256, size and dimensions of the
        final file.  The file is published atomically only after probing.

    Raises
    ------
    InvalidMediaRequestError, CollisionError, RenderError, CorruptMediaError,
    UnsupportedMediaError, DependencyError
        All carry sanitized user-facing messages.
    """
    original_path, start_value, end_value, dest = _resolve_arguments(
        original, start_ms, end_ms, destination, source
    )
    if probe is not None and not isinstance(probe, ProbeResult):
        try:
            ProbeResult.model_validate(probe)
        except Exception as exc:  # noqa: BLE001
            raise InvalidMediaRequestError("The supplied probe result was invalid.") from exc

    source_path = validate_source_file(original_path)
    details = media_details(source_path)
    if end_value > details.duration_ms:
        raise InvalidMediaRequestError(
            f"Clip range ends at {end_value} ms, beyond the source duration of "
            f"{details.duration_ms} ms."
        )
    if os.path.lexists(dest):
        if dest.is_dir():
            raise CollisionError(f"The destination '{dest.name}' is a directory.")
        if not overwrite:
            raise CollisionError(
                f"The file '{dest.name}' already exists. Choose a new destination or allow replacement."
            )
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RenderError(
            f"The destination folder for '{dest.name}' could not be created."
        ) from exc

    offset = timestamp_offset_seconds(source_path, details.start_time_s)
    start_boundary = (start_value - 0.5) / 1000.0
    end_boundary = (end_value - 0.5) / 1000.0
    desired_seek = offset + start_boundary - SEEK_PREROLL_S
    seek_s = max(0.0, desired_seek)
    trim_start = max(0.0, offset + start_boundary - seek_s)
    trim_end = offset + end_boundary - seek_s
    if trim_end <= trim_start:
        raise InvalidMediaRequestError("The requested clip range is too short to render.")

    dim_filter, expected_w, expected_h = _dimension_filter(details)
    filters = [
        f"trim=start={trim_start:.9f}:end={trim_end:.9f}",
        "setpts=PTS-STARTPTS",
    ]
    if dim_filter:
        filters.append(dim_filter)
    video_filter = ",".join(filters)

    ffmpeg = require_ffmpeg()
    args = base_ffmpeg_args(ffmpeg) + [
        "-y",
        "-ss",
        f"{seek_s:.9f}",
        "-i",
        str(source_path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-vf",
        video_filter,
        "-fps_mode",
        "passthrough",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-bf",
        "0",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
    ]
    timeout = max(120.0, min(1800.0, (details.duration_ms / 1000.0) * 4.0))
    temp = make_temp_path(dest, prefix=".takefork-clip-", suffix=".mp4")
    try:
        args.append(str(temp))
        proc = run_tool(
            args,
            timeout=timeout,
            check=False,
            error_cls=RenderError,
            error_message=f"The clip from '{source_path.name}' could not be rendered.",
        )
        if proc.returncode != 0:
            raise RenderError(f"The clip from '{source_path.name}' could not be rendered.")
        if not temp.is_file() or temp.stat().st_size <= 0:
            raise RenderError(f"The rendered clip from '{source_path.name}' was empty.")
        try:
            clip_probe = probe_media(temp)
        except MediaError as exc:
            raise RenderError(
                f"The rendered clip from '{source_path.name}' could not be verified."
            ) from exc
        if (
            clip_probe.video_codec != "h264"
            or clip_probe.container != "mp4"
            or clip_probe.audio_present
            or clip_probe.rotation != 0
        ):
            raise RenderError(
                f"The rendered clip from '{source_path.name}' was not a silent H.264 MP4."
            )
        if clip_probe.width != expected_w or clip_probe.height != expected_h:
            raise RenderError(
                f"The rendered clip from '{source_path.name}' had unexpected dimensions."
            )
        expected_ms = end_value - start_value
        tolerance = _duration_tolerance_ms(source_path, details, start_value, end_value)
        if abs(clip_probe.duration_ms - expected_ms) > tolerance + 1.0:
            raise RenderError(
                f"The rendered clip duration did not match the requested range for '{source_path.name}'."
            )
        clip = RenderedClip(
            path=dest,
            start_ms=start_value,
            end_ms=end_value,
            duration_ms=clip_probe.duration_ms,
            sha256=clip_probe.sha256,
            size_bytes=clip_probe.size_bytes,
            width=clip_probe.width,
            height=clip_probe.height,
        )
        publish_temp(temp, dest, overwrite=overwrite)
        temp = None  # type: ignore[assignment]
        return clip
    finally:
        if temp is not None:
            try:
                Path(temp).unlink(missing_ok=True)
            except OSError:
                pass


# Compatibility aliases discovered by other modules.
render_output = render_clip
render_export_clip = render_clip

__all__ = [
    "SEEK_PREROLL_S",
    "RenderedClip",
    "render_clip",
    "render_output",
    "render_export_clip",
]
