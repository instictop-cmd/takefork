"""TakeFork command-line entry point (Typer app: ``takefork.cli.main:app``)."""

# ruff: noqa: B008 - Typer options are declared in parameter defaults by design.

from __future__ import annotations

import os
from collections.abc import Callable

import typer

from takefork.cli import (
    _analyse,
    _doctor,
    _export,
    _io,
    _query,
    _review,
    _sample,
)
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    CliError,
    classify_service_error,
    clean_message,
)

app = typer.Typer(
    name="takefork",
    help=(
        "Keep the demo. Save the bug. Turn one screen recording into a clean demo "
        "and a clip of what went wrong."
    ),
    epilog=(
        "Exit codes: 0 success (including zero query hits); 2 invalid input; "
        "3 unavailable dependency or credential; 4 partial analysis; "
        "5 review needed; 6 render failure."
    ),
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


def _exit(fn: Callable[[], int]) -> None:
    """Run a command body, map expected errors to documented exit codes."""
    code = EXIT_OK
    try:
        code = int(fn())
    except typer.Exit:  # pragma: no cover - commands return ints
        raise
    except CliError as exc:
        _io.err_line(f"Error: {exc.message}")
        code = exc.exit_code
    except BrokenPipeError:
        code = EXIT_OK
    except KeyboardInterrupt:
        _io.err_line("Cancelled.")
        code = EXIT_INVALID
    except Exception as exc:  # noqa: BLE001 - never leak tracebacks to users
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = classify_service_error(exc, default_exit=EXIT_INVALID)
        if converted is not None:
            _io.err_line(f"Error: {converted.message}")
            code = converted.exit_code
        else:
            message = clean_message(str(exc)) or type(exc).__name__
            _io.err_line(f"Error: {message}")
            code = EXIT_INVALID
    raise typer.Exit(code=code)


@app.command()
def doctor() -> None:
    """Check local prerequisites (no network)."""
    _exit(_doctor.run_doctor)


@app.command()
def sample(
    project: str = typer.Option(
        "sample",
        "--project",
        help="Project id to seed with the bundled offline sample.",
    ),
) -> None:
    """Load the bundled offline sample."""
    _exit(lambda: _sample.run_sample(project))


@app.command()
def review(
    project: str | None = typer.Argument(
        None, help="Project id to open. Omit to start at the home page."
    ),
    project_option: str | None = typer.Option(
        None,
        "--project",
        help="Project id to open (alternative to the positional PROJECT).",
    ),
    no_open: bool = typer.Option(
        False, "--no-open", help="Do not open a browser automatically."
    ),
    port: int = typer.Option(
        0,
        "--port",
        min=0,
        max=65535,
        help="Loopback port to bind on 127.0.0.1 (0 picks an available port).",
    ),
) -> None:
    """Start the local review server on 127.0.0.1."""
    _exit(
        lambda: _review.run_review(
            project, project_option, no_open=no_open, port=port
        )
    )


@app.command()
def analyse(
    recording: str = typer.Argument(..., help="Path to the local recording to analyse."),
    project: str = typer.Option(..., "--project", help="Project id to create."),
    task: str = typer.Option(..., "--task", help="What the user is trying to do."),
    success: str = typer.Option(..., "--success", help="Visible success cue."),
    max_requests: int | None = typer.Option(
        None,
        "--max-requests",
        help=(
            "Hard ceiling on outbound provider requests (1-200). Required with "
            "--allow-send for unattended runs; defaults to 60 interactively."
        ),
    ),
    detectors: str | None = typer.Option(
        None,
        "--detectors",
        help="Path to a custom detector YAML file (version: 1).",
    ),
    allow_send: bool = typer.Option(
        False,
        "--allow-send",
        help="Approve sending; unattended use also requires an explicit --max-requests.",
    ),
    include: list[str] | None = typer.Option(
        None,
        "--include",
        help=(
            "Included source range START-END (repeatable): e.g. 0-10s, 18s-32s, "
            "0:10-0:32 or millisecond bounds."
        ),
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Print the final summary JSON to stdout (progress stays on stderr).",
    ),
) -> None:
    """Plan, disclose and run live Gemini analysis."""
    _exit(
        lambda: _analyse.run_analyse(
            recording,
            project,
            task,
            success,
            max_requests=max_requests,
            detectors_path=detectors,
            allow_send=allow_send,
            include=include,
            json_output=json_output,
        )
    )


@app.command()
def query(
    project: str = typer.Argument(..., help="Project id with stored observations."),
    where: str = typer.Option(
        ..., "--where", help="Restricted query expression, e.g. 'error >= 0.85'."
    ),
    before: str = typer.Option(
        "0", "--before", help="Pre-padding around matches (e.g. 5s, 500ms, 0)."
    ),
    after: str = typer.Option(
        "0", "--after", help="Post-padding around matches (e.g. 3s, 500ms, 0)."
    ),
    output_format: str = typer.Option(
        "table", "--format", help="Output format: json or table."
    ),
    run_id: str | None = typer.Option(
        None, "--run-id", help="Query a specific stored run instead of the latest."
    ),
) -> None:
    """Query stored observations locally (no provider calls)."""
    _exit(
        lambda: _query.run_query(
            project,
            where,
            before=before,
            after=after,
            output_format=output_format,
            run_id=run_id,
        )
    )


@app.command()
def export(
    project: str = typer.Argument(..., help="Project id to export."),
    demo: bool = typer.Option(False, "--demo", help="Export demo.mp4."),
    evidence: bool = typer.Option(
        False, "--evidence", help="Export evidence clips (requires confirmation)."
    ),
    report: bool = typer.Option(False, "--report", help="Export report.md."),
    out: str | None = typer.Option(
        None, "--out", help="Destination directory (required)."
    ),
    revision: int | None = typer.Option(
        None, "--revision", help="Export a specific review revision (must match)."
    ),
    confirm_evidence: bool = typer.Option(
        False,
        "--confirm-evidence",
        help="Confirm evidence clip export after reviewing exact ranges.",
    ),
    overwrite: bool = typer.Option(
        False, "--overwrite", help="Allow replacing existing files at the destination."
    ),
    no_manifest: bool = typer.Option(
        False,
        "--no-manifest",
        help=(
            "Skip manifest.json (written automatically when clips or a report are "
            "exported)."
        ),
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print the export summary JSON to stdout."
    ),
) -> None:
    """Export demo, evidence clips, report and manifest."""
    _exit(
        lambda: _export.run_export(
            project,
            demo=demo,
            evidence=evidence,
            report=report,
            out=out,
            revision=revision,
            confirm_evidence=confirm_evidence,
            overwrite=overwrite,
            no_manifest=no_manifest,
            json_output=json_output,
        )
    )


@app.command("verify-live")
def verify_live(
    recording: str = typer.Argument(
        ..., help="Path to a local recording for a real provider check."
    ),
    task: str = typer.Option(
        _analyse.VERIFY_DEFAULT_TASK,
        "--task",
        help="Task text sent to the provider.",
    ),
    success: str = typer.Option(
        _analyse.VERIFY_DEFAULT_SUCCESS,
        "--success",
        help="Visible success cue sent to the provider.",
    ),
    max_requests: int | None = typer.Option(
        None,
        "--max-requests",
        help="Explicit outbound request ceiling (1-200); required.",
    ),
    allow_send: bool = typer.Option(
        False, "--allow-send", help="Explicit opt-in to send frames; required."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print the verification summary JSON to stdout."
    ),
) -> None:
    """Run an opt-in live Gemini check (no fixture fallback)."""
    _exit(
        lambda: _analyse.run_verify_live(
            recording,
            task=task,
            success=success,
            max_requests=max_requests,
            allow_send=allow_send,
            json_output=json_output,
        )
    )


if __name__ == "__main__":  # pragma: no cover
    app(prog_name="takefork")
