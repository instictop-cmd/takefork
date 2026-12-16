"""Environment checks for ``takefork doctor`` (no network access)."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from takefork import paths
from takefork.cli import _io
from takefork.cli._errors import EXIT_OK, EXIT_UNAVAILABLE

VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".mkv", ".m4v")
_FFMPEG_FIX = (
    "Install FFmpeg (which includes ffprobe) and ensure ffmpeg and ffprobe are on PATH. "
    "macOS: brew install ffmpeg; Debian/Ubuntu: sudo apt install ffmpeg; "
    "Windows: winget install Gyan.FFmpeg"
)
_UTF8 = "utf-8"


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | FAIL | INFO
    detail: str
    fix: str | None = None
    required: bool = True

    @property
    def passed(self) -> bool:
        return self.status == "PASS"

    @property
    def failed(self) -> bool:
        return self.status == "FAIL"


def _display_path(path: Path) -> str:
    """Shorten bundled/repo paths and home paths for the human table."""
    try:
        return str(path.resolve().relative_to(paths.repo_root().resolve()))
    except (OSError, ValueError):
        pass
    try:
        return "~/" + str(path.resolve().relative_to(Path.home().resolve()))
    except (OSError, ValueError):
        return str(path)


def _run(cmd: list[str], *, timeout: float = 20.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return False, f"{cmd[0]} was not found on PATH"
    except subprocess.TimeoutExpired:
        return False, f"{cmd[0]} timed out after {int(timeout)}s"
    except OSError as exc:
        return False, f"could not run {cmd[0]}: {exc.strerror or exc}"
    if proc.returncode != 0:
        return False, f"{cmd[0]} exited with code {proc.returncode}"
    first_line = next(
        (line.strip() for line in (proc.stdout or "").splitlines() if line.strip()), ""
    )
    return True, first_line


def _first_error_line(proc: subprocess.CompletedProcess, fallback: str) -> str:
    for stream in (proc.stderr, proc.stdout):
        for line in (stream or "").splitlines():
            cleaned = line.strip()
            if cleaned:
                return cleaned[:200]
    return fallback


def check_python() -> CheckResult:
    version = sys.version.split()[0]
    if sys.version_info >= (3, 11):  # noqa: UP036 - runtime guard for older interpreters
        return CheckResult(
            "Python", "PASS", f"Python {version} (requires 3.11+)"
        )
    return CheckResult(
        "Python",
        "FAIL",
        f"Python {version} is older than 3.11",
        fix="Install Python 3.11 or newer from https://www.python.org/downloads/ "
        "or with pyenv, then recreate the environment with `uv sync`.",
    )


def check_ffmpeg() -> CheckResult:
    ok, first_line = _run(["ffmpeg", "-hide_banner", "-version"])
    if not ok:
        return CheckResult(
            "FFmpeg",
            "FAIL",
            f"ffmpeg is not runnable: {first_line}",
            fix=_FFMPEG_FIX,
        )
    version = ""
    if first_line.lower().startswith("ffmpeg version"):
        version = first_line.split()[2] if len(first_line.split()) > 2 else ""
    decode_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=32x32:r=2:d=0.5",
        "-frames:v",
        "1",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            decode_cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except FileNotFoundError:
        return CheckResult(
            "FFmpeg", "FAIL", "ffmpeg could not be launched", fix=_FFMPEG_FIX
        )
    except subprocess.TimeoutExpired:
        return CheckResult(
            "FFmpeg",
            "FAIL",
            "ffmpeg timed out while decoding a generated test frame",
            fix=_FFMPEG_FIX,
        )
    except OSError as exc:
        return CheckResult(
            "FFmpeg",
            "FAIL",
            f"could not run ffmpeg: {exc.strerror or exc}",
            fix=_FFMPEG_FIX,
        )
    if proc.returncode != 0:
        detail = _first_error_line(
            proc, f"ffmpeg could not decode a generated test frame (exit {proc.returncode})"
        )
        return CheckResult(
            "FFmpeg",
            "FAIL",
            f"decoding test failed: {detail}",
            fix=_FFMPEG_FIX,
        )
    version_text = f"ffmpeg {version}" if version else "ffmpeg"
    return CheckResult(
        "FFmpeg", "PASS", f"{version_text} runnable; decode test passed"
    )


def check_ffprobe() -> CheckResult:
    ok, first_line = _run(["ffprobe", "-hide_banner", "-version"])
    if not ok:
        return CheckResult(
            "ffprobe",
            "FAIL",
            f"ffprobe is not runnable: {first_line}",
            fix=_FFMPEG_FIX,
        )
    parts = first_line.split()
    version = parts[2] if len(parts) > 2 and parts[0].lower() == "ffprobe" else ""
    version_text = f"ffprobe {version}" if version else "ffprobe"
    return CheckResult("ffprobe", "PASS", f"{version_text} runnable")


def check_opencv() -> CheckResult:
    try:
        import cv2
    except Exception as exc:  # noqa: BLE001 - any import failure is a failed check
        return CheckResult(
            "OpenCV",
            "FAIL",
            f"could not import cv2: {type(exc).__name__}: {exc}",
            fix="Install dependencies for this checkout with `uv sync` "
            "(or `pip install -e .`) to restore opencv-python-headless.",
        )
    version = getattr(cv2, "__version__", "unknown")
    return CheckResult("OpenCV", "PASS", f"cv2 {version} importable")


def find_sample_recording(sample_dir: Path, manifest: dict | None = None) -> Path | None:
    """Locate the bundled sample recording next to ``manifest.json``."""
    if manifest:
        for key in ("recording", "source", "source_file", "recording_file", "media", "video"):
            value = manifest.get(key)
            if isinstance(value, dict):
                value = (
                    value.get("file")
                    or value.get("path")
                    or value.get("filename")
                    or value.get("name")
                )
            if isinstance(value, str) and value.strip():
                candidate = (sample_dir / value.strip()).resolve()
                try:
                    candidate.relative_to(sample_dir.resolve())
                except ValueError:
                    continue
                if candidate.is_file():
                    return candidate
                basename = sample_dir / Path(value.strip()).name
                if basename.is_file():
                    return basename
    preferred = [
        "recording.mp4",
        "recording.webm",
        "recording.mov",
        "source.mp4",
        "source.webm",
        "source.mov",
        "sample.mp4",
        "sample.webm",
        "sample.mov",
    ]
    for name in preferred:
        candidate = sample_dir / name
        if candidate.is_file():
            return candidate
    if not sample_dir.is_dir():
        return None
    candidates = sorted(
        path
        for path in sample_dir.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    )
    if not candidates:
        return None
    preferred_candidates = [
        path
        for path in candidates
        if any(token in path.stem.lower() for token in ("record", "source", "sample", "capture"))
        and not any(
            token in path.stem.lower() for token in ("demo", "evidence", "output", "clip")
        )
    ]
    if preferred_candidates:
        return preferred_candidates[0]
    filtered = [
        path
        for path in candidates
        if not any(
            token in path.stem.lower() for token in ("demo", "evidence", "output", "clip")
        )
    ]
    return filtered[0] if filtered else None


def check_sample(sample_dir: Path | None = None) -> CheckResult:
    directory = sample_dir if sample_dir is not None else paths.sample_data_dir()
    manifest_path = directory / "manifest.json"
    if not directory.is_dir():
        return CheckResult(
            "Bundled sample",
            "FAIL",
            f"sample directory not found: {directory}",
            fix="Reinstall TakeFork from the full repository checkout or set "
            "TAKEFORK_SAMPLE_DIR to a directory containing manifest.json and the "
            "sample recording.",
        )
    if not manifest_path.is_file():
        return CheckResult(
            "Bundled sample",
            "FAIL",
            f"manifest.json missing in {directory}",
            fix="Restore examples/sample/manifest.json or set TAKEFORK_SAMPLE_DIR "
            "to a complete sample directory.",
        )
    try:
        parsed = json.loads(manifest_path.read_text(encoding=_UTF8))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return CheckResult(
            "Bundled sample",
            "FAIL",
            f"manifest.json is not readable JSON: {exc}",
            fix="Restore a valid examples/sample/manifest.json from the release.",
        )
    if not isinstance(parsed, dict):
        return CheckResult(
            "Bundled sample",
            "FAIL",
            "manifest.json must contain a JSON object",
            fix="Restore a valid examples/sample/manifest.json from the release.",
        )
    recording = find_sample_recording(directory, parsed)
    if recording is None:
        return CheckResult(
            "Bundled sample",
            "FAIL",
            f"manifest.json present but no recording found in {directory}",
            fix="Restore the sample recording (examples/sample/recording.mp4) or "
            "set TAKEFORK_SAMPLE_DIR to a complete sample directory.",
        )
    return CheckResult(
        "Bundled sample",
        "PASS",
        f"manifest.json + {recording.name} in {_display_path(directory)}",
    )


def check_review_ui(web_dir: Path | None = None) -> CheckResult:
    directory = web_dir if web_dir is not None else paths.review_web_dir()
    index = directory / "index.html"
    if index.is_file():
        return CheckResult("Review UI", "PASS", f"index.html found at {_display_path(directory)}")
    return CheckResult(
        "Review UI",
        "FAIL",
        f"built review UI not found (looked for {index})",
        fix="Build the review UI: cd apps/review && npm ci && npm run build "
        "(outputs apps/review/dist). A packaged install ships the built UI.",
    )


def check_data_dir(data_dir: Path | None = None) -> CheckResult:
    directory = data_dir if data_dir is not None else paths.data_dir()
    probe_path: Path | None = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, probe_name = tempfile.mkstemp(
            prefix=".takefork-doctor-", suffix=".probe", dir=str(directory)
        )
        probe_path = Path(probe_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(b"takefork doctor probe\n")
            handle.flush()
        probe_path.unlink()
        probe_path = None
    except OSError as exc:
        return CheckResult(
            "Data directory",
            "FAIL",
            f"not writable: {_display_path(directory)} ({exc.strerror or exc})",
            fix=f"Set TAKEFORK_DATA_DIR to a writable directory or fix permissions "
            f"on {_display_path(directory)}.",
        )
    finally:
        if probe_path is not None:
            with contextlib.suppress(OSError):
                probe_path.unlink()
    return CheckResult("Data directory", "PASS", f"writable: {_display_path(directory)}")


def check_api_key() -> CheckResult:
    if _io.env_key_present():
        return CheckResult(
            "Gemini API key",
            "INFO",
            "GEMINI_API_KEY is set (value hidden)",
            fix=None,
            required=False,
        )
    return CheckResult(
        "Gemini API key",
        "INFO",
        "GEMINI_API_KEY is not set (optional; sample replay needs no key)",
        fix="Set GEMINI_API_KEY only for live analysis or verify-live, using a key "
        "from Google AI Studio. Never share the value.",
        required=False,
    )


def collect_checks() -> list[CheckResult]:
    return [
        check_python(),
        check_ffmpeg(),
        check_ffprobe(),
        check_opencv(),
        check_sample(),
        check_review_ui(),
        check_data_dir(),
        check_api_key(),
    ]


def render_checks(checks: list[CheckResult]) -> None:
    from rich.table import Table

    table = Table(title="TakeFork doctor", show_lines=False, pad_edge=False)
    table.add_column("Check", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Detail", overflow="fold")
    table.add_column("Fix", overflow="fold")
    for check in checks:
        table.add_row(check.name, check.status, check.detail, check.fix or "")
    _io.out_console().print(table)


def run_doctor() -> int:
    checks = collect_checks()
    render_checks(checks)
    failed = [check for check in checks if check.required and check.failed]
    if failed:
        names = ", ".join(check.name for check in failed)
        _io.out_line(f"FAIL: {len(failed)} required check(s) failed: {names}")
        return EXIT_UNAVAILABLE
    _io.out_line("All required checks passed.")
    return EXIT_OK
