#!/usr/bin/env python3
"""Regenerate the canonical offline sample exports with the real CLI.

Runs `takefork sample` in a throwaway data directory, exports demo/evidence/
report/manifest from the reviewed sample through the normal local CLI (no key,
no network), verifies the expected files, and atomically replaces
`examples/sample/output/`.

Usage: python scripts/build_sample_exports.py [--keep-temp]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = ROOT / "examples" / "sample"
OUTPUT_DIR = SAMPLE_DIR / "output"
EXPECTED = [
    "demo.mp4",
    "evidence/attempt-a.mp4",
    "report.md",
    "manifest.json",
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(args: list[str], *, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(f"command failed ({proc.returncode}): {' '.join(args)}\n")
        if proc.stdout:
            sys.stderr.write("stdout:\n" + proc.stdout + "\n")
        if proc.stderr:
            sys.stderr.write("stderr:\n" + proc.stderr + "\n")
        raise SystemExit(proc.returncode)
    return proc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    python = sys.executable
    tmp_root = Path(tempfile.mkdtemp(prefix="takefork-sample-export-"))
    data_dir = tmp_root / "data"
    out_dir = tmp_root / "output"
    env = os.environ.copy()
    env.pop("GEMINI_API_KEY", None)
    env.pop("GOOGLE_API_KEY", None)
    env["TAKEFORK_DATA_DIR"] = str(data_dir)
    env["TAKEFORK_SAMPLE_DIR"] = str(SAMPLE_DIR)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")

    try:
        _run([python, "-m", "takefork", "sample", "--project", "sample"], env=env, cwd=ROOT)
        proc = _run(
            [
                python,
                "-m",
                "takefork",
                "export",
                "sample",
                "--demo",
                "--evidence",
                "--report",
                "--out",
                str(out_dir),
                "--confirm-evidence",
                "--json",
            ],
            env=env,
            cwd=ROOT,
        )
        # The JSON summary is the stdout contract; validate it parses so a
        # future CLI regression is caught here.
        json.loads(proc.stdout)

        missing = [name for name in EXPECTED if not (out_dir / name).is_file()]
        if missing:
            sys.stderr.write("missing expected output files: " + ", ".join(missing) + "\n")
            return 1

        staging = SAMPLE_DIR / ".output.staging"
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(out_dir, staging)
        if OUTPUT_DIR.exists():
            old = SAMPLE_DIR / ".output.previous"
            if old.exists():
                shutil.rmtree(old)
            OUTPUT_DIR.rename(old)
            staging.rename(OUTPUT_DIR)
            shutil.rmtree(old)
        else:
            staging.rename(OUTPUT_DIR)

        print("canonical sample exports written to examples/sample/output:")
        for name in EXPECTED:
            path = OUTPUT_DIR / name
            print(f"  {name}: {path.stat().st_size} bytes sha256={_sha256(path)}")
        manifest = json.loads((OUTPUT_DIR / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("origin") != "sample_hand_labeled":
            sys.stderr.write("unexpected manifest origin\n")
            return 1
        return 0
    finally:
        if args.keep_temp:
            print(f"kept temporary directory: {tmp_root}")
        else:
            shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
