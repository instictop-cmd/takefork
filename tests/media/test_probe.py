from __future__ import annotations

import hashlib
import shutil

import pytest

from takefork.media import media_details, probe_media
from takefork.media import tools as media_tools
from takefork.media.errors import (
    CorruptMediaError,
    DependencyError,
    InsufficientSpaceError,
    SourceNotFoundError,
    UnsupportedMediaError,
)
from takefork.media.probe import clear_probe_cache
from takefork.media.proxy import needs_review_proxy


def test_probe_mp4_metadata_and_hash(media_fixtures):
    path = media_fixtures.counter
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = probe_media(path)
    assert result.duration_ms == 4000
    assert (result.width, result.height) == (160, 90)
    assert result.fps == pytest.approx(10.0)
    assert result.rotation == 0
    assert result.video_codec == "h264"
    assert result.audio_present is False
    assert result.audio_codec is None
    assert result.container == "mp4"
    assert result.size_bytes == path.stat().st_size
    assert result.sha256 == before
    assert result.has_video is True
    assert result.playback_direct is True
    assert result.warnings == []
    assert needs_review_proxy(result) is False
    # Original file must remain byte-identical.
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_probe_validates_by_decoding_not_extension(media_fixtures):
    renamed = media_fixtures.text_named_video
    assert renamed.suffix == ".txt"
    result = probe_media(renamed)
    assert result.container == "mp4"
    assert result.video_codec == "h264"
    assert result.duration_ms == 4000


def test_probe_rejects_corrupt_empty_and_missing(media_fixtures, tmp_path):
    with pytest.raises(CorruptMediaError) as corrupt_exc:
        probe_media(media_fixtures.corrupt)
    assert corrupt_exc.value.code == "corrupt_media"
    # Error messages are sanitized: no absolute directory path leaks.
    assert str(tmp_path) not in str(corrupt_exc.value)
    assert str(media_fixtures.root) not in str(corrupt_exc.value)
    with pytest.raises(CorruptMediaError):
        probe_media(media_fixtures.empty)
    with pytest.raises(SourceNotFoundError):
        probe_media(tmp_path / "missing.mp4")
    directory = tmp_path / "a-directory"
    directory.mkdir()
    with pytest.raises(SourceNotFoundError):
        probe_media(directory)


def test_probe_rejects_audio_only(media_fixtures):
    with pytest.raises(UnsupportedMediaError) as exc:
        probe_media(media_fixtures.audio_only)
    assert exc.value.code == "unsupported_media"
    assert "video" in str(exc.value).lower()


def test_probe_webm_vp9(media_fixtures):
    result = probe_media(media_fixtures.webm)
    assert result.container == "webm"
    assert result.video_codec == "vp9"
    assert (result.width, result.height) == (160, 90)
    assert result.duration_ms == 3000
    assert result.audio_present is False
    assert result.playback_direct is True
    assert needs_review_proxy(result) is False


def test_probe_audio_source_is_flagged_and_needs_silent_proxy(media_fixtures):
    result = probe_media(media_fixtures.audio)
    assert result.audio_present is True
    assert result.audio_codec == "aac"
    assert result.video_codec == "h264"
    assert result.playback_direct is True
    assert any("Audio is omitted" in warning for warning in result.warnings)
    # Previews are silent in v0.1, so audio-present sources still get a proxy.
    assert needs_review_proxy(result) is True


def test_probe_odd_dimensions_warn(media_fixtures):
    result = probe_media(media_fixtures.odd)
    assert (result.width, result.height) == (121, 91)
    assert result.video_codec == "mpeg4"
    assert any("Odd frame dimensions" in warning for warning in result.warnings)
    assert result.playback_direct is False
    assert any("review proxy" in warning for warning in result.warnings)
    assert needs_review_proxy(result) is True


def test_probe_rotation_normalizes_to_display_dimensions(media_fixtures):
    result = probe_media(media_fixtures.rotated)
    # Raw stream is 160x90 with a display matrix; displayed dimensions are portrait.
    assert (result.width, result.height) == (90, 160)
    assert result.rotation in (90, 270)
    assert result.rotation == 270
    assert any("Rotation metadata" in warning for warning in result.warnings)
    # Playback proxy helper still treats directly playable H.264 as direct.
    assert result.playback_direct is True


def test_probe_vfr_and_unicode_paths(media_fixtures):
    vfr = probe_media(media_fixtures.vfr)
    assert vfr.duration_ms == 3300
    assert vfr.fps is not None and vfr.fps > 0
    unicode_result = probe_media(media_fixtures.unicode)
    assert unicode_result.duration_ms == 4000
    assert unicode_result.sha256 == probe_media(media_fixtures.counter).sha256
    details = media_details(media_fixtures.counter)
    assert details.probe_result().sha256 == details.sha256


def test_probe_dependency_error_is_clear(monkeypatch, media_fixtures, tmp_path):
    copy = tmp_path / "copy.mp4"
    shutil.copyfile(media_fixtures.counter, copy)
    clear_probe_cache()

    def boom():
        raise DependencyError()

    monkeypatch.setattr("takefork.media.probe.require_ffprobe", boom)
    with pytest.raises(DependencyError) as exc:
        probe_media(copy)
    assert exc.value.code == "missing_dependency"
    clear_probe_cache()


def test_tool_discovery_and_free_space(monkeypatch, tmp_path):
    assert media_tools.find_ffmpeg()
    assert media_tools.find_ffprobe()
    assert media_tools.require_ffmpeg() == media_tools.find_ffmpeg()
    versions = media_tools.tool_versions()
    assert versions["ffmpeg"] and versions["ffprobe"]

    monkeypatch.setattr(media_tools.shutil, "which", lambda _name: None)
    monkeypatch.delenv(media_tools.FFMPEG_ENV, raising=False)
    monkeypatch.delenv(media_tools.FFPROBE_ENV, raising=False)
    assert media_tools.find_ffmpeg() is None
    with pytest.raises(DependencyError):
        media_tools.require_ffmpeg()
    missing_versions = media_tools.tool_versions()
    assert missing_versions == {"ffmpeg": None, "ffprobe": None}

    usage = media_tools.shutil.disk_usage

    class FakeUsage:
        def __init__(self, free: int):
            self.total = free * 2
            self.used = free
            self.free = free

    monkeypatch.setattr(media_tools.shutil, "disk_usage", lambda _p: FakeUsage(1000))
    target = tmp_path / "does" / "not" / "exist" / "out.mp4"
    assert media_tools.ensure_free_space(target, 1000) == 1000
    with pytest.raises(InsufficientSpaceError) as exc:
        media_tools.ensure_free_space(target, 5000)
    assert exc.value.code == "insufficient_space"
    assert str(tmp_path) not in str(exc.value)
    assert usage is not None

    def broken_usage(_p):
        raise OSError("nope")

    monkeypatch.setattr(media_tools.shutil, "disk_usage", broken_usage)
    with pytest.raises(media_tools.MediaError):
        media_tools.ensure_free_space(target, 1)
    with pytest.raises(ValueError):
        media_tools.ensure_free_space(target, -1)


def test_sha256_file_is_streaming(tmp_path):
    path = tmp_path / "blob.bin"
    data = b"abc" * 100_000
    path.write_bytes(data)
    assert media_tools.sha256_file(path, chunk_size=1024) == hashlib.sha256(data).hexdigest()
