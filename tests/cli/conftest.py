from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent))

from takefork.cli.main import app  # noqa: E402


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def cli(runner):
    def invoke(args, **kwargs):
        kwargs.setdefault("catch_exceptions", False)
        return runner.invoke(app, args, **kwargs)

    return invoke
