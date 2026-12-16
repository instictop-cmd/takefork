#!/usr/bin/env bash
# Reproduce examples/sample/recording.mp4, posters and capture.json from the
# staged mock waitlist. Requirements: repo .venv (OpenCV/NumPy/Pydantic),
# FFmpeg + ffprobe on PATH, Node with playwright-core and Google Chrome.
#
#   ./examples/mock-waitlist/capture.sh
#   NODE_PATH=/opt/homebrew/lib/node_modules ./examples/mock-waitlist/capture.sh
#   CAPTURE_DIR=tmp/x SAMPLE_OUT_DIR=tmp/y ./examples/mock-waitlist/capture.sh
#
# The raw WebM and event log are written under tmp/ (git-ignored) and are not
# part of the fixture inputs.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CAPTURE_DIR="${CAPTURE_DIR:-$ROOT/tmp/capture/mock-waitlist}"
SAMPLE_OUT_DIR="${SAMPLE_OUT_DIR:-$ROOT/examples/sample}"
export NODE_PATH="${NODE_PATH:-/opt/homebrew/lib/node_modules}"

node "$ROOT/examples/mock-waitlist/capture.cjs" --out-dir "$CAPTURE_DIR"
"$ROOT/.venv/bin/python" "$ROOT/examples/mock-waitlist/encode_recording.py" \
  --webm "$CAPTURE_DIR/raw.webm" \
  --events "$CAPTURE_DIR/events.json" \
  --out-dir "$SAMPLE_OUT_DIR"
