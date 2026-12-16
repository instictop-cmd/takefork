"""FFmpeg/ffprobe discovery, safe subprocess execution and file helpers.

All media work shells out to FFmpeg using argv arrays (never a shell), keeps
remote protocols disabled (``-protocol_whitelist file``), passes ``-nostdin``
and applies bounded timeouts.  This module is dependency-light and has no
imports from other ``takefork`` packages.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from .errors import (
    DependencyError,
    InsufficientSpaceError,
    MediaError,
    SourceNotFoundError,
)

FFMPEG_ENV = "TAKEFORK_FFMPEG"
FFPROBE_ENV = "TAKEFORK_FFPROBE"

#: Default timeout for probing/decoding a short stretch of media (seconds).
DEFAULT_PROBE_TIMEOUT = 60.0
#: Default timeout for writing outputs (seconds).  Callers can raise it.
DEFAULT_RENDER_TIMEOUT = 15 * 60.0
#: Protocols permitted on every media input.  Never include http/tcp/etc.
LOCAL_PROTOCOLS = "file"
#: Maximum captured stdout/stderr from a helper command (bytes).
MAX_CAPTURE_BYTES = 32 * 1024 * 1024


def _which_tool(env_var: str, name: str) -> str | None:
    override = os.environ.get(env_var)
    if override:
        candidate = override.strip()
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
        if candidate:
            # An explicit override that is not executable must not silently
            # fall through to a different binary: report it as missing.
            return None
    return shutil.which(name)


def find_ffmpeg() -> str | None:
    """Return the ffmpeg executable path, or ``None`` when unavailable.

    ``TAKEFORK_FFMPEG`` overrides discovery.  No subprocess is run.
    """
    return _which_tool(FFMPEG_ENV, "ffmpeg")


def find_ffprobe() -> str | None:
    """Return the ffprobe executable path, or ``None`` when unavailable.

    ``TAKEFORK_FFPROBE`` overrides discovery.  No subprocess is run.
    """
    return _which_tool(FFPROBE_ENV, "ffprobe")


def require_ffmpeg() -> str:
    """Return the ffmpeg path or raise :class:`DependencyError`.

    Also verifies that ffprobe is available when ``require_ffprobe`` is called
    separately; this function only guarantees ffmpeg.
    """
    path = find_ffmpeg()
    if not path:
        raise DependencyError()
    return path


def require_ffprobe() -> str:
    """Return the ffprobe path or raise :class:`DependencyError`."""
    path = find_ffprobe()
    if not path:
        raise DependencyError(
            "ffprobe is required. Install FFmpeg and make sure ffprobe is on PATH."
        )
    return path


def require_media_tools() -> tuple[str, str]:
    """Return ``(ffmpeg, ffprobe)`` or raise :class:`DependencyError`."""
    return require_ffprobe(), require_ffmpeg()


def tool_versions(timeout: float = 10.0) -> dict[str, str | None]:
    """Best-effort version strings for doctor/diagnostics.

    Returns ``{"ffmpeg": "9.1" , "ffprobe": "9.1"}``; missing tools yield
    ``None``.  Never raises for missing binaries.
    """
    versions: dict[str, str | None] = {"ffmpeg": None, "ffprobe": None}
    for name, path in (("ffmpeg", find_ffmpeg()), ("ffprobe", find_ffprobe())):
        if not path:
            continue
        try:
            proc = subprocess.run(
                [path, "-version"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and proc.stdout:
            first = proc.stdout.decode("utf-8", "replace").splitlines()[0]
            # "ffmpeg version 9.1 Copyright ..."
            parts = first.split()
            if len(parts) >= 3 and parts[0] in {"ffmpeg", "ffprobe"}:
                versions[name] = parts[2]
            else:
                versions[name] = first[:80]
    return versions


def validate_source_file(path: str | Path) -> Path:
    """Resolve ``path`` and ensure it is a readable regular file.

    Raises :class:`SourceNotFoundError` (sanitized: basename only).
    """
    source = Path(path).expanduser()
    try:
        resolved = source.resolve(strict=True)
    except FileNotFoundError as exc:
        raise SourceNotFoundError(f"The source file '{source.name}' was not found.") from exc
    except OSError as exc:
        raise SourceNotFoundError(f"The source file '{source.name}' could not be opened.") from exc
    if not resolved.is_file():
        raise SourceNotFoundError(f"The source '{source.name}' is not a regular file.")
    if not os.access(resolved, os.R_OK):
        raise SourceNotFoundError(f"The source file '{source.name}' is not readable.")
    return resolved


def compact_argv(args: Sequence[str | os.PathLike[str]]) -> str:
    """Render argv for diagnostics without leaking directories or values."""
    safe: list[str] = []
    for item in args:
        text = os.fspath(item)
        if os.path.isabs(text) or os.sep in text:
            safe.append(Path(text).name or "…")
        else:
            safe.append(text)
    joined = shlex.join(safe)
    return joined if len(joined) <= 240 else joined[:237] + "…"


def run_tool(
    args: Sequence[str | os.PathLike[str]],
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
    input_bytes: bytes | None = None,
    max_capture: int = MAX_CAPTURE_BYTES,
    error_cls: type[MediaError] = MediaError,
    error_message: str | None = None,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a media tool with argv arrays, bounded time and sanitized errors.

    ``input_bytes`` is written to stdin when supplied; otherwise stdin is
    closed.  stdout/stderr are always captured.  When ``check`` is true a
    non-zero exit raises ``error_cls`` with the sanitized ``error_message``
    (never the raw stderr, which can contain local paths).
    """
    argv = [os.fspath(a) for a in args]
    stdin_data = input_bytes
    try:
        proc = subprocess.run(
            argv,
            input=stdin_data,
            stdin=subprocess.DEVNULL if stdin_data is None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=dict(env) if env is not None else None,
        )
        if len(proc.stdout) > max_capture or len(proc.stderr) > max_capture:
            raise error_cls(error_message or "The media tool returned too much output.")
    except subprocess.TimeoutExpired as exc:
        raise error_cls(
            error_message or "The media operation timed out before it could finish."
        ) from exc
    except FileNotFoundError as exc:
        raise DependencyError() from exc
    except OSError as exc:
        raise DependencyError("A required media tool could not be started.") from exc
    if check and proc.returncode != 0:
        raise error_cls(error_message or "The media operation failed.")
    return proc


def base_ffmpeg_args(ffmpeg: str, *, loglevel: str = "error") -> list[str]:
    """Common prefix for every ffmpeg invocation (local files, no stdin)."""
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        loglevel,
        "-protocol_whitelist",
        LOCAL_PROTOCOLS,
    ]


def base_ffprobe_args(ffprobe: str) -> list[str]:
    """Common prefix for every ffprobe invocation (local files, no stdin)."""
    # ffprobe has no ``-nostdin`` option (``-stdin`` defaults off); it never
    # prompts or reads interactive input.  Local protocols only.
    return [
        ffprobe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        LOCAL_PROTOCOLS,
    ]


def available_bytes(path: str | Path) -> int:
    """Free bytes on the filesystem that will hold ``path``.

    Walks up to the nearest existing ancestor when ``path`` does not exist
    yet.  Raises :class:`MediaError` if no ancestor can be inspected.
    """
    target = Path(path).expanduser()
    probe = target
    # If the path looks like a file (no trailing separator and has a suffix),
    # or simply does not exist, we still inspect its parent first.
    if probe.exists() and probe.is_dir():
        directory = probe
    else:
        directory = probe.parent
    while not directory.exists():
        if directory.parent == directory:
            raise MediaError("No existing directory is available for the output.")
        directory = directory.parent
    if not directory.is_dir():
        directory = directory.parent
    try:
        usage = shutil.disk_usage(directory)
    except OSError as exc:
        raise MediaError(
            "Free disk space could not be determined for the output location."
        ) from exc
    return int(usage.free)


def ensure_free_space(path: str | Path, required_bytes: int) -> int:
    """Ensure the filesystem for ``path`` has at least ``required_bytes`` free.

    Returns the free byte count.  Raises :class:`InsufficientSpaceError` when
    space is short.  Used by preflight and before rendering exports; callers
    that need a margin should pass it in ``required_bytes``.
    """
    if required_bytes < 0:
        raise ValueError("required_bytes must be non-negative")
    free = available_bytes(path)
    if free < required_bytes:
        need_mb = (required_bytes + 999_999) // 1_000_000
        free_mb = free // 1_000_000
        raise InsufficientSpaceError(
            f"Not enough free disk space: need about {need_mb} MB, {free_mb} MB available."
        )
    return free


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Streaming SHA-256 of a file as lowercase hex."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fsync_path(path: str | Path) -> None:
    """Best-effort fsync of a file (ignores platforms that disallow it)."""
    try:
        fd = os.open(os.fspath(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def make_temp_path(dest: Path, *, prefix: str = ".takefork-", suffix: str = ".tmp") -> Path:
    """Create an empty unique temp file in ``dest``'s directory.

    The caller owns cleanup.  The file is placed beside the destination so a
    final rename/link stays on the same filesystem.
    """
    directory = dest.parent
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=directory)
    os.close(fd)
    return Path(name)


def atomic_write_bytes(path: str | Path, data: bytes, *, overwrite: bool = True) -> Path:
    """Atomically write ``data`` to ``path`` via a same-directory temp file.

    With ``overwrite=False`` an existing destination raises
    :class:`CollisionError` and is never replaced.
    """
    from .errors import CollisionError  # local import to keep module head light

    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and dest.exists():
        raise CollisionError(f"The file '{dest.name}' already exists.")
    tmp = make_temp_path(dest)
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        publish_temp(tmp, dest, overwrite=overwrite)
    except BaseException:
        _safe_unlink(tmp)
        raise
    return dest


def atomic_write_text(
    path: str | Path, text: str, *, encoding: str = "utf-8", overwrite: bool = True
) -> Path:
    """Atomically write UTF-8 text (no trailing newline is added)."""
    return atomic_write_bytes(path, text.encode(encoding), overwrite=overwrite)


def publish_temp(tmp: Path, dest: Path, *, overwrite: bool = False) -> None:
    """Atomically move ``tmp`` to ``dest``.

    Without ``overwrite`` the move uses a hard link followed by unlink, which
    fails atomically if ``dest`` already exists (raising ``CollisionError``).
    """
    from .errors import CollisionError

    if overwrite:
        os.replace(tmp, dest)
        return
    try:
        os.link(tmp, dest)
    except FileExistsError as exc:
        raise CollisionError(f"The file '{dest.name}' already exists.") from exc
    except OSError:
        # Filesystems without hard links: fall back to a checked rename.
        if dest.exists():
            raise CollisionError(f"The file '{dest.name}' already exists.") from None
        os.replace(tmp, dest)
        return
    _safe_unlink(tmp)


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def cleanup_temp(path: str | Path | None) -> None:
    """Remove a temp file if present; never raises."""
    if path is None:
        return
    _safe_unlink(Path(path))


__all__ = [
    "FFMPEG_ENV",
    "FFPROBE_ENV",
    "DEFAULT_PROBE_TIMEOUT",
    "DEFAULT_RENDER_TIMEOUT",
    "LOCAL_PROTOCOLS",
    "find_ffmpeg",
    "find_ffprobe",
    "require_ffmpeg",
    "require_ffprobe",
    "require_media_tools",
    "tool_versions",
    "validate_source_file",
    "compact_argv",
    "run_tool",
    "base_ffmpeg_args",
    "base_ffprobe_args",
    "available_bytes",
    "ensure_free_space",
    "sha256_file",
    "sha256_bytes",
    "fsync_path",
    "make_temp_path",
    "atomic_write_bytes",
    "atomic_write_text",
    "publish_temp",
    "cleanup_temp",
]
