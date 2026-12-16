"""Filesystem locations for runtime data and bundled assets."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "takefork"
APP_AUTHOR = "Tolti Labs"
_ENV_DATA = "TAKEFORK_DATA_DIR"
_ENV_SAMPLE = "TAKEFORK_SAMPLE_DIR"


def repo_root() -> Path:
    """Best-effort repository root when running from a checkout."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists() and (parent / "src").exists():
            return parent
    return here.parents[3]


def data_dir() -> Path:
    """Managed, user-local data directory. Override with ``TAKEFORK_DATA_DIR``."""
    override = os.environ.get(_ENV_DATA)
    base = Path(override).expanduser() if override else Path(user_data_dir(APP_NAME, APP_AUTHOR))
    return base.resolve()


def db_path() -> Path:
    return data_dir() / "takefork.sqlite3"


def projects_root() -> Path:
    return data_dir() / "projects"


def project_dir(project_id: str) -> Path:
    return projects_root() / project_id


def exports_root() -> Path:
    return data_dir() / "exports"


def bundled_dir(name: str) -> Path:
    """Return a directory shipped inside the package (``web`` or ``sample_data``)."""
    candidate = Path(__file__).resolve().parent / name
    if candidate.is_dir():
        return candidate
    return candidate


def sample_data_dir() -> Path:
    """Bundled/canonical sample assets.

    Resolution order: ``TAKEFORK_SAMPLE_DIR``, packaged ``sample_data``,
    then ``examples/sample`` in a source checkout.
    """
    override = os.environ.get(_ENV_SAMPLE)
    if override:
        return Path(override).expanduser().resolve()
    packaged = bundled_dir("sample_data")
    if (packaged / "manifest.json").exists():
        return packaged
    return repo_root() / "examples" / "sample"


def review_web_dir() -> Path:
    """Built review UI. Packaged copy wins; source checkout falls back to apps/review/dist."""
    packaged = bundled_dir("web")
    if (packaged / "index.html").exists():
        return packaged
    return repo_root() / "apps" / "review" / "dist"


def static_site_dir() -> Path:
    return repo_root() / "apps" / "site" / "dist"
