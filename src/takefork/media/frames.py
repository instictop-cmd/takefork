"""Frame-accurate JPEG extraction from the original recording.

Semantics
---------
:func:`extract_frame_jpeg` returns the **nearest decoded frame** to
``pts_ms`` using the source's real presentation timestamps (from
:func:`takefork.media.timebase.frame_timeline`), not a frame index or nominal
FPS.  Ties choose the earlier frame.  A target before the first frame selects
the first frame; a target past the last frame selects the last frame.  FFmpeg
then performs an accurate seek to that frame and emits a display-oriented
JPEG (rotation metadata applied via FFmpeg auto-rotation, non-square pixels
normalized when scaling).

The function is safe for arbitrary user paths: arguments are passed as an
argv array, no shell is used, and only local file protocols are permitted.
"""

from __future__ import annotations

from pathlib import Path

from .errors import InvalidMediaRequestError, RenderError
from .probe import media_details
from .timebase import FrameTimeline, frame_timeline, timestamp_offset_seconds
from .tools import (
    atomic_write_bytes,
    base_ffmpeg_args,
    require_ffmpeg,
    run_tool,
    validate_source_file,
)


def _validate_pts(pts_ms: int) -> int:
    if isinstance(pts_ms, bool) or not isinstance(pts_ms, int):
        raise InvalidMediaRequestError("pts_ms must be an integer number of milliseconds.")
    if pts_ms < 0:
        raise InvalidMediaRequestError("pts_ms must not be negative.")
    return pts_ms


def _validate_max_width(max_width: int | None) -> int | None:
    if max_width is None:
        return None
    if isinstance(max_width, bool) or not isinstance(max_width, int) or max_width < 1:
        raise InvalidMediaRequestError("max_width must be a positive integer.")
    if max_width > 8192:
        raise InvalidMediaRequestError("max_width is too large.")
    return max_width


def _jpeg_quality(value: int | float) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMediaRequestError("quality must be a number between 1 and 100.")
    if not (1 <= value <= 100):
        raise InvalidMediaRequestError("quality must be between 1 and 100.")
    # FFmpeg mjpeg qscale: 2 (best) .. 31 (worst).
    return max(2, min(31, int(round(31 - (float(value) / 100.0) * 29))))


def _seek_seconds(timeline: FrameTimeline, index: int) -> float:
    """Timestamp just inside the chosen frame's display interval.

    FFmpeg accurate input seeking returns the first frame whose PTS is at or
    after the seek timestamp.  Seeking to the midpoint between the previous
    distinct PTS and this frame's PTS lands squarely on this frame regardless
    of variable frame rate.
    """
    frames = timeline.frames
    current = frames[index].relative_seconds
    if current <= 0.0:
        return 0.0
    prev = 0.0
    for j in range(index - 1, -1, -1):
        candidate = frames[j].relative_seconds
        if candidate < current:
            prev = candidate
            break
    seek = (prev + current) / 2.0
    # Keep a tiny margin away from exact timestamps to dodge float rounding
    # in FFmpeg's rational conversion while remaining inside (prev, current].
    span = current - prev
    margin = min(span * 0.25, 0.0005)
    seek = current - margin if span > 0 else current
    return max(0.0, seek)


def _extract(
    media_path: str | Path,
    pts_ms: int,
    *,
    max_width: int | None,
    quality: int | float,
) -> bytes:
    target = _validate_pts(pts_ms)
    width_limit = _validate_max_width(max_width)
    qscale = _jpeg_quality(quality)
    source = validate_source_file(media_path)
    details = media_details(source)
    timeline = frame_timeline(source)

    index = timeline.nearest_index(target)
    relative_seek = _seek_seconds(timeline, index)
    # FFmpeg input seeking is relative to the container's start_time, while
    # TakeFork timestamps are relative to the first displayed video frame.
    offset = timestamp_offset_seconds(source, details.start_time_s)
    if index == 0 and offset > 0:
        seek_s = max(0.0, offset - 0.0005)
    else:
        seek_s = max(0.0, offset + relative_seek)

    disp_w = details.width * details.sar[0] / details.sar[1]
    disp_h = float(details.height)
    scale = 1.0
    if width_limit is not None and disp_w > width_limit:
        scale = width_limit / disp_w
    out_w = max(1, int(round(disp_w * scale)))
    out_h = max(1, int(round(disp_h * scale)))
    needs_filter = (
        width_limit is not None
        and (out_w != details.width or out_h != details.height)
    ) or details.sar != (1, 1)

    ffmpeg = require_ffmpeg()
    args = base_ffmpeg_args(ffmpeg) + [
        "-ss",
        f"{seek_s:.9f}",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-dn",
    ]
    if needs_filter:
        args += [
            "-vf",
            f"scale={out_w}:{out_h}:flags=bicubic,setsar=1",
        ]
    args += [
        "-c:v",
        "mjpeg",
        "-q:v",
        str(qscale),
        "-f",
        "image2pipe",
        "pipe:1",
    ]
    proc = run_tool(
        args,
        timeout=60.0,
        check=False,
        error_cls=RenderError,
        error_message=f"A frame could not be extracted from '{source.name}'.",
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RenderError(f"A frame could not be extracted from '{source.name}' at {target} ms.")
    if not proc.stdout.startswith(b"\xff\xd8"):
        raise RenderError(f"The extracted frame from '{source.name}' was not a valid JPEG.")
    return proc.stdout


def extract_frame_jpeg(
    media_path: str | Path,
    pts_ms: int,
    max_width: int | None = None,
    quality: int = 85,
    *,
    width: int | None = None,
) -> bytes:
    """Decode and return a JPEG of the frame nearest ``pts_ms``.

    Parameters
    ----------
    media_path:
        Original local video.  Nothing is written beside it.
    pts_ms:
        Target presentation time in milliseconds relative to the first
        displayed frame.  Values past the end clamp to the last frame.
    max_width:
        Optional maximum output width; the frame is never upscaled.  Aspect
        ratio is preserved and rotation is applied before scaling.
    quality:
        JPEG quality 1-100 (default 85).
    width:
        Keyword alias for ``max_width`` used by some service adapters.

    Returns JPEG bytes.  Raises :class:`~takefork.media.errors.MediaError`
    subclasses with sanitized messages on failure.
    """
    if width is not None:
        if max_width is not None and max_width != width:
            raise InvalidMediaRequestError("Specify either max_width or width, not both.")
        max_width = width
    return _extract(media_path, pts_ms, max_width=max_width, quality=quality)


def extract_frame_jpeg_file(
    media_path: str | Path,
    pts_ms: int,
    destination: str | Path,
    *,
    max_width: int | None = None,
    quality: int = 85,
    overwrite: bool = False,
) -> Path:
    """Write the nearest frame's JPEG to ``destination`` atomically.

    Returns the destination path.  With ``overwrite=False`` (default) an
    existing destination raises :class:`~takefork.media.errors.CollisionError`.
    """
    dest = Path(destination)
    data = extract_frame_jpeg(media_path, pts_ms, max_width=max_width, quality=quality)
    return atomic_write_bytes(dest, data, overwrite=overwrite)


__all__ = ["extract_frame_jpeg", "extract_frame_jpeg_file"]
