"""Silent browser-playback review proxy.

``make_review_proxy`` re-encodes a local recording to a silent H.264
``yuv420p`` MP4 with ``faststart`` metadata, applying rotation and preserving
timing.  v0.1 review previews omit audio, subtitles and data tracks.  The
output is written to a same-directory temporary file, validated, then
atomically published.  Exports never use this proxy; they always render from
the original recording.
"""

from __future__ import annotations

import os
from pathlib import Path

from takefork.core.models import ProbeResult

from .errors import CollisionError, MediaError, RenderError
from .probe import MediaDetails, media_details, probe_media
from .tools import (
    base_ffmpeg_args,
    make_temp_path,
    publish_temp,
    require_ffmpeg,
    run_tool,
    validate_source_file,
)

#: Default maximum long side of the review proxy (originals larger are scaled down).
DEFAULT_PROXY_MAX_LONG_SIDE = 1920


def needs_review_proxy(probe: ProbeResult) -> bool:
    """Return True when a silent browser-playback proxy should be used.

    v0.1 review previews are silent, so an original that carries audio is
    also proxied even if a browser could otherwise play it.  A source that is
    not directly playable (non-H.264/VP8/VP9/AV1 codec, unsupported pixel
    format or container) always needs a proxy.
    """
    return (not probe.playback_direct) or probe.audio_present


def _proxy_filter(details: MediaDetails, max_long_side: int) -> tuple[str | None, int, int]:
    """Return ``(filter_or_none, expected_width, expected_height)``.

    Dimensions are displayed (rotation-applied) and even for H.264.  SAR is
    normalized to square pixels; odd sizes are padded by one pixel rather
    than cropped.
    """
    sar_num, sar_den = details.sar
    disp_w = details.width * (sar_num / sar_den)
    disp_h = float(details.height)
    longest = max(disp_w, disp_h)
    scale = 1.0
    if longest > max_long_side:
        scale = max_long_side / longest
    needs_scale = scale < 1.0 or (sar_num, sar_den) != (1, 1)
    if needs_scale:
        target_w = max(2, 2 * int(round((disp_w * scale) / 2.0)))
        target_h = max(2, 2 * int(round((disp_h * scale) / 2.0)))
        if target_w < 2:
            target_w = 2
        if target_h < 2:
            target_h = 2
        return (
            f"scale={target_w}:{target_h}:flags=bicubic,setsar=1",
            target_w,
            target_h,
        )
    out_w = details.width
    out_h = details.height
    if out_w % 2 or out_h % 2:
        target_w = out_w + (out_w % 2)
        target_h = out_h + (out_h % 2)
        return (
            "pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0:color=black",
            target_w,
            target_h,
        )
    return None, out_w, out_h


def make_review_proxy(
    original: str | Path,
    dest: str | Path,
    probe: ProbeResult | None = None,
    *,
    overwrite: bool = True,
    max_long_side: int = DEFAULT_PROXY_MAX_LONG_SIDE,
    timeout: float | None = None,
) -> Path:
    """Create a silent H.264/yuv420p/faststart review proxy atomically.

    Parameters
    ----------
    original:
        Original recording; read-only.
    dest:
        Destination MP4 path.  Parent directories are created.  With
        ``overwrite=False`` an existing file raises :class:`CollisionError`.
    probe:
        Optional pre-computed ``ProbeResult`` (accepted for API compatibility;
        dimensions/SAR are verified against the source).
    overwrite:
        Managed proxies default to replacing an existing destination.  Pass
        ``False`` to refuse collisions explicitly.
    max_long_side:
        Downscale sources whose displayed long side exceeds this (default
        1920); smaller sources keep their resolution (odd sizes pad by 1 px).
    timeout:
        Optional render timeout in seconds; bounded automatically otherwise.

    Returns the destination path.  Raises :class:`MediaError` subclasses with
    sanitized messages; no temporary files remain on failure.
    """
    if isinstance(max_long_side, bool) or not isinstance(max_long_side, int) or max_long_side < 16:
        raise RenderError("Proxy maximum long side must be an integer of at least 16 pixels.")
    source = validate_source_file(original)
    destination = Path(dest)
    if os.path.lexists(destination):
        if destination.is_dir():
            raise CollisionError(f"The destination '{destination.name}' is a directory.")
        if not overwrite:
            raise CollisionError(f"The file '{destination.name}' already exists.")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RenderError(
            f"The review folder for '{destination.name}' could not be created."
        ) from exc
    if probe is not None and not isinstance(probe, ProbeResult):
        try:
            probe = ProbeResult.model_validate(probe)
        except Exception as exc:  # noqa: BLE001
            raise RenderError("The supplied probe result was invalid.") from exc

    details = media_details(source)
    video_filter, expected_w, expected_h = _proxy_filter(details, max_long_side)
    ffmpeg = require_ffmpeg()

    args = base_ffmpeg_args(ffmpeg) + [
        "-y",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
    ]
    if video_filter:
        args += ["-vf", video_filter]
    args += [
        "-fps_mode",
        "passthrough",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "22",
        "-bf",
        "0",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "60",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
    ]

    if timeout is None:
        timeout = max(120.0, min(1800.0, (details.duration_ms / 1000.0) * 2.0))
    temp = make_temp_path(destination, prefix=".takefork-proxy-", suffix=".mp4")
    try:
        args.append(str(temp))
        proc = run_tool(
            args,
            timeout=timeout,
            check=False,
            error_cls=RenderError,
            error_message=f"The review proxy for '{source.name}' could not be rendered.",
        )
        if proc.returncode != 0:
            raise RenderError(f"The review proxy for '{source.name}' could not be rendered.")
        if not temp.is_file() or temp.stat().st_size <= 0:
            raise RenderError(f"The review proxy for '{source.name}' was empty.")
        try:
            proxy_probe = probe_media(temp)
        except MediaError as exc:
            raise RenderError(
                f"The review proxy for '{source.name}' could not be verified."
            ) from exc
        if (
            proxy_probe.video_codec != "h264"
            or proxy_probe.audio_present
            or proxy_probe.container != "mp4"
        ):
            raise RenderError(f"The review proxy for '{source.name}' was not a silent H.264 MP4.")
        if proxy_probe.width != expected_w or proxy_probe.height != expected_h:
            raise RenderError(f"The review proxy for '{source.name}' had unexpected dimensions.")
        if proxy_probe.rotation != 0:
            raise RenderError(f"The review proxy for '{source.name}' retained rotation metadata.")
        if proxy_probe.duration_ms <= 0:
            raise RenderError(f"The review proxy for '{source.name}' had no duration.")
        publish_temp(temp, destination, overwrite=overwrite)
        temp = None  # type: ignore[assignment]
        return destination
    finally:
        if temp is not None:
            try:
                Path(temp).unlink(missing_ok=True)
            except OSError:
                pass


__all__ = [
    "DEFAULT_PROXY_MAX_LONG_SIDE",
    "needs_review_proxy",
    "make_review_proxy",
]
