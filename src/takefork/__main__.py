"""Allow ``python -m takefork`` to run the CLI."""

from __future__ import annotations

from takefork.cli.main import app

if __name__ == "__main__":
    app(prog_name="takefork")
