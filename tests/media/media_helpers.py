"""Synthetic video helpers for the media test suite (FFmpeg + OpenCV only)."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path

import cv2
import numpy as np

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"


def run_cmd(
    args: Sequence[str], *, input_bytes: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(
        list(args),
        input=input_bytes,
        stdin=subprocess.DEVNULL if input_bytes is None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {args[:4]}... {proc.stderr.decode('utf-8', 'replace')[-400:]}"
        )
    return proc


def counter_frames(count: int, width: int = 160, height: int = 90) -> list[np.ndarray]:
    """Solid frames encoding their frame index in six high-contrast top-left bits."""
    frames: list[np.ndarray] = []
    for index in range(count):
        frame = np.full((height, width), 30, dtype=np.uint8)
        for bit in range(6):
            if (index >> bit) & 1:
                x0 = 6 + bit * 14
                frame[6:20, x0 : x0 + 10] = 230
        frames.append(frame)
    return frames


def read_frame_index(frame: np.ndarray) -> int:
    value = 0
    for bit in range(6):
        x0 = 6 + bit * 14
        if float(frame[8:18, x0 + 1 : x0 + 9].mean()) > 128:
            value |= 1 << bit
    return value


def encode_frames(
    path: Path | str,
    frames: Iterable[np.ndarray],
    *,
    fps: float = 10,
    codec: str = "libx264",
    extra_args: Sequence[str] = (),
    pix_fmt: str = "yuv420p",
    extra_vf: str | None = None,
) -> Path:
    frames = list(frames)
    height, width = frames[0].shape[:2]
    is_color = frames[0].ndim == 3
    input_pix = "bgr24" if is_color else "gray"
    raw = b"".join(np.ascontiguousarray(frame).tobytes() for frame in frames)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    args = [
        FFMPEG,
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        input_pix,
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
    ]
    if extra_vf:
        args += ["-vf", extra_vf, "-fps_mode", "passthrough"]
    args += ["-c:v", codec]
    if codec == "libx264":
        args += ["-preset", "ultrafast", "-crf", "16"]
    elif codec == "libvpx-vp9":
        args += ["-deadline", "realtime", "-cpu-used", "8", "-b:v", "250k"]
    elif codec == "libvpx":
        args += ["-b:v", "300k"]
    args += ["-pix_fmt", pix_fmt, *extra_args, str(out)]
    run_cmd(args, input_bytes=raw)
    return out


def counter_video(
    path: Path | str,
    *,
    count: int = 40,
    width: int = 160,
    height: int = 90,
    fps: float = 10,
    gop: int | None = None,
    codec: str = "libx264",
) -> Path:
    extra: list[str] = []
    if gop is not None:
        extra += ["-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0"]
    if codec == "libvpx-vp9":
        extra += ["-g", str(gop or 30)]
    return encode_frames(
        path,
        counter_frames(count, width, height),
        fps=fps,
        codec=codec,
        extra_args=extra,
    )


def vfr_video(path: Path | str, *, count: int = 20) -> Path:
    """Frames 0..9 every 100 ms, then 250 ms apart (quickly varying PTS)."""
    frames = counter_frames(count, 160, 90)
    return encode_frames(
        path,
        frames,
        fps=10,
        extra_vf="setpts='(if(lt(N,10),N*0.1,1.0+(N-10)*0.25))/TB'",
    )


def probe_dims(path: Path | str) -> tuple[int, int]:
    raw = run_cmd(
        [
            FFPROBE,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ]
    ).stdout
    data = json.loads(raw)
    stream = data["streams"][0]
    return int(stream["width"]), int(stream["height"])


def decode_raw_gray(path: Path | str) -> np.ndarray:
    """Decode all display-oriented frames as grayscale (autorotate default)."""
    width, height = probe_dims(path)
    raw = run_cmd(
        [
            FFMPEG,
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-fps_mode",
            "passthrough",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ]
    ).stdout
    count = len(raw) // (width * height)
    if count == 0:
        return np.zeros((0, height, width), dtype=np.uint8)
    return np.frombuffer(raw[: count * width * height], dtype=np.uint8).reshape(
        count, height, width
    )


def decode_frame_indices(path: Path | str) -> list[int]:
    frames = decode_raw_gray(path)
    return [read_frame_index(frame) for frame in frames]


def decode_jpeg_gray(data: bytes) -> np.ndarray:
    arr = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    assert image is not None, "JPEG did not decode"
    return image


def make_static_scene(width: int = 320, height: int = 180, value: int = 40) -> np.ndarray:
    frame = np.full((height, width), value, dtype=np.uint8)
    for y in range(20, 50, 12):
        frame[y : y + 6, 20:180] = 200
    frame[100:120, 120:260] = 60
    return frame


def make_cursor_video(path: Path | str, *, seconds: int = 8, fps: int = 12) -> Path:
    width, height = 320, 180
    frames: list[np.ndarray] = []
    for index in range(seconds * fps):
        frame = make_static_scene(width, height)
        x = 40 + (index * 2) % 180
        y = 70 + (index % 20)
        frame[y : y + 16, x : x + 20] = 250
        frames.append(frame)
    return encode_frames(path, frames, fps=fps, extra_args=["-g", "120"])


def make_retry_video(path: Path | str, *, fps: int = 10) -> Path:
    """Screen A 0-4 s, distinct screen B 4-7 s, screen A again 7-12 s."""
    width, height = 320, 180
    screen_a = make_static_scene(width, height, value=40)
    screen_b = make_static_scene(width, height, value=90)
    screen_b[60:120, 80:240] = 240
    frames: list[np.ndarray] = []
    for index in range(12 * fps):
        t = index / fps
        frames.append(screen_a if (t < 4.0 or t >= 7.0) else screen_b)
    return encode_frames(path, frames, fps=fps, extra_args=["-g", "120"])


def make_rotated_video(base_path: Path | str, rotated_path: Path | str, *, count: int = 10) -> Path:
    """Landscape frame with a white top-left marker plus rotation metadata."""
    frames: list[np.ndarray] = []
    for _ in range(count):
        frame = np.full((90, 160), 20, dtype=np.uint8)
        frame[0:30, 0:40] = 240  # top-left marker
        frame[60:90, 120:160] = 100
        frames.append(frame)
    encode_frames(base_path, frames, fps=10)
    run_cmd(
        [
            FFMPEG,
            "-y",
            "-v",
            "error",
            "-display_rotation",
            "90",
            "-i",
            str(base_path),
            "-c",
            "copy",
            str(rotated_path),
        ]
    )
    return Path(rotated_path)


def make_audio_video(path: Path | str) -> Path:
    run_cmd(
        [
            FFMPEG,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x90:rate=10:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ]
    )
    return Path(path)


def make_audio_only(path: Path | str) -> Path:
    run_cmd(
        [
            FFMPEG,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:a",
            "aac",
            str(path),
        ]
    )
    return Path(path)


def make_odd_video(path: Path | str) -> Path:
    run_cmd(
        [
            FFMPEG,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=121x91:rate=10:duration=1",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ]
    )
    return Path(path)


def pad_metadata_clean(frames: Iterable[np.ndarray]) -> list[np.ndarray]:
    return list(frames)
