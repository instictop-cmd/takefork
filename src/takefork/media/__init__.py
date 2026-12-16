"""Media layer: probe, PTS normalization, sampling, frames, proxy, export, reports.

Importing this package is intentionally lightweight: numpy/OpenCV are loaded
lazily inside the sampling functions, and no work happens at import time.
The public entry points are::

    probe_media(path) -> ProbeResult
    sample_media(media_path, duration_ms, included_spans, max_requests, concurrency=2)
    pack_windows(candidates, included_spans, duration_ms, max_requests, ...)
    extract_frame_jpeg(media_path, pts_ms, max_width=None, quality=85) -> bytes
    make_review_proxy(original, dest, probe=None) -> Path
    needs_review_proxy(probe) -> bool
    render_clip(original, start_ms, end_ms, destination, *, overwrite=False, probe=None)
    manifest_from_review(review) -> PortableManifest
    build_report(task, success_cue, review, manifest) -> str
    ensure_free_space(path, required_bytes)
"""

from __future__ import annotations

from .errors import (
    CollisionError,
    CorruptMediaError,
    DependencyError,
    InsufficientSpaceError,
    InvalidMediaRequestError,
    MediaError,
    RenderError,
    SourceNotFoundError,
    UnsafeOutputPathError,
    UnsupportedMediaError,
)
from .export import RenderedClip, render_clip
from .frames import extract_frame_jpeg, extract_frame_jpeg_file
from .manifest import manifest_from_review, manifest_to_json, validate_output_relpath
from .probe import MediaDetails, media_details, probe_media
from .proxy import make_review_proxy, needs_review_proxy
from .report import build_report
from .sampling import pack_windows, sample_media
from .timebase import (
    FrameStamp,
    FrameTimeline,
    frame_pts_ms,
    frame_timeline,
)
from .tools import (
    ensure_free_space,
    find_ffmpeg,
    find_ffprobe,
    require_ffmpeg,
    require_ffprobe,
    sha256_file,
    tool_versions,
)

__all__ = [
    "MediaError",
    "DependencyError",
    "UnsupportedMediaError",
    "CorruptMediaError",
    "SourceNotFoundError",
    "InvalidMediaRequestError",
    "RenderError",
    "CollisionError",
    "InsufficientSpaceError",
    "UnsafeOutputPathError",
    "MediaDetails",
    "media_details",
    "probe_media",
    "FrameStamp",
    "FrameTimeline",
    "frame_timeline",
    "frame_pts_ms",
    "extract_frame_jpeg",
    "extract_frame_jpeg_file",
    "sample_media",
    "pack_windows",
    "make_review_proxy",
    "needs_review_proxy",
    "RenderedClip",
    "render_clip",
    "manifest_from_review",
    "manifest_to_json",
    "validate_output_relpath",
    "build_report",
    "ensure_free_space",
    "find_ffmpeg",
    "find_ffprobe",
    "require_ffmpeg",
    "require_ffprobe",
    "sha256_file",
    "tool_versions",
]
