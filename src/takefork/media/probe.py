"""Decode-validated media probing via ffprobe/ffmpeg.

``probe_media(path)`` is the public entry point used by preflight and review.
It never trusts a file extension: ffprobe identifies streams, then ffmpeg
actually decodes the first video frame.  All paths are passed as argv items
with only the local ``file`` protocol permitted.

Coordinate conventions
----------------------
* ``ProbeResult.width`` / ``height`` are the *displayed* pixel dimensions:
  rotation metadata from the container is applied (a 1920x1080 phone video
  with a portrait display matrix reports 1080x1920).
* ``ProbeResult.rotation`` is the normalized clockwise rotation in degrees
  (0, 90, 180 or 270) needed to show the raw stored frames upright.  ffprobe
  reports display-matrix rotation counter-clockwise, so this value is its
  negation modulo 360.  Frames returned by :mod:`takefork.media.frames`,
  proxies and exports are already display-oriented (FFmpeg auto-rotation).
* ``duration_ms`` is the container duration rounded to integer milliseconds
  and ``sha256`` is computed by streaming the file bytes.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from takefork.core.models import ProbeResult

from .errors import (
    CorruptMediaError,
    MediaError,
    UnsupportedMediaError,
)
from .tools import (
    DEFAULT_PROBE_TIMEOUT,
    base_ffmpeg_args,
    base_ffprobe_args,
    require_ffmpeg,
    require_ffprobe,
    run_tool,
    sha256_file,
    validate_source_file,
)

# Browsers play these combinations directly from a plain <video> element.
_DIRECT_VIDEO_CODECS = {
    "mp4": {"h264"},
    "webm": {"vp8", "vp9", "av1"},
}
_DIRECT_AUDIO_CODECS = {
    "mp4": {"aac", "mp3"},
    "webm": {"opus", "vorbis"},
}
_DIRECT_PIX_FMTS = {"yuv420p", "yuvj420p", "nv12"}

_SAR_RE = re.compile(r"^(\d+):(\d+)$")


@dataclass(frozen=True)
class MediaDetails:
    """Internal, cached probe details shared by probe/frames/export/proxy."""

    source: str
    duration_ms: int
    raw_width: int
    raw_height: int
    width: int
    height: int
    rotation: int
    sar: tuple[int, int]
    fps: float | None
    video_codec: str | None
    pix_fmt: str | None
    audio_codec: str | None
    audio_present: bool
    container: str | None
    format_name: str
    size_bytes: int
    sha256: str
    playback_direct: bool
    warnings: list[str] = field(default_factory=list)
    video_stream_index: int = 0
    vfr: bool = False
    start_time_s: float = 0.0

    def probe_result(self) -> ProbeResult:
        return ProbeResult(
            duration_ms=self.duration_ms,
            width=self.width,
            height=self.height,
            fps=self.fps,
            rotation=self.rotation,
            video_codec=self.video_codec,
            audio_codec=self.audio_codec,
            audio_present=self.audio_present,
            container=self.container,
            size_bytes=self.size_bytes,
            sha256=self.sha256,
            has_video=True,
            playback_direct=self.playback_direct,
            warnings=list(self.warnings),
        )


def _parse_fraction(value: Any) -> float | None:
    if not isinstance(value, str) or not value or value in {"0/0", "N/A"}:
        return None
    try:
        if "/" in value:
            num_s, den_s = value.split("/", 1)
            num, den = float(num_s), float(den_s)
            if den == 0:
                return None
            result = num / den
        else:
            result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or result <= 0:
        return None
    return result


def _parse_sar(value: Any) -> tuple[int, int]:
    if not isinstance(value, str):
        return (1, 1)
    match = _SAR_RE.match(value.strip())
    if not match:
        return (1, 1)
    num, den = int(match.group(1)), int(match.group(2))
    if num <= 0 or den <= 0:
        return (1, 1)
    return (num, den)


def _parse_seconds(value: Any) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _stream_rotation_clockwise(stream: dict[str, Any]) -> tuple[int, bool]:
    """Return ``(clockwise_degrees, was_non_right_angle)``.

    Display-matrix ``rotation`` from ffprobe is counter-clockwise, so the
    clockwise display rotation is its negation.  Older files may carry a
    ``rotate`` tag instead, which is interpreted as clockwise degrees.
    """
    raw: float | None = None
    source = "none"
    for side_data in stream.get("side_data_list") or []:
        if isinstance(side_data, dict) and "rotation" in side_data:
            try:
                candidate = float(side_data["rotation"])
            except (TypeError, ValueError):
                continue
            if math.isfinite(candidate):
                raw = candidate
                source = "side_data"
                break
    if raw is None:
        tags = stream.get("tags") or {}
        if isinstance(tags, dict) and tags.get("rotate") is not None:
            try:
                candidate = float(tags["rotate"])
            except (TypeError, ValueError):
                candidate = None
            if candidate is not None and math.isfinite(candidate):
                raw = candidate
                source = "tag"
    if raw is None:
        return 0, False
    clockwise = (-raw if source == "side_data" else raw) % 360.0
    snapped = int(round(clockwise / 90.0) * 90) % 360
    if abs(clockwise - snapped) > 1.0 and abs(clockwise - snapped) < 359.0:
        # Non-right-angle matrices are preserved by FFmpeg auto-rotation but
        # represented as the nearest right angle in the integer contract.
        return snapped, True
    return snapped, False


def _matroska_doctype(source: Path) -> str | None:
    """Read the EBML DocType header to tell WebM from generic Matroska."""
    try:
        with open(source, "rb") as handle:
            head = handle.read(64)
    except OSError:
        return None
    lowered = head.lower()
    if b"webm" in lowered:
        return "webm"
    if b"matroska" in lowered:
        return "matroska"
    return None


def _normalize_container(format_name: str, source: Path | None = None) -> str | None:
    tokens = [token.strip().lower() for token in format_name.split(",") if token.strip()]
    if not tokens:
        return None
    if "webm" in tokens or "matroska" in tokens:
        if source is not None:
            doctype = _matroska_doctype(source)
            if doctype:
                return doctype
        return "webm" if "webm" in tokens and len(tokens) == 1 else "matroska"
    if "mp4" in tokens or "m4a" in tokens or "3gp" in tokens or "3g2" in tokens or "mj2" in tokens:
        return "mp4"
    if "mov" in tokens:
        return "mov"
    if "mpegts" in tokens:
        return "mpegts"
    if "avi" in tokens:
        return "avi"
    if "gif" in tokens:
        return "gif"
    if "image2" in tokens:
        return "image2"
    return tokens[0]


def _classify_probe_failure(stderr: str, name: str) -> MediaError:
    low = stderr.lower()
    if any(phrase in low for phrase in ("decoder", "codec")) and any(
        phrase in low for phrase in ("not found", "unsupported", "unknown", "not supported")
    ):
        return UnsupportedMediaError(
            f"The video codec used by '{name}' is not supported by this FFmpeg build."
        )
    if any(
        phrase in low
        for phrase in (
            "invalid data found",
            "moov atom not found",
            "end of file",
            "truncated",
            "partial file",
            "error reading",
            "could not find codec parameters",
            "no such file",
            "permission denied",
            "invalid nal unit",
            "corrupt",
        )
    ):
        return CorruptMediaError(f"The file '{name}' is damaged or is not a readable video.")
    return CorruptMediaError(f"The file '{name}' could not be read as video.")


def _classify_decode_failure(stderr: str, name: str, video_codec: str | None) -> MediaError:
    low = stderr.lower()
    if any(phrase in low for phrase in ("decoder", "codec")) and any(
        phrase in low
        for phrase in ("not found", "unsupported", "unknown", "not supported", "no decoder")
    ):
        codec_text = video_codec or "unknown"
        return UnsupportedMediaError(
            f"The video codec '{codec_text}' in '{name}' is not supported by this FFmpeg build."
        )
    if any(phrase in low for phrase in ("unknown encoder", "not supported")):
        return UnsupportedMediaError(f"The video in '{name}' is not supported.")
    return CorruptMediaError(f"The video '{name}' could not be decoded; the file may be damaged.")


def _fallback_duration_ms(ffprobe: str, source: Path, timeout: float) -> int | None:
    """Find the last displayed frame timestamp when the container omits duration."""
    args = base_ffprobe_args(ffprobe) + [
        "-select_streams",
        "v:0",
        "-show_entries",
        "frame=best_effort_timestamp_time,duration_time",
        "-of",
        "json",
        str(source),
    ]
    proc = run_tool(
        args,
        timeout=timeout,
        check=False,
        error_cls=CorruptMediaError,
        error_message=f"The file '{source.name}' could not be read as video.",
    )
    if proc.returncode != 0:
        raise CorruptMediaError(f"The file '{source.name}' could not be read as video.")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorruptMediaError(f"The file '{source.name}' could not be read as video.") from exc
    best_end = 0.0
    for frame in data.get("frames") or []:
        if not isinstance(frame, dict):
            continue
        pts = _parse_seconds(frame.get("best_effort_timestamp_time"))
        dur = _parse_seconds(frame.get("duration_time")) or 0.0
        if pts is not None:
            best_end = max(best_end, pts + dur)
    if best_end <= 0:
        return None
    return max(1, int(round(best_end * 1000)))


def _decode_check(ffmpeg: str, source: Path, timeout: float, name: str, codec: str | None) -> None:
    """Decode the first video frame; a probe only passes if decoding works."""
    args = base_ffmpeg_args(ffmpeg) + [
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-dn",
        "-f",
        "null",
        "-",
    ]
    proc = run_tool(
        args,
        timeout=min(timeout, 45.0),
        check=False,
        error_cls=CorruptMediaError,
        error_message=f"The video '{name}' could not be decoded.",
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace")
        raise _classify_decode_failure(stderr, name, codec)


@lru_cache(maxsize=64)
def _inspect_cached(source_str: str, mtime_ns: int, size_bytes: int) -> MediaDetails:
    # ``mtime_ns`` is part of the cache key only.
    del mtime_ns
    source = Path(source_str)
    name = source.name
    ffprobe = require_ffprobe()
    ffmpeg = require_ffmpeg()
    timeout = DEFAULT_PROBE_TIMEOUT

    args = base_ffprobe_args(ffprobe) + [
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(source),
    ]
    proc = run_tool(
        args,
        timeout=timeout,
        check=False,
        error_cls=CorruptMediaError,
        error_message=f"The file '{name}' could not be read as video.",
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace")
        raise _classify_probe_failure(stderr, name)
    try:
        payload = json.loads(proc.stdout.decode("utf-8", "replace"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorruptMediaError(f"The file '{name}' could not be read as video.") from exc
    if not isinstance(payload, dict):
        raise CorruptMediaError(f"The file '{name}' could not be read as video.")

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    if not isinstance(streams, list) or not isinstance(fmt, dict):
        raise CorruptMediaError(f"The file '{name}' could not be read as video.")

    video_streams = [
        stream
        for stream in streams
        if isinstance(stream, dict)
        and stream.get("codec_type") == "video"
        and not (stream.get("disposition") or {}).get("attached_pic")
    ]
    if not video_streams:
        raise UnsupportedMediaError(
            f"The file '{name}' has no playable video stream (audio-only or non-video input)."
        )
    stream = video_streams[0]
    video_codec = stream.get("codec_name") or None
    if not video_codec:
        raise UnsupportedMediaError(f"The video stream in '{name}' uses an unsupported codec.")

    raw_width = stream.get("width")
    raw_height = stream.get("height")
    if (
        not isinstance(raw_width, int)
        or not isinstance(raw_height, int)
        or raw_width <= 0
        or raw_height <= 0
    ):
        raise CorruptMediaError(f"The video stream in '{name}' has invalid dimensions.")
    if raw_width > 16384 or raw_height > 16384:
        raise UnsupportedMediaError(
            f"The video dimensions in '{name}' are too large to decode safely."
        )

    rotation, non_right_angle = _stream_rotation_clockwise(stream)
    if rotation in (90, 270):
        width, height = raw_height, raw_width
    else:
        width, height = raw_width, raw_height

    sar = _parse_sar(stream.get("sample_aspect_ratio"))
    avg_fps = _parse_fraction(stream.get("avg_frame_rate"))
    r_fps = _parse_fraction(stream.get("r_frame_rate"))
    fps = avg_fps if avg_fps is not None else r_fps
    vfr = False
    if avg_fps is not None and r_fps is not None:
        if abs(avg_fps - r_fps) / max(avg_fps, r_fps) > 0.05:
            vfr = True

    audio_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"]
    audio_present = bool(audio_streams)
    audio_codec = None
    if audio_streams:
        audio_codec = audio_streams[0].get("codec_name") or None

    format_name = str(fmt.get("format_name") or "")
    container = _normalize_container(format_name, source)

    start_time_s = _parse_seconds(fmt.get("start_time")) or 0.0
    fmt_duration_s = _parse_seconds(fmt.get("duration"))
    stream_duration_s = _parse_seconds(stream.get("duration"))
    if (
        fmt_duration_s is not None
        and container in {"matroska", "webm"}
        and start_time_s > 0.0
        and fmt_duration_s > start_time_s
    ):
        # Matroska's Duration is the end timestamp from the segment origin;
        # normalize to the first displayed frame like every other timestamp.
        fmt_duration_s = fmt_duration_s - start_time_s
    duration_s = fmt_duration_s if fmt_duration_s is not None else stream_duration_s
    duration_ms: int
    if duration_s is not None and duration_s > 0:
        duration_ms = max(1, int(round(duration_s * 1000)))
    else:
        fallback = _fallback_duration_ms(ffprobe, source, timeout)
        if fallback is None:
            raise CorruptMediaError(f"The video '{name}' has no decodable duration.")
        duration_ms = fallback

    if size_bytes <= 0:
        raise CorruptMediaError(f"The file '{name}' is empty.")

    _decode_check(ffmpeg, source, timeout, name, video_codec)
    digest = sha256_file(source)

    pix_fmt = stream.get("pix_fmt") or None
    direct_video = video_codec in _DIRECT_VIDEO_CODECS.get(container or "", set())
    direct_audio = (not audio_present) or audio_codec in _DIRECT_AUDIO_CODECS.get(
        container or "", set()
    )
    direct_pix = pix_fmt is None or pix_fmt in _DIRECT_PIX_FMTS
    playback_direct = bool(direct_video and direct_audio and direct_pix)

    warnings: list[str] = []
    if rotation:
        warnings.append(
            f"Rotation metadata ({rotation}° clockwise) is normalized for previews and exports."
        )
    if non_right_angle:
        warnings.append(
            "A non-right-angle rotation matrix was approximated to the nearest quarter turn."
        )
    if audio_present:
        warnings.append("Audio is omitted from v0.1 previews and exports.")
    if vfr:
        warnings.append(
            "Variable frame rate detected; timing follows actual presentation timestamps."
        )
    if width % 2 or height % 2:
        warnings.append(
            "Odd frame dimensions are padded to even sizes for H.264 previews and exports."
        )
    if sar != (1, 1):
        warnings.append(
            "Non-square pixels are normalized to square pixels for previews and exports."
        )
    if not playback_direct:
        warnings.append("This source needs a review proxy for in-browser playback.")

    return MediaDetails(
        source=source_str,
        duration_ms=duration_ms,
        raw_width=raw_width,
        raw_height=raw_height,
        width=width,
        height=height,
        rotation=rotation,
        sar=sar,
        fps=fps,
        video_codec=video_codec,
        pix_fmt=pix_fmt,
        audio_codec=audio_codec,
        audio_present=audio_present,
        container=container,
        format_name=format_name,
        size_bytes=size_bytes,
        sha256=digest,
        playback_direct=playback_direct,
        warnings=warnings,
        video_stream_index=int(stream.get("index", 0) or 0),
        vfr=vfr,
        start_time_s=start_time_s,
    )


def media_details(path: str | Path) -> MediaDetails:
    """Probe ``path`` (cached by path, size and mtime) and return rich details.

    Raises :class:`SourceNotFoundError`, :class:`CorruptMediaError`,
    :class:`UnsupportedMediaError` or :class:`DependencyError` with sanitized
    messages.  The cache is bounded and invalidates when the file metadata
    changes.
    """
    source = validate_source_file(path)
    try:
        stat = source.stat()
    except OSError as exc:
        raise CorruptMediaError(f"The file '{source.name}' could not be read.") from exc
    return _inspect_cached(str(source), stat.st_mtime_ns, stat.st_size)


def probe_media(path: str | Path) -> ProbeResult:
    """Probe a local video by decoding it and return a validated ``ProbeResult``.

    The result describes a real video stream: container/format, duration in
    milliseconds, displayed width/height and clockwise rotation, frame rate,
    codecs, audio presence, file size, streaming SHA-256, browser playback
    heuristic and sanitized warnings.

    Raises :class:`MediaError` subclasses on missing, corrupt, unsupported or
    undecodable input.  No network protocols are permitted.
    """
    return media_details(path).probe_result()


def clear_probe_cache() -> None:
    """Drop cached probe details (mainly for tests and long-lived processes)."""
    _inspect_cached.cache_clear()


__all__ = ["MediaDetails", "probe_media", "media_details", "clear_probe_cache"]
