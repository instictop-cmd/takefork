#!/usr/bin/env python3
"""Encode the canonical TakeFork sample recording from the raw browser capture.

Pipeline (all deterministic, no network):
  1. Read the raw Playwright WebM and per-frame event log (``capture.cjs``).
  2. Locate timeline t=0 (stage begin) by *frame content*: the first raw frame
     whose center-region mean luma rises from the dark standby slate (<=100)
     to the light app (>=150), sustained for the rest of the clip.
  3. Trim from that frame and re-encode to H.264 yuv420p, 1280x800, 30 fps CFR,
     36.000 s (1080 frames), silent, faststart MP4.
  4. Probe the final MP4 and scan its decoded frames with OpenCV to measure
     when the vermilion error panel and pine success panel are actually visible
     (verifying the error is on screen at 10000 ms and success at 28000 ms).
  5. Extract the three JPEG posters with FFmpeg.
  6. Write ``examples/sample/capture.json`` with hashes, probe facts, actual
     event timings, tool versions, date and provenance.

Usage:
  .venv/bin/python examples/mock-waitlist/encode_recording.py
  .venv/bin/python examples/mock-waitlist/encode_recording.py \\
      --webm tmp/capture/mock-waitlist/raw.webm \\
      --events tmp/capture/mock-waitlist/events.json \\
      --out-dir examples/sample
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CAPTURE_DIR = ROOT / "tmp" / "capture" / "mock-waitlist"
DEFAULT_OUT_DIR = ROOT / "examples" / "sample"

PROVENANCE = "original staged footage; no third-party footage or logos"

TARGET = {
    "duration_ms": 36000,
    "width": 1280,
    "height": 800,
    "fps": 30,
    "frame_count": 1080,
    "video_codec": "h264",
    "pix_fmt": "yuv420p",
    "audio_streams": 0,
    "max_bytes": 8 * 1024 * 1024,
    "default_crf": 19,
}

# Center region used only for trim-anchor detection (raw WebM frames).
ANCHOR_ROI = {"x": 600, "y": 340, "w": 160, "h": 120}
ANCHOR_LIGHT_YAVG = 150.0
ANCHOR_DARK_YAVG = 100.0

# Poster frame indices at 30 fps: 1.000 s, 10.000 s, 28.000 s.
POSTERS = [
    {
        "file": "posters/capture-initial.jpg",
        "frame": 30,
        "pts_ms": 1000,
        "label": "initial waitlist form",
    },
    {
        "file": "posters/capture-a-failed.jpg",
        "frame": 300,
        "pts_ms": 10000,
        "label": "attempt A error: Couldn't join. Try again.",
    },
    {
        "file": "posters/capture-b-worked.jpg",
        "frame": 840,
        "pts_ms": 28000,
        "label": "attempt B success: You're on the list.",
    },
]

# Card pixel-color thresholds for measuring state visibility in final frames.
COLOR_THRESHOLD_PX = 1200
SUSTAINED_FRAMES = 3
VIEW_FADE_MS = 180  # keep in sync with .view.is-active animation in styles.css

SAMPLE_TIMES_MS = [
    0,
    1000,
    8000,
    9000,
    10000,
    11000,
    13000,
    14000,
    26000,
    27000,
    28000,
    29000,
    35000,
]


class EncodeError(RuntimeError):
    pass


def run(cmd: list[str], *, capture_stdout: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-8:])
        raise EncodeError(f"command failed ({proc.returncode}): {' '.join(cmd[:6])}...\n{tail}")
    return proc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def round1(value: float) -> float:
    return round(value * 10) / 10


def tool_version_line(executable: str, args: list[str], pattern: str) -> str:
    proc = run([executable, *args])
    text_line = (proc.stdout or proc.stderr or "").splitlines()[0]
    match = re.search(pattern, text_line)
    return match.group(1) if match else text_line.strip()


def ffprobe_json(ffprobe: str, path: Path, extra: list[str] | None = None) -> dict[str, Any]:
    cmd = [ffprobe, "-v", "error", "-print_format", "json", *(extra or []), str(path)]
    return json.loads(run(cmd).stdout)


# ---------------------------------------------------------------------------
# Raw capture analysis and trim anchor
# ---------------------------------------------------------------------------


def analyze_raw_luma(ffmpeg: str, raw_webm: Path) -> dict[str, Any]:
    """Print signalstats for the center ROI of every raw frame and parse YAVG."""
    roi = ANCHOR_ROI
    vf = f"crop={roi['w']}:{roi['h']}:{roi['x']}:{roi['y']},signalstats,metadata=mode=print:file=-"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(raw_webm),
        "-an",
        "-vf",
        vf,
        "-f",
        "null",
        "-",
    ]
    proc = run(cmd)

    frames: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in proc.stdout.splitlines():
        match = re.match(r"frame:\s*(\d+)\s+pts:\s*(\d+)\s+pts_time:([0-9.]+)", line)
        if match:
            current = {
                "index": int(match.group(1)),
                "pts": int(match.group(2)),
                "pts_time": float(match.group(3)),
                "yavg": None,
            }
            frames.append(current)
            continue
        if current is not None and "lavfi.signalstats.YAVG=" in line:
            current["yavg"] = float(line.split("=", 1)[1])
            current = None

    if len(frames) < 10 or any(frame["yavg"] is None for frame in frames):
        raise EncodeError("could not parse raw-frame luma statistics")

    yavg = [frame["yavg"] for frame in frames]
    anchor_index = next((i for i, value in enumerate(yavg) if value >= ANCHOR_LIGHT_YAVG), None)
    if anchor_index is None or anchor_index == 0:
        raise EncodeError("no light-app frame found in raw capture")

    pre = yavg[:anchor_index]
    post = yavg[anchor_index:]
    dark_max = max(pre)
    light_min = min(post)
    if dark_max > ANCHOR_DARK_YAVG:
        raise EncodeError(
            f"trim anchor ambiguous: pre-anchor max YAVG {dark_max:.2f} > {ANCHOR_DARK_YAVG}"
        )
    if light_min < ANCHOR_LIGHT_YAVG:
        raise EncodeError(
            f"trim anchor ambiguous: post-anchor min YAVG {light_min:.2f} < {ANCHOR_LIGHT_YAVG}"
        )

    anchor = frames[anchor_index]
    deltas = [frames[i]["pts_time"] - frames[i - 1]["pts_time"] for i in range(1, len(frames))]
    raw_fps = round(1.0 / statistics.median(deltas), 3) if deltas else None
    last_pts = frames[-1]["pts_time"]
    raw_duration_s = last_pts + (statistics.median(deltas) if deltas else 0.0)

    return {
        "anchor_frame_index": anchor_index,
        "anchor_pts_ms": int(round(anchor["pts_time"] * 1000)),
        "anchor_frame_pts": anchor["pts"],
        "pre_anchor_frames": anchor_index,
        "pre_anchor_yavg_max": round(dark_max, 2),
        "post_anchor_yavg_min": round(light_min, 2),
        "post_anchor_yavg_max": round(max(post), 2),
        "post_anchor_frames": len(post),
        "raw_frame_count": len(frames),
        "raw_fps": raw_fps,
        "raw_last_pts_ms": int(round(last_pts * 1000)),
        "raw_duration_ms_estimate": int(round(raw_duration_s * 1000)),
        "remaining_after_anchor_ms": int(round((raw_duration_s - anchor["pts_time"]) * 1000)),
        "anchor_neighbor_luma": [
            {
                "raw_frame": frames[i]["index"],
                "pts_ms": int(round(frames[i]["pts_time"] * 1000)),
                "yavg": round(yavg[i], 2),
            }
            for i in range(max(0, anchor_index - 2), min(len(frames), anchor_index + 3))
        ],
    }


# ---------------------------------------------------------------------------
# Encode
# ---------------------------------------------------------------------------


def encode_mp4(
    ffmpeg: str, raw_webm: Path, trim_start_s: float, destination: Path, crf: int
) -> None:
    tmp_out = destination.with_name(f".{destination.stem}.tmp.mp4")
    if tmp_out.exists():
        tmp_out.unlink()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-ss",
        f"{trim_start_s:.6f}",
        "-i",
        str(raw_webm),
        "-t",
        f"{TARGET['duration_ms'] / 1000:.3f}",
        "-frames:v",
        str(TARGET["frame_count"]),
        "-an",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-vf",
        f"fps={TARGET['fps']},format={TARGET['pix_fmt']}",
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-crf",
        str(crf),
        "-profile:v",
        "high",
        "-level",
        "4.0",
        "-pix_fmt",
        TARGET["pix_fmt"],
        "-r",
        str(TARGET["fps"]),
        "-fps_mode",
        "cfr",
        "-movflags",
        "+faststart",
        str(tmp_out),
    ]
    run(cmd, capture_stdout=False)
    if not tmp_out.exists() or tmp_out.stat().st_size == 0:
        raise EncodeError("ffmpeg produced no output file")
    os.replace(tmp_out, destination)


# ---------------------------------------------------------------------------
# Probing and MP4 structure
# ---------------------------------------------------------------------------


def top_level_boxes(path: Path) -> list[dict[str, Any]]:
    boxes: list[dict[str, Any]] = []
    total = path.stat().st_size
    with path.open("rb") as handle:
        offset = 0
        while offset + 8 <= total:
            handle.seek(offset)
            header = handle.read(8)
            if len(header) < 8:
                break
            size = int.from_bytes(header[:4], "big")
            box_type = header[4:8].decode("latin1")
            header_len = 8
            if size == 1:
                large = handle.read(8)
                if len(large) < 8:
                    break
                size = int.from_bytes(large, "big")
                header_len = 16
            elif size == 0:
                size = total - offset
            if size < header_len:
                break
            boxes.append({"type": box_type, "offset": offset, "size": size})
            offset += size
    return boxes


def parse_rate(rate: str) -> float | None:
    if not rate or rate in {"0/0"}:
        return None
    if "/" in rate:
        num, den = rate.split("/", 1)
        return float(num) / float(den) if float(den) else None
    return float(rate)


def probe_final(ffprobe: str, mp4: Path) -> dict[str, Any]:
    data = ffprobe_json(
        ffprobe,
        mp4,
        ["-count_frames", "-show_format", "-show_streams"],
    )
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if len(video_streams) != 1:
        raise EncodeError(f"expected exactly one video stream, found {len(video_streams)}")
    if audio_streams:
        raise EncodeError("final recording must be silent (no audio streams)")
    video = video_streams[0]

    duration_s = float(fmt.get("duration", 0.0))
    frame_count = int(video.get("nb_read_frames") or video.get("nb_frames") or 0)
    avg_fps = parse_rate(str(video.get("avg_frame_rate", "")))
    r_fps = parse_rate(str(video.get("r_frame_rate", "")))
    boxes = top_level_boxes(mp4)
    box_types = [b["type"] for b in boxes]
    moov = next((b for b in boxes if b["type"] == "moov"), None)
    mdat = next((b for b in boxes if b["type"] == "mdat"), None)
    faststart = bool(moov and mdat and moov["offset"] < mdat["offset"])

    # Frame PTS sequence (proves constant frame rate and exact start).
    pts_proc = run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "frame=pts_time",
            "-of",
            "csv=p=0",
            str(mp4),
        ]
    )
    pts = [float(line.strip().rstrip(",")) for line in pts_proc.stdout.splitlines() if line.strip()]
    expected_interval = 1.0 / TARGET["fps"]
    if not pts:
        raise EncodeError("ffprobe returned no frame timestamps")
    diffs = [pts[i] - pts[i - 1] for i in range(1, len(pts))]
    first_ms = int(round(pts[0] * 1000))
    last_ms = int(round(pts[-1] * 1000))
    cfr_ok = (
        len(pts) == TARGET["frame_count"]
        and abs(pts[0]) < 1e-6
        and all(abs(d - expected_interval) < 5e-4 for d in diffs)
    )

    facts = {
        "container": "mp4",
        "format_name": fmt.get("format_name"),
        "duration_ms": int(round(duration_s * 1000)),
        "duration_s": round(duration_s, 6),
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "fps": round(avg_fps, 3) if avg_fps else None,
        "avg_frame_rate": video.get("avg_frame_rate"),
        "r_frame_rate": video.get("r_frame_rate"),
        "r_frame_rate_value": round(r_fps, 3) if r_fps else None,
        "frame_count": frame_count,
        "video_codec": video.get("codec_name"),
        "profile": video.get("profile"),
        "level": video.get("level"),
        "pix_fmt": video.get("pix_fmt"),
        "audio_streams": len(audio_streams),
        "has_audio": bool(audio_streams),
        "size_bytes": mp4.stat().st_size,
        "bit_rate": int(fmt.get("bit_rate", 0) or 0),
        "faststart": faststart,
        "top_level_boxes": box_types,
        "moov_before_mdat": faststart,
        "cfr": {
            "ok": cfr_ok,
            "first_pts_ms": first_ms,
            "last_pts_ms": last_ms,
            "frame_interval_ms": round(statistics.mean(diffs) * 1000, 4) if diffs else None,
            "frame_interval_min_ms": round(min(diffs) * 1000, 4) if diffs else None,
            "frame_interval_max_ms": round(max(diffs) * 1000, 4) if diffs else None,
            "pts_samples": len(pts),
        },
    }
    return facts


def verify_final_facts(facts: dict[str, Any]) -> None:
    problems: list[str] = []
    if facts["duration_ms"] != TARGET["duration_ms"] or abs(facts["duration_s"] - 36.0) > 0.0005:
        problems.append(f"duration {facts['duration_s']} s != 36.000 s")
    if facts["width"] != TARGET["width"] or facts["height"] != TARGET["height"]:
        problems.append(f"dimensions {facts['width']}x{facts['height']} != 1280x800")
    if facts["video_codec"] != "h264":
        problems.append(f"video codec {facts['video_codec']} != h264")
    if facts["pix_fmt"] != "yuv420p":
        problems.append(f"pix_fmt {facts['pix_fmt']} != yuv420p")
    if facts["avg_frame_rate"] != "30/1" or facts["r_frame_rate"] != "30/1":
        problems.append(
            f"frame rates avg={facts['avg_frame_rate']} r={facts['r_frame_rate']} != 30/1"
        )
    if facts["frame_count"] != TARGET["frame_count"]:
        problems.append(f"frame count {facts['frame_count']} != {TARGET['frame_count']}")
    if not facts["cfr"]["ok"]:
        problems.append(f"frame timestamps are not 30 fps CFR: {facts['cfr']}")
    if facts["audio_streams"] != 0 or facts["has_audio"]:
        problems.append("audio stream present")
    if not facts["faststart"]:
        problems.append("moov atom is not before mdat (faststart missing)")
    if facts["size_bytes"] >= TARGET["max_bytes"]:
        problems.append(f"file size {facts['size_bytes']} >= {TARGET['max_bytes']} bytes")
    if problems:
        raise EncodeError("final recording failed verification: " + "; ".join(problems))


# ---------------------------------------------------------------------------
# Frame-level visibility checks (OpenCV)
# ---------------------------------------------------------------------------


def sustained_runs(values: list[int], threshold: int, min_len: int) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, value in enumerate(values + [0]):
        if value >= threshold:
            if start is None:
                start = index
        elif start is not None:
            if index - start >= min_len:
                runs.append((start, index - 1))
            start = None
    return runs


def frame_ms(index: int) -> int:
    return int(round(index * 1000 / TARGET["fps"]))


def analyze_final_frames(mp4: Path, boxes: dict[str, Any]) -> dict[str, Any]:
    try:
        import cv2
        import numpy as np
    except ImportError as exc:  # pragma: no cover - dependency check
        raise EncodeError(f"OpenCV/Numpy required for frame checks: {exc}") from exc

    card = boxes.get("form_card")
    if not card:
        raise EncodeError("events.json is missing boxes.form_card")
    x0 = int(round(card["x"] + 10))
    y0 = int(round(card["y"] + 10))
    x1 = int(round(card["x"] + card["w"] - 10))
    y1 = int(round(card["y"] + card["h"] - 10))

    capture = cv2.VideoCapture(str(mp4))
    if not capture.isOpened():
        raise EncodeError("OpenCV could not open the final recording")

    error_px: list[int] = []
    success_px: list[int] = []
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            crop = frame[y0:y1, x0:x1].astype(np.int16)
            blue = crop[:, :, 0]
            green = crop[:, :, 1]
            red = crop[:, :, 2]
            # Vermilion family (#BD3626 icon, #8E2116 heading, #BD3626 step bar).
            error_mask = (red > 120) & ((red - green) > 55) & ((red - blue) > 65)
            # Pine family (#176247 icon, #14543C heading, #176247 success step bar).
            success_mask = (green > 80) & ((green - red) > 35) & ((green - blue) > 12)
            error_px.append(int(np.count_nonzero(error_mask)))
            success_px.append(int(np.count_nonzero(success_mask)))
    finally:
        capture.release()

    if len(error_px) != TARGET["frame_count"]:
        raise EncodeError(f"decoded {len(error_px)} frames, expected {TARGET['frame_count']}")

    error_runs = sustained_runs(error_px, COLOR_THRESHOLD_PX, SUSTAINED_FRAMES)
    success_runs = sustained_runs(success_px, COLOR_THRESHOLD_PX, SUSTAINED_FRAMES)
    if len(error_runs) != 1:
        raise EncodeError(f"expected one sustained error-state run, found {error_runs}")
    if len(success_runs) != 1:
        raise EncodeError(f"expected one sustained success-state run, found {success_runs}")

    err_start, err_end = error_runs[0]
    suc_start, suc_end = success_runs[0]
    error_onset_ms = frame_ms(err_start)
    error_last_ms = frame_ms(err_end)
    success_onset_ms = frame_ms(suc_start)
    success_last_ms = frame_ms(suc_end)

    def px_at(values: list[int], ms: int) -> int:
        return values[int(round(ms * TARGET["fps"] / 1000))]

    samples = {
        str(ms): {
            "error_px": px_at(error_px, ms),
            "success_px": px_at(success_px, ms),
            "error_visible": px_at(error_px, ms) >= COLOR_THRESHOLD_PX,
            "success_visible": px_at(success_px, ms) >= COLOR_THRESHOLD_PX,
        }
        for ms in SAMPLE_TIMES_MS
    }

    # Diagnostics: make sure click ripples never approach the state threshold.
    pre_error_window = error_px[: int(8.6 * TARGET["fps"])]
    pre_success_window = success_px[: int(26.8 * TARGET["fps"])]

    checks = {
        "error_visible_at_10000": px_at(error_px, 10000) >= COLOR_THRESHOLD_PX,
        "error_not_visible_at_9000": px_at(error_px, 9000) < COLOR_THRESHOLD_PX,
        "error_visible_at_11000": px_at(error_px, 11000) >= COLOR_THRESHOLD_PX,
        "error_visible_at_13000": px_at(error_px, 13000) >= COLOR_THRESHOLD_PX,
        "error_gone_at_14000": px_at(error_px, 14000) < COLOR_THRESHOLD_PX,
        "error_onset_before_10000": error_onset_ms < 10000,
        "error_onset_after_9000": error_onset_ms > 9000,
        "error_gone_before_14000": error_last_ms < 14000,
        "success_visible_at_28000": px_at(success_px, 28000) >= COLOR_THRESHOLD_PX,
        "success_not_visible_at_27000": px_at(success_px, 27000) < COLOR_THRESHOLD_PX,
        "success_visible_at_29000": px_at(success_px, 29000) >= COLOR_THRESHOLD_PX,
        "success_visible_at_35000": px_at(success_px, 35000) >= COLOR_THRESHOLD_PX,
        "success_onset_before_28000": success_onset_ms < 28000,
        "success_onset_after_27000": success_onset_ms > 27000,
        "success_stays_until_end": success_last_ms >= 35000,
        "ripples_below_threshold": max(pre_error_window or [0]) < COLOR_THRESHOLD_PX
        and max(pre_success_window or [0]) < COLOR_THRESHOLD_PX,
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise EncodeError(
            "frame visibility checks failed: "
            + "; ".join(failed)
            + f" (error_onset={error_onset_ms}, error_last={error_last_ms}, "
            f"success_onset={success_onset_ms})"
        )

    return {
        "method": (
            "OpenCV scan of decoded final frames inside the card region; vermilion pixels "
            "(R>120, R-G>55, R-B>65) mark the error panel and pine pixels "
            "(G>80, G-R>35, G-B>12) mark the success panel; a state is visible when at "
            f"least {COLOR_THRESHOLD_PX} pixels match for >= {SUSTAINED_FRAMES} consecutive frames."
        ),
        "card_roi": {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0},
        "threshold_px": COLOR_THRESHOLD_PX,
        "sustained_frames": SUSTAINED_FRAMES,
        "error": {
            "onset_ms": error_onset_ms,
            "last_visible_ms": error_last_ms,
            "onset_frame": err_start,
            "last_visible_frame": err_end,
            "peak_px": max(error_px),
            "lead_before_10000_ms": 10000 - error_onset_ms,
            "px_at_10000": px_at(error_px, 10000),
            "max_px_before_8600ms": max(pre_error_window or [0]),
        },
        "success": {
            "onset_ms": success_onset_ms,
            "last_visible_ms": success_last_ms,
            "onset_frame": suc_start,
            "last_visible_frame": suc_end,
            "peak_px": max(success_px),
            "lead_before_28000_ms": 28000 - success_onset_ms,
            "px_at_28000": px_at(success_px, 28000),
            "max_px_before_26800ms": max(pre_success_window or [0]),
        },
        "samples_at_ms": samples,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# Posters
# ---------------------------------------------------------------------------


def extract_posters(ffmpeg: str, ffprobe: str, mp4: Path, out_dir: Path) -> list[dict[str, Any]]:
    poster_dir = out_dir / "posters"
    poster_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for spec in POSTERS:
        target = out_dir / spec["file"]
        tmp = target.with_name(f".{target.stem}.tmp.jpg")
        if tmp.exists():
            tmp.unlink()
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            str(mp4),
            "-vf",
            f"select=eq(n\\,{spec['frame']})",
            "-frames:v",
            "1",
            "-fps_mode",
            "passthrough",
            "-map_metadata",
            "-1",
            "-q:v",
            "2",
            str(tmp),
        ]
        run(cmd, capture_stdout=False)
        if not tmp.exists() or tmp.stat().st_size < 10_000:
            raise EncodeError(f"poster extraction failed for {spec['file']}")
        os.replace(tmp, target)
        probe = ffprobe_json(ffprobe, target, ["-select_streams", "v:0", "-show_streams"])
        stream = probe["streams"][0]
        results.append(
            {
                "file": spec["file"],
                "label": spec["label"],
                "source_frame": spec["frame"],
                "pts_ms": spec["pts_ms"],
                "width": int(stream["width"]),
                "height": int(stream["height"]),
                "codec": stream.get("codec_name"),
                "size_bytes": target.stat().st_size,
                "sha256": sha256_file(target),
            }
        )
    return results


# ---------------------------------------------------------------------------
# capture.json
# ---------------------------------------------------------------------------


def build_event_summary(
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    clean = [
        {
            "name": event["name"],
            "timeline_ms": round1(float(event["timeline_ms"])),
            "detail": event.get("detail"),
        }
        for event in events
    ]

    def find(name: str, **detail_match: Any) -> float | None:
        for event in clean:
            if event["name"] != name:
                continue
            detail = event.get("detail") or {}
            if all(detail.get(k) == v for k, v in detail_match.items()):
                return event["timeline_ms"]
        return None

    a_join = find("join_clicked", attempt=1)
    b_join = find("join_clicked", attempt=2)
    error_shown = find("error_shown")
    reset_clicked = find("reset_clicked")
    success_shown = find("success_shown")
    timings: dict[str, Any] = {
        "stage_begin": find("stage_begin"),
        "a_email_focus": find("email_focus", attempt=1),
        "a_input_mouse_down": find("a_input_mouse_down"),
        "a_typing_start": find("a_typing_start"),
        "a_typing_end": find("a_typing_end"),
        "a_join_mouse_down": find("a_join_mouse_down"),
        "a_join_clicked": a_join,
        "a_progress_started": find("progress_started", attempt=1),
        "a_error_shown": error_shown,
        "a_error_fully_visible_estimate": round1(error_shown + VIEW_FADE_MS)
        if error_shown
        else None,
        "reset_mouse_down": find("reset_mouse_down"),
        "reset_clicked": reset_clicked,
        "reset_form_visible_estimate": round1(reset_clicked + VIEW_FADE_MS)
        if reset_clicked
        else None,
        "reset_notice_hidden": find("reset_notice_hidden"),
        "b_email_focus": find("email_focus", attempt=2),
        "b_input_mouse_down": find("b_input_mouse_down"),
        "b_typing_start": find("b_typing_start"),
        "b_typing_end": find("b_typing_end"),
        "b_join_mouse_down": find("b_join_mouse_down"),
        "b_join_clicked": b_join,
        "b_progress_started": find("progress_started", attempt=2),
        "b_success_shown": success_shown,
        "b_success_fully_visible_estimate": (
            round1(success_shown + VIEW_FADE_MS) if success_shown else None
        ),
        "recorded_until": find("timeline_end"),
    }
    return clean, timings


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--webm", type=Path, default=DEFAULT_CAPTURE_DIR / "raw.webm")
    parser.add_argument("--events", type=Path, default=DEFAULT_CAPTURE_DIR / "events.json")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--crf", type=int, default=TARGET["default_crf"])
    parser.add_argument("--skip-posters", action="store_true")
    args = parser.parse_args(argv)

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise EncodeError("ffmpeg and ffprobe must be on PATH")
    if not args.webm.is_file():
        raise EncodeError(f"raw capture not found: {args.webm} (run capture.cjs first)")
    if not args.events.is_file():
        raise EncodeError(f"event log not found: {args.events} (run capture.cjs first)")

    out_dir: Path = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    mp4 = out_dir / "recording.mp4"

    events_doc = json.loads(args.events.read_text(encoding="utf-8"))
    raw_probe = ffprobe_json(ffprobe, args.webm, ["-show_format", "-show_streams"])
    raw_video_stream = next(
        (s for s in raw_probe.get("streams", []) if s.get("codec_type") == "video"), {}
    )
    raw_format = raw_probe.get("format", {})

    luma = analyze_raw_luma(ffmpeg, args.webm)
    if luma["remaining_after_anchor_ms"] < TARGET["duration_ms"] + 50:
        raise EncodeError(
            f"raw capture has only {luma['remaining_after_anchor_ms']} ms after t0; "
            f"need at least {TARGET['duration_ms'] + 50} ms"
        )

    trim_start_s = luma["anchor_pts_ms"] / 1000.0
    encode_mp4(ffmpeg, args.webm, trim_start_s, mp4, args.crf)

    facts = probe_final(ffprobe, mp4)
    verify_final_facts(facts)
    source_sha = sha256_file(mp4)
    facts["sha256"] = source_sha

    boxes = events_doc.get("boxes", {})
    frame_checks = analyze_final_frames(mp4, boxes)

    posters: list[dict[str, Any]] = []
    if not args.skip_posters:
        posters = extract_posters(ffmpeg, ffprobe, mp4, out_dir)

    events_clean, timings = build_event_summary(events_doc.get("app_events", []))

    # Import versions without requiring the package install to be importable.
    try:
        import cv2  # type: ignore
        import numpy  # type: ignore

        cv2_version = cv2.__version__
        numpy_version = numpy.__version__
    except Exception:  # pragma: no cover
        cv2_version = None
        numpy_version = None

    tools = {
        "capture": events_doc.get("tools", {}),
        "ffmpeg": tool_version_line(ffmpeg, ["-version"], r"ffmpeg version (\S+)"),
        "ffprobe": tool_version_line(ffprobe, ["-version"], r"ffprobe version (\S+)"),
        "ffmpeg_encode": {
            "encoder": "libx264",
            "preset": "slow",
            "crf": args.crf,
            "profile": "high",
            "level": "4.0",
            "filter": f"fps={TARGET['fps']},format={TARGET['pix_fmt']}",
        },
        "python": platform.python_version(),
        "opencv": cv2_version,
        "numpy": numpy_version,
    }

    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    captured_at = events_doc.get("started_at")
    capture_date = (captured_at or generated_at)[:10]

    capture_payload: dict[str, Any] = {
        "schema_version": 1,
        "provenance": PROVENANCE,
        "source": "recording.mp4",
        "source_sha256": source_sha,
        "generated_at": generated_at,
        "captured_at": captured_at,
        "capture_date": capture_date,
        "probe": facts,
        "fixture": {
            "duration_ms": TARGET["duration_ms"],
            "width": TARGET["width"],
            "height": TARGET["height"],
            "fps": TARGET["fps"],
            "frame_count": TARGET["frame_count"],
            "video_codec": TARGET["video_codec"],
            "pix_fmt": TARGET["pix_fmt"],
            "audio_streams": TARGET["audio_streams"],
            "silent": True,
        },
        "trim_alignment": {
            "raw_video": "raw.webm (Playwright WebM capture; kept under tmp/, not redistributed or committed)",
            "raw_container": raw_format.get("format_name"),
            "raw_video_codec": raw_video_stream.get("codec_name"),
            "raw_width": raw_video_stream.get("width"),
            "raw_height": raw_video_stream.get("height"),
            "raw_fps": luma["raw_fps"],
            "raw_duration_ms": luma["raw_duration_ms_estimate"],
            "raw_frame_count": luma["raw_frame_count"],
            "method": (
                "Frame-content anchor: first raw frame whose center "
                f"{ANCHOR_ROI['w']}x{ANCHOR_ROI['h']} region at ({ANCHOR_ROI['x']},{ANCHOR_ROI['y']}) "
                f"has mean luma YAVG >= {ANCHOR_LIGHT_YAVG:g} after the dark standby slate "
                f"(all earlier frames YAVG <= {ANCHOR_DARK_YAVG:g}; all later frames >= "
                f"{ANCHOR_LIGHT_YAVG:g}). That frame is timeline t=0 (stage begin)."
            ),
            "crop_roi": ANCHOR_ROI,
            "anchor_frame_index": luma["anchor_frame_index"],
            "t0_raw_pts_ms": luma["anchor_pts_ms"],
            "pre_anchor_frames": luma["pre_anchor_frames"],
            "pre_anchor_yavg_max": luma["pre_anchor_yavg_max"],
            "post_anchor_yavg_min": luma["post_anchor_yavg_min"],
            "post_anchor_yavg_max": luma["post_anchor_yavg_max"],
            "anchor_neighbor_luma": luma["anchor_neighbor_luma"],
            "trim_start_ms_in_raw": luma["anchor_pts_ms"],
            "remaining_raw_ms_after_anchor": luma["remaining_after_anchor_ms"],
            "trimmed_duration_ms": TARGET["duration_ms"],
            "mapping_note": (
                "Final video 0 ms is raw frame "
                f"{luma['anchor_frame_index']} (pts {luma['anchor_pts_ms']} ms). Page timeline "
                "events below were measured with performance.now() from stage begin and map "
                "to final video time within one raw frame (40 ms at 25 fps) before 30 fps "
                "resampling; frame_checks measures the on-screen result directly in the final MP4."
            ),
        },
        "actual_event_timings_ms": timings,
        "events": events_clean,
        "frame_checks": frame_checks,
        "posters": posters,
        "timeline_design_ms": events_doc.get("timeline_ms"),
        "style_notes": {
            "view_fade_ms": VIEW_FADE_MS,
            "cursor": (
                "Page-rendered arrow overlay follows real CDP mouse events (mousemove/"
                "mousedown/mouseup) and adds a click ripple; headless browser video does not "
                "composite the OS pointer."
            ),
        },
        "capture_environment": {
            "capture_url": "http://127.0.0.1:<ephemeral>/index.html?capture=1 (script-served static files)",
            "viewport": events_doc.get("viewport"),
            "server_requests": events_doc.get("server_requests"),
            "external_requests": events_doc.get("external_requests", []),
            "page_errors": events_doc.get("page_errors", []),
            "console_errors": [
                e for e in events_doc.get("console_errors", []) if "favicon" not in e.lower()
            ],
            "reduced_motion": "no-preference",
            "network_used": False,
        },
        "tools": tools,
        "notes": [
            "Original staged footage recorded from examples/mock-waitlist in real Chrome via playwright-core.",
            "The waitlist is a fictional product (Marlow); demo@example.test is a placeholder address and no network request is made by the page.",
            "Hand-labeled fixture scores live in fixture_observations.json and are not model output.",
            "Raw WebM capture is intentionally kept out of the repository; re-run capture.cjs + encode_recording.py to reproduce.",
        ],
    }

    capture_path = out_dir / "capture.json"
    write_json_atomic(capture_path, capture_payload)

    summary = {
        "recording": str(mp4),
        "sha256": source_sha,
        "size_bytes": facts["size_bytes"],
        "duration_ms": facts["duration_ms"],
        "width": facts["width"],
        "height": facts["height"],
        "fps": facts["fps"],
        "frame_count": facts["frame_count"],
        "faststart": facts["faststart"],
        "trim_start_ms": luma["anchor_pts_ms"],
        "error": {
            "script_ms": timings.get("a_error_shown"),
            "video_onset_ms": frame_checks["error"]["onset_ms"],
            "video_last_visible_ms": frame_checks["error"]["last_visible_ms"],
            "px_at_10000": frame_checks["error"]["px_at_10000"],
        },
        "success": {
            "script_ms": timings.get("b_success_shown"),
            "video_onset_ms": frame_checks["success"]["onset_ms"],
            "video_last_visible_ms": frame_checks["success"]["last_visible_ms"],
            "px_at_28000": frame_checks["success"]["px_at_28000"],
        },
        "posters": [
            {"file": p["file"], "size_bytes": p["size_bytes"], "sha256": p["sha256"]}
            for p in posters
        ],
        "capture_json": str(capture_path),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except EncodeError as exc:
        print(f"encode failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
