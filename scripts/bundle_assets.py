#!/usr/bin/env python3
"""Bundle the built review UI and minimal sample fixture into the Python package.

The runtime wheel/editable install must serve the review UI and load the offline
sample without Node, network access or an API key. This script copies artifacts
from the source tree into ``src/takefork/web/`` and ``src/takefork/sample_data/``.
Those bundled copies are intentionally committed so ``uv sync`` alone is enough.

Usage: python scripts/bundle_assets.py [--skip-web] [--skip-sample]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "takefork"
PKG_WEB = SRC / "web"
PKG_SAMPLE = SRC / "sample_data"

SAMPLE_FILES = [
    "recording.mp4",
    "manifest.json",
    "fixture_observations.json",
    "sample_meta.json",
]
SAMPLE_DIRS = ["posters"]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fail(message: str) -> None:
    print(f"bundle_assets: error: {message}", file=sys.stderr)
    raise SystemExit(1)


def bundle_web() -> dict[str, object]:
    dist = ROOT / "apps" / "review" / "dist"
    index = dist / "index.html"
    if not index.is_file():
        _fail(
            "apps/review/dist/index.html is missing. Build the review UI first: "
            "cd apps/review && npm ci && npm run build"
        )
    if PKG_WEB.exists():
        shutil.rmtree(PKG_WEB)
    shutil.copytree(dist, PKG_WEB)
    # Only the built bundle belongs in the package; never source maps with
    # local absolute paths or dev caches.
    for map_file in PKG_WEB.rglob("*.map"):
        map_file.unlink()
    files = [p for p in PKG_WEB.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    info = {
        "bundle": "review",
        "files": len(files),
        "bytes": total,
        "index_sha256": _sha256(PKG_WEB / "index.html"),
    }
    print(f"bundled review UI: {len(files)} files, {total / 1024:.1f} KiB")
    return info


def bundle_sample() -> dict[str, object]:
    source = ROOT / "examples" / "sample"
    missing = [name for name in SAMPLE_FILES if not (source / name).is_file()]
    if missing:
        _fail(f"canonical sample files missing under examples/sample: {', '.join(missing)}")
    if PKG_SAMPLE.exists():
        shutil.rmtree(PKG_SAMPLE)
    PKG_SAMPLE.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for name in SAMPLE_FILES:
        shutil.copy2(source / name, PKG_SAMPLE / name)
        copied.append(name)
    for dirname in SAMPLE_DIRS:
        src_dir = source / dirname
        if src_dir.is_dir():
            shutil.copytree(src_dir, PKG_SAMPLE / dirname)
            copied.extend(
                str(p.relative_to(source)) for p in sorted(src_dir.rglob("*")) if p.is_file()
            )
    manifest = json.loads((PKG_SAMPLE / "manifest.json").read_text(encoding="utf-8"))
    info = {
        "bundle": "sample",
        "files": copied,
        "recording_sha256": _sha256(PKG_SAMPLE / "recording.mp4"),
        "manifest_schema_version": manifest.get("schema_version"),
        "origin": manifest.get("origin"),
    }
    print(f"bundled sample fixture: {len(copied)} files")
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-web", action="store_true")
    parser.add_argument("--skip-sample", action="store_true")
    args = parser.parse_args()
    summary: dict[str, object] = {}
    if not args.skip_web:
        summary["web"] = bundle_web()
    if not args.skip_sample:
        summary["sample"] = bundle_sample()
    report = ROOT / "build" / "bundle-info.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
