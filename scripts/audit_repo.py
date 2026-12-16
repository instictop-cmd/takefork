#!/usr/bin/env python3
"""Pre-release audit for secrets, personal paths and attribution trailers.

Scans repository files (tracked plus untracked, excluding ignored paths) for
high-signal credential patterns, the builder's absolute home path and AI
attribution trailers. Also checks that a few required release files exist.
Exits 1 if anything suspicious is found. This is a safety net, not a substitute
for reviewing diffs and git history before publishing.

Usage: python scripts/audit_repo.py [--include-untracked]
"""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "build",
    "dist",
    "coverage",
    "htmlcov",
    "tmp",
    ".takefork",
    ".generated",
    "screenshots",
    "report",
}
SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp4",
    ".webm",
    ".mov",
    ".wav",
    ".mp3",
    ".zip",
    ".gz",
    ".sqlite",
    ".sqlite3",
    ".pdf",
    ".pyc",
    ".wasm",
}

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google-api-key", re.compile(r"AIza[0-9A-Za-z_\-]{30,}")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}\b")),
    ("openai-like-key", re.compile(r"\bsk-[A-Za-z0-9]{32,}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("gemini-key-assignment", re.compile(r"GEMINI_API_KEY\s*=\s*['\"]?[A-Za-z0-9_\-]{20,}")),
    ("home-path", re.compile(r"/Users/shubhamagrawal\b")),
    ("claude-coauthor", re.compile(r"Co-Authored-By:\s*Claude", re.IGNORECASE)),
    ("claude-attribution", re.compile(r"noreply@anthropic\.com", re.IGNORECASE)),
]

FORBIDDEN_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "secrets.json",
    "service-account.json",
}

REQUIRED_FILES = [
    "LICENSE",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "docs/privacy.md",
    "docs/setup.md",
    "docs/architecture.md",
    "docs/decisions.md",
    "docs/limitations.md",
    "docs/release-checklist.md",
    ".github/workflows/ci.yml",
]


def _tracked_files() -> set[Path]:
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=ROOT, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {ROOT / p for p in out.decode("utf-8", "replace").split("\0") if p}


def _iter_repo_files(include_untracked: bool) -> list[Path]:
    files: list[Path] = []
    if include_untracked:
        for path in ROOT.rglob("*"):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(ROOT).parts
            if any(part in SKIP_DIRS for part in rel_parts):
                continue
            files.append(path)
    else:
        files = [p for p in _tracked_files() if p.is_file()]
    return sorted(files)


def scan() -> list[str]:
    problems: list[str] = []
    for name in REQUIRED_FILES:
        if not (ROOT / name).is_file():
            problems.append(f"missing required file: {name}")
    files = _iter_repo_files(include_untracked=True)
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if rel == "scripts/audit_repo.py":
            # The scanner necessarily contains its own detection patterns.
            continue
        if path.name in FORBIDDEN_FILENAMES or path.suffix in {".pem", ".key"}:
            # The vendored font/site checks may include public licence text;
            # keys with these names are never expected in a source repo.
            problems.append(f"suspicious file name: {rel}")
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if "package-lock.json" in rel or "uv.lock" in rel:
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            problems.append(f"unreadable file {rel}: {exc}")
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", "replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            for label, pattern in PATTERNS:
                if pattern.search(line):
                    # Documentation fingerprints that explicitly describe a
                    # forbidden pattern are still shown; review before release.
                    problems.append(f"{label}: {rel}:{line_no}: {line.strip()[:140]}")
    # Commit attribution check across history (catches amended-out trailers
    # only if they still exist in reachable objects).
    try:
        log = subprocess.check_output(
            ["git", "log", "--all", "--format=%H%x00%an <%ae>%x00%B%x1e"],
            cwd=ROOT,
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", "replace")
    except (OSError, subprocess.CalledProcessError):
        log = ""
    for entry in log.split("\x1e"):
        if not entry.strip():
            continue
        parts = entry.strip("\n").split("\x00")
        if len(parts) < 3:
            continue
        sha, author, body = parts[0], parts[1], "\x00".join(parts[2:])
        if "claude" in author.lower() or "anthropic" in author.lower():
            problems.append(f"commit author looks automated: {sha[:10]} {author}")
        if re.search(
            r"Co-Authored-By:\s*Claude|Generated with\[?Claude|noreply@anthropic", body, re.I
        ):
            problems.append(f"commit message has AI attribution: {sha[:10]}")
    # Keep output stable and unique.
    return sorted(set(problems))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-untracked", action="store_true", default=True)
    parser.parse_args()
    problems = scan()
    if problems:
        print(f"audit_repo: {len(problems)} finding(s) — review each before release:")
        for item in problems:
            print(f"  - {item}")
        return 1
    print("audit_repo: no high-signal secrets, personal paths or AI attribution found")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
