from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from media_helpers import (  # noqa: E402
    FFMPEG,
    FFPROBE,
    counter_video,
    make_audio_only,
    make_audio_video,
    make_cursor_video,
    make_odd_video,
    make_retry_video,
    make_rotated_video,
    vfr_video,
)


def _require_tools() -> None:
    if shutil.which(FFMPEG) is None or shutil.which(FFPROBE) is None:
        pytest.skip("FFmpeg and ffprobe are required for media tests")


@pytest.fixture(scope="session", autouse=True)
def _check_media_dependencies() -> None:
    _require_tools()


@pytest.fixture(scope="session")
def media_fixtures(tmp_path_factory) -> SimpleNamespace:
    root = tmp_path_factory.mktemp("media-fixtures")
    counter = counter_video(root / "counter.mp4", count=40, fps=10, gop=12)
    long_gop = counter_video(root / "long_gop.mp4", count=60, fps=10, gop=600)
    webm = counter_video(
        root / "counter.webm",
        count=30,
        fps=10,
        codec="libvpx-vp9",
        gop=12,
    )
    vfr = vfr_video(root / "vfr.mp4", count=20)
    rotated = make_rotated_video(root / "rot_base.mp4", root / "rotated.mp4")
    static = root / "static.mp4"
    from media_helpers import encode_frames, make_static_scene

    encode_frames(
        static,
        [make_static_scene() for _ in range(12 * 8)],
        fps=12,
        extra_args=["-g", "120"],
    )
    cursor = make_cursor_video(root / "cursor.mp4", seconds=8, fps=12)
    retry = make_retry_video(root / "retry.mp4", fps=10)
    odd = make_odd_video(root / "odd.mp4")
    audio = make_audio_video(root / "audio.mp4")
    audio_only = make_audio_only(root / "audio.m4a")
    unicode_path = root / "recording ü space [clip].mp4"
    shutil.copyfile(counter, unicode_path)
    corrupt = root / "corrupt.mp4"
    corrupt.write_bytes(b"this is not a video file, just plain bytes\n" * 4)
    empty = root / "empty.mp4"
    empty.write_bytes(b"")
    text_named_video = root / "actually_video.txt"
    shutil.copyfile(counter, text_named_video)
    return SimpleNamespace(
        root=root,
        counter=counter,
        long_gop=long_gop,
        webm=webm,
        vfr=vfr,
        rotated=rotated,
        rotated_base=root / "rot_base.mp4",
        static=static,
        cursor=cursor,
        retry=retry,
        odd=odd,
        audio=audio,
        audio_only=audio_only,
        unicode=unicode_path,
        corrupt=corrupt,
        empty=empty,
        text_named_video=text_named_video,
    )
