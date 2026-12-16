"""Small shared argument validators."""

from __future__ import annotations

import re

from takefork.cli._errors import EXIT_INVALID, CliError

PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")


def validate_project_id(project_id: str, *, flag: str = "--project") -> str:
    value = (project_id or "").strip()
    if not value:
        raise CliError(f"{flag} must not be empty.", EXIT_INVALID)
    if not PROJECT_ID_RE.match(value):
        raise CliError(
            f"Invalid project id '{value}': use 1-48 letters, digits, '-' or '_', "
            "starting with a letter or digit.",
            EXIT_INVALID,
        )
    return value
