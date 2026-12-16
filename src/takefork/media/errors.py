"""Typed, user-facing media errors.

Every error raised by :mod:`takefork.media` is a :class:`MediaError` with a
stable machine ``code`` and a short, sanitized message suitable for showing in
the UI or CLI.  Messages never embed raw FFmpeg stderr, environment values,
or absolute directory paths: only a basename is ever mentioned.
"""

from __future__ import annotations


class MediaError(Exception):
    """Base class for all media failures.

    ``code`` is a stable snake_case identifier that the API layer can map to
    an ``ErrorResponse.error.code``.  ``str(error)`` is safe to show to a user.
    """

    code: str = "media_error"
    default_message: str = "The media could not be processed."

    def __init__(self, message: str | None = None, *, code: str | None = None) -> None:
        self.message = (message or self.default_message).strip()
        if code is not None:
            self.code = code
        super().__init__(self.message)


class DependencyError(MediaError):
    """FFmpeg, ffprobe or a required decoder/tool is unavailable."""

    code = "missing_dependency"
    default_message = (
        "FFmpeg and ffprobe are required. Install them and make sure they are on PATH."
    )


class UnsupportedMediaError(MediaError):
    """The input is not a supported video (e.g. audio-only or unknown codec)."""

    code = "unsupported_media"
    default_message = "This file is not a supported video recording."


class CorruptMediaError(MediaError):
    """The input could not be decoded as video (truncated, damaged, garbage)."""

    code = "corrupt_media"
    default_message = "This video could not be decoded; the file may be damaged."


class SourceNotFoundError(MediaError):
    """The source path does not exist or is not a readable regular file."""

    code = "not_found"
    default_message = "The source file could not be found."


class InvalidMediaRequestError(MediaError):
    """A caller supplied an invalid time, range or parameter."""

    code = "invalid_input"
    default_message = "The requested media operation is invalid."


class RenderError(MediaError):
    """Rendering a proxy, frame or export clip failed."""

    code = "render_failed"
    default_message = "The clip could not be rendered. The source may be damaged or the disk full."


class CollisionError(MediaError):
    """Refusing to overwrite an existing output file without explicit consent."""

    code = "collision"
    default_message = (
        "An output file already exists. Choose a new destination or allow replacement."
    )


class InsufficientSpaceError(MediaError):
    """Not enough free disk space for the requested output."""

    code = "insufficient_space"
    default_message = "There is not enough free disk space for the requested export."


class UnsafeOutputPathError(MediaError):
    """A manifest or export filename is absolute, traverses outside the output root, or is invalid."""

    code = "unsafe_path"
    default_message = "The output filename is not a safe relative path."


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
]
