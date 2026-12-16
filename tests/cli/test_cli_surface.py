from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from takefork.cli._errors import EXIT_INVALID, EXIT_OK

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_root_help_lists_all_commands(cli):
    result = cli(["--help"])
    assert result.exit_code == EXIT_OK
    for command in ("doctor", "sample", "review", "analyse", "query", "export", "verify-live"):
        assert command in result.stdout
    assert "Exit codes:" in result.stdout
    assert "render failure" in result.stdout
    assert result.stderr == ""


def test_no_args_shows_help(cli):
    result = cli([])
    # Typer's no_args_is_help exits 2 with help text in Click 8.
    assert result.exit_code in {EXIT_OK, 2}
    assert "Usage:" in (result.stdout + result.stderr)


@pytest.mark.parametrize(
    ("command", "expected_options"),
    [
        ("doctor", []),
        ("sample", ["--project"]),
        ("review", ["--project", "--no-open", "--port"]),
        (
            "analyse",
            [
                "--project",
                "--task",
                "--success",
                "--max-requests",
                "--detectors",
                "--allow-send",
                "--include",
                "--json",
            ],
        ),
        (
            "query",
            ["--where", "--before", "--after", "--format", "--run-id"],
        ),
        (
            "export",
            [
                "--demo",
                "--evidence",
                "--report",
                "--out",
                "--revision",
                "--confirm-evidence",
                "--overwrite",
                "--no-manifest",
                "--json",
            ],
        ),
        (
            "verify-live",
            ["--task", "--success", "--max-requests", "--allow-send", "--json"],
        ),
    ],
)
def test_command_help_surface(cli, command, expected_options):
    result = cli([command, "--help"])
    assert result.exit_code == EXIT_OK
    for option in expected_options:
        assert option in result.stdout, f"{command} help missing {option}"
    assert result.stderr == ""


@pytest.mark.parametrize(
    "args",
    [
        ["analyse"],
        ["analyse", "recording.mp4"],
        ["analyse", "recording.mp4", "--project", "trial"],
        ["query", "sample"],
        ["query", "sample", "--where"],
        ["export"],
        ["export", "sample"],
        ["verify-live"],
        ["review", "--port"],
        ["review", "--port", "not-an-int"],
        ["doctor", "extra-argument"],
    ],
)
def test_click_usage_errors_exit_two(cli, args):
    result = cli(args)
    assert result.exit_code == EXIT_INVALID
    assert "Traceback" not in (result.stdout + result.stderr)


def test_module_entrypoint_runs_help():
    proc = subprocess.run(
        [sys.executable, "-m", "takefork", "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == EXIT_OK
    assert "takefork" in (proc.stdout + proc.stderr).lower()
    for command in ("doctor", "sample", "review", "analyse", "query", "export", "verify-live"):
        assert command in proc.stdout


def test_installed_console_script_runs_help():
    script = Path(sys.executable).with_name("takefork")
    if not script.exists():
        pytest.skip("console script not installed in this environment")
    proc = subprocess.run(
        [str(script), "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == EXIT_OK
    assert "analyse" in proc.stdout


def test_unknown_command_exits_two(cli):
    result = cli(["not-a-command"])
    assert result.exit_code == EXIT_INVALID
    assert "No such command" in (result.stdout + result.stderr)
