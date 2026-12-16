"""Stream helpers: clean stdout, progress/prompts on stderr, JSON output.

Every helper resolves ``sys.stdout``/``sys.stderr`` at call time so test
runners (Typer/Click ``CliRunner``) can capture the streams separately.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from enum import Enum
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Plain stream output (no Rich wrapping/ANSI on machine-readable paths)
# ---------------------------------------------------------------------------


def out_line(text: str = "") -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def err_line(text: str = "") -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def out_write(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def err_write(text: str) -> None:
    sys.stderr.write(text)
    sys.stderr.flush()


def out_console(**kwargs: Any):
    """Rich console bound to current stdout (human tables only)."""
    from rich.console import Console

    kwargs.setdefault("highlight", False)
    kwargs.setdefault("markup", False)
    kwargs.setdefault("emoji", False)
    kwargs.setdefault("color_system", None)
    return Console(file=sys.stdout, **kwargs)


def err_console(**kwargs: Any):
    """Rich console bound to current stderr (progress, warnings, prompts)."""
    from rich.console import Console

    kwargs.setdefault("highlight", False)
    kwargs.setdefault("markup", False)
    kwargs.setdefault("emoji", False)
    kwargs.setdefault("soft_wrap", True)
    return Console(file=sys.stderr, **kwargs)


def err_rich(text: str) -> None:
    """Print a line to stderr without Rich markup interpretation."""
    err_console().print(text, markup=False, highlight=False, soft_wrap=True)


# ---------------------------------------------------------------------------
# JSON serialisation
# ---------------------------------------------------------------------------


def jsonable(value: Any) -> Any:
    """Convert Pydantic models, enums, dataclasses and paths to JSON data."""
    if isinstance(value, Enum):
        return jsonable(value.value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(item) for item in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return jsonable(model_dump(mode="json"))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return jsonable(dataclasses.asdict(value))
    to_dict = getattr(value, "dict", None)
    if callable(to_dict):
        try:
            return jsonable(to_dict())
        except Exception:  # pragma: no cover - defensive
            pass
    if hasattr(value, "__dict__"):
        return jsonable(
            {k: v for k, v in vars(value).items() if not k.startswith("_")}
        )
    return str(value)


def json_text(value: Any, *, indent: int = 2) -> str:
    return json.dumps(jsonable(value), indent=indent, ensure_ascii=False)


def emit_json(value: Any) -> None:
    """Write a single pretty-printed JSON document to stdout, nothing else."""
    out_write(json_text(value) + "\n")


# ---------------------------------------------------------------------------
# Interactive input (prompt text always on stderr, never stdout)
# ---------------------------------------------------------------------------


def stdin_is_tty() -> bool:
    stream = sys.stdin
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def read_line(prompt: str = "") -> str | None:
    """Write ``prompt`` to stderr and read one line from stdin.

    Returns ``None`` on EOF, read error, or Ctrl-C at the prompt.
    """
    if prompt:
        err_write(prompt)
    stream = sys.stdin
    if stream is None:
        return None
    try:
        line = stream.readline()
    except (EOFError, KeyboardInterrupt):
        return None
    except (OSError, ValueError):
        return None
    if line == "" or line is None:
        return None
    return line.rstrip("\r\n")


def prompt_typed(prompt: str, expected: str) -> bool:
    line = read_line(prompt)
    return line is not None and line.strip() == expected


def prompt_confirm(prompt: str) -> bool:
    line = read_line(prompt)
    if line is None:
        return False
    return line.strip().lower() in {"y", "yes"}


def env_key_present() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())
