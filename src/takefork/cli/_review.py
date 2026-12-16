"""``takefork review``: local loopback review server launcher."""

from __future__ import annotations

import importlib
import os
import webbrowser
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from takefork.cli import _backend, _io
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    EXIT_UNAVAILABLE,
    CliError,
    classify_service_error,
    clean_message,
    cli_error_from,
)
from takefork.cli._validation import validate_project_id

HOST = "127.0.0.1"


def resolve_project_id(positional: str | None, option: str | None) -> str | None:
    pos = positional.strip() if isinstance(positional, str) else positional
    opt = option.strip() if isinstance(option, str) else option
    if isinstance(positional, str) and not pos:
        raise CliError("PROJECT must not be empty.", EXIT_INVALID)
    if isinstance(option, str) and not opt:
        raise CliError("--project must not be empty.", EXIT_INVALID)
    if pos and opt and pos != opt:
        raise CliError(
            f"Conflicting project ids: positional '{pos}' and --project '{opt}'.",
            EXIT_INVALID,
        )
    chosen = pos or opt
    if chosen is None:
        return None
    return validate_project_id(chosen, flag="--project" if opt and not pos else "PROJECT")


def _run_server(service: Any, *, port: int, on_ready: Callable[[str], None]) -> None:
    """Start the loopback review server (Agent E's runner helper).

    Kept as a single seam so tests can substitute a fake server.
    """
    module = importlib.import_module("takefork.api.runner")
    run_server = module.run_server
    run_server(service, port=int(port), on_ready=on_ready)


def serve_review(
    service: Any,
    *,
    project_id: str | None,
    port: int,
    open_browser: bool,
) -> int:
    def on_ready(base_url: str) -> None:
        root_url = base_url if base_url.endswith("/") else base_url + "/"
        url = (
            f"{root_url}p/{quote(project_id, safe='')}" if project_id else root_url
        )
        _io.out_line(url)
        _io.err_line(
            "Review server is bound to 127.0.0.1 only. Press Ctrl-C to stop."
        )
        if open_browser:
            try:
                opened = webbrowser.open(url)
                if opened is False:
                    _io.err_line(
                        "Warning: could not open a browser automatically; open the URL above."
                    )
            except Exception as exc:  # pragma: no cover - platform dependent
                _io.err_line(
                    f"Warning: could not open a browser automatically: {exc}"
                )

    try:
        _run_server(service, port=int(port), on_ready=on_ready)
    except KeyboardInterrupt:
        _io.err_line("Review server stopped.")
    except CliError:
        raise
    except ImportError as exc:
        raise CliError(
            f"Review server is unavailable (missing dependency): {exc}",
            EXIT_UNAVAILABLE,
            code="dependency_missing",
        ) from None
    except OSError as exc:
        raise CliError(
            f"Could not start the review server on {HOST}:{port}: "
            f"{exc.strerror or exc}. The port may be in use; try --port 0 "
            "or a different port.",
            EXIT_INVALID,
            code="review_server_failed",
        ) from None
    except Exception as exc:
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = classify_service_error(exc, default_exit=EXIT_UNAVAILABLE)
        if converted is not None:
            raise converted from None
        raise CliError(
            f"Review server failed: {clean_message(str(exc)) or type(exc).__name__}",
            EXIT_UNAVAILABLE,
        ) from None
    return EXIT_OK


def run_review(
    positional: str | None = None,
    project_option: str | None = None,
    *,
    no_open: bool = False,
    port: int = 0,
) -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not (0 <= port <= 65535):
        raise CliError("--port must be an integer between 0 and 65535.", EXIT_INVALID)
    project_id = resolve_project_id(positional, project_option)

    service = _backend.get_service()
    if project_id is not None:
        try:
            exists = _backend.project_exists(service, project_id)
        except Exception as exc:
            if os.environ.get("TAKEFORK_DEBUG"):
                raise
            raise cli_error_from(exc, default_exit=EXIT_INVALID) from None
        if not exists:
            if project_id == "sample":
                hint = (
                    f"Run `takefork sample --project {project_id}` first to load the "
                    "offline sample, then retry `takefork review`."
                )
            else:
                hint = (
                    "Load the offline sample with `takefork sample --project sample` "
                    "or analyse a recording with `takefork analyse` first."
                )
            raise CliError(
                f"Project '{project_id}' does not exist in this data directory. {hint}",
                EXIT_INVALID,
                code="not_found",
            )

    return serve_review(
        service,
        project_id=project_id,
        port=port,
        open_browser=not no_open,
    )
