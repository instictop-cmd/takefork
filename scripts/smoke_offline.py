#!/usr/bin/env python3
"""Offline acceptance smoke test for the canonical sample (T01/T02/T08 subset).

Runs the real CLI against a temporary data directory with provider keys removed
and no network-dependent commands:

  sample -> query -> export demo/evidence/report/manifest -> verify outputs
  -> collision refusal -> explicit overwrite -> verify source hash unchanged.

Usage: python scripts/smoke_offline.py [--keep]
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
SAMPLE = ROOT / "examples" / "sample"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_cli(
    args: list[str], env: dict[str, str], *, expect: int = 0
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-m", "takefork", *args]
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, text=True, capture_output=True, check=False)
    if proc.returncode != expect:
        print(
            f"FAIL: {' '.join(args)} exited {proc.returncode}, expected {expect}", file=sys.stderr
        )
        print("stdout:\n" + proc.stdout, file=sys.stderr)
        print("stderr:\n" + proc.stderr, file=sys.stderr)
        raise SystemExit(1)
    return proc


def ffprobe(path: Path) -> dict:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(path),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"ffprobe failed for {path}: {proc.stderr}")
    return json.loads(proc.stdout)


def check_video(path: Path, expected_duration_ms: int, label: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise SystemExit(f"FAIL: missing output {label}: {path}")
    info = ffprobe(path)
    duration_ms = float(info["format"]["duration"]) * 1000
    if abs(duration_ms - expected_duration_ms) > 120:
        raise SystemExit(
            f"FAIL: {label} duration {duration_ms:.1f} ms, expected ~{expected_duration_ms} ms"
        )
    streams = info.get("streams", [])
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if len(video) != 1 or audio:
        raise SystemExit(f"FAIL: {label} must have one video stream and no audio: {streams}")
    if video[0].get("width") != 1280 or video[0].get("height") != 800:
        raise SystemExit(f"FAIL: {label} dimensions changed: {video[0]}")
    if video[0].get("codec_name") != "h264":
        raise SystemExit(f"FAIL: {label} codec is not H.264: {video[0]}")
    print(f"  ok {label}: {duration_ms:.0f} ms, {path.stat().st_size} bytes")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="Keep the temp directory.")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="takefork-smoke-"))
    data_dir = tmp / "data"
    out_dir = tmp / "out"
    env = os.environ.copy()
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        env.pop(key, None)
    env["TAKEFORK_DATA_DIR"] = str(data_dir)
    env["TAKEFORK_SAMPLE_DIR"] = str(SAMPLE)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    source_before = sha256_file(SAMPLE / "recording.mp4")

    try:
        print("1. seed sample offline")
        run_cli(["sample", "--project", "sample"], env)

        print("2. query stored fixture observations (zero padding)")
        q = run_cli(["query", "sample", "--where", "error >= 0.85", "--format", "json"], env)
        result = json.loads(q.stdout)
        pts = [m["pts_ms"] for m in result["matches"]]
        if 10000 not in pts or 11000 not in pts:
            raise SystemExit(f"FAIL: expected error matches at 10000 and 11000 ms, got {pts}")
        if result.get("before_ms") != 0 or result.get("after_ms") != 0 or result.get("intervals"):
            raise SystemExit(
                f"FAIL: default query should have zero padding and no intervals: {result}"
            )
        if result.get("origin") == "live_gemini" or any(
            not (0.85 <= m["scores"].get("error", 0) <= 1.0) for m in result["matches"]
        ):
            raise SystemExit("FAIL: unexpected query scores/origin")
        print(f"  ok matches at {pts}")

        print("3. export canonical demo/evidence/report/manifest")
        run_cli(
            [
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
            env,
        )
        check_video(out_dir / "demo.mp4", 14000, "demo.mp4")
        check_video(out_dir / "evidence" / "attempt-a.mp4", 10000, "evidence/attempt-a.mp4")
        manifest_path = out_dir / "manifest.json"
        report_path = out_dir / "report.md"
        if not manifest_path.is_file() or not report_path.is_file():
            raise SystemExit("FAIL: report.md or manifest.json missing")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        canonical = json.loads((SAMPLE / "manifest.json").read_text(encoding="utf-8"))
        if manifest != canonical:
            raise SystemExit(
                "FAIL: exported manifest differs from canonical sample manifest:\n"
                + json.dumps(manifest, indent=2)
            )
        report = report_path.read_text(encoding="utf-8")
        if "Cause unknown." not in report:
            raise SystemExit("FAIL: report is missing the required 'Cause unknown.' line")
        if "evidence/attempt-a.mp4" not in report:
            raise SystemExit("FAIL: report does not link the evidence clip")
        for weak in ("live_gemini", "http://", "https://generativelanguage"):
            if weak in report:
                raise SystemExit(f"FAIL: report contains unexpected token {weak!r}")
        if "demo.mp4" not in report:
            raise SystemExit("FAIL: report does not mention demo.mp4")
        print(f"  ok report {report_path.stat().st_size} bytes, manifest matches canonical")

        # Report links must resolve relative to report location.
        for rel in ("evidence/attempt-a.mp4", "demo.mp4"):
            if not (out_dir / rel).is_file():
                raise SystemExit(f"FAIL: report link target missing: {rel}")

        print("4. collision refusal (no silent overwrite)")
        before = {p: sha256_file(out_dir / p) for p in ("demo.mp4", "report.md", "manifest.json")}
        clash = run_cli(
            [
                "export",
                "sample",
                "--demo",
                "--evidence",
                "--report",
                "--out",
                str(out_dir),
                "--confirm-evidence",
            ],
            env,
            expect=2,
        )
        after = {p: sha256_file(out_dir / p) for p in ("demo.mp4", "report.md", "manifest.json")}
        if before != after:
            raise SystemExit("FAIL: collision refusal modified existing files")
        if "overwrite" not in (clash.stderr + clash.stdout).lower():
            print("  note: collision message did not mention overwrite", file=sys.stderr)
        print("  ok collision refused and existing files untouched")

        print("5. explicit overwrite")
        run_cli(
            [
                "export",
                "sample",
                "--demo",
                "--evidence",
                "--report",
                "--out",
                str(out_dir),
                "--confirm-evidence",
                "--overwrite",
            ],
            env,
        )
        check_video(out_dir / "demo.mp4", 14000, "demo.mp4 (overwrite)")
        check_video(
            out_dir / "evidence" / "attempt-a.mp4", 10000, "evidence/attempt-a.mp4 (overwrite)"
        )

        print("6. source hash unchanged")
        if sha256_file(SAMPLE / "recording.mp4") != source_before:
            raise SystemExit("FAIL: source recording hash changed")
        print(f"  ok sha256={source_before}")

        print("PASS: offline canonical smoke test")
        return 0
    finally:
        if args.keep:
            print(f"kept temp directory: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
