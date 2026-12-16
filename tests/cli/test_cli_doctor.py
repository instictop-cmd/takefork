from __future__ import annotations

import subprocess

from takefork.cli import _doctor
from takefork.cli._doctor import CheckResult
from takefork.cli._errors import EXIT_OK, EXIT_UNAVAILABLE


def _passed_checks():
    return [
        CheckResult("Python", "PASS", "Python 3.12.0 (requires 3.11+)"),
        CheckResult("FFmpeg", "PASS", "ffmpeg 7.0 runnable; decode test passed"),
        CheckResult("ffprobe", "PASS", "ffprobe 7.0 runnable"),
        CheckResult("OpenCV", "PASS", "cv2 4.10 importable"),
        CheckResult("Bundled sample", "PASS", "manifest.json + recording.mp4"),
        CheckResult("Review UI", "PASS", "index.html found"),
        CheckResult("Data directory", "PASS", "writable: /tmp/takefork"),
        CheckResult(
            "Gemini API key",
            "INFO",
            "GEMINI_API_KEY is not set (optional; sample replay needs no key)",
            required=False,
        ),
    ]


def test_doctor_exit_zero_when_required_pass(cli, monkeypatch):
    monkeypatch.setattr(_doctor, "collect_checks", _passed_checks)
    result = cli(["doctor"])
    assert result.exit_code == EXIT_OK
    out = result.stdout
    for word in (
        "PASS",
        "INFO",
        "Python",
        "FFmpeg",
        "OpenCV",
        "Review UI",
        "All required checks passed",
    ):
        assert word in out
    assert result.stderr == ""


def test_doctor_exit_three_when_required_fails(cli, monkeypatch):
    checks = _passed_checks()
    checks[4] = CheckResult(
        "Bundled sample", "FAIL", "manifest.json missing", fix="Restore examples/sample."
    )
    monkeypatch.setattr(_doctor, "collect_checks", lambda: checks)
    result = cli(["doctor"])
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "FAIL" in result.stdout
    assert "Bundled sample" in result.stdout
    assert "Restore examples/sample." in result.stdout


def test_doctor_never_prints_api_key_value(cli, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "planted-secret-key-123456")
    monkeypatch.setattr(
        _doctor,
        "collect_checks",
        lambda: [_doctor.check_python(), _doctor.check_api_key()],
    )
    result = cli(["doctor"])
    assert result.exit_code == EXIT_OK
    combined = result.stdout + result.stderr
    assert "planted-secret-key-123456" not in combined
    assert "INFO" in result.stdout
    assert "hidden" in result.stdout


def test_check_python_passes_on_supported_runtime():
    result = _doctor.check_python()
    assert result.status == "PASS"
    assert result.required is True


def test_check_data_dir_creates_and_removes_probe(tmp_path):
    data_dir = tmp_path / "nested" / "data"
    result = _doctor.check_data_dir(data_dir)
    assert result.status == "PASS"
    assert data_dir.is_dir()
    assert list(data_dir.iterdir()) == []


def test_check_data_dir_failure(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    result = _doctor.check_data_dir(blocked)
    assert result.status == "FAIL"
    assert result.required
    assert "TAKEFORK_DATA_DIR" in (result.fix or "")


def test_check_review_ui(tmp_path):
    web = tmp_path / "dist"
    web.mkdir()
    missing = _doctor.check_review_ui(web)
    assert missing.status == "FAIL"
    assert "npm" in (missing.fix or "")
    (web / "index.html").write_text("<!doctype html>", encoding="utf-8")
    present = _doctor.check_review_ui(web)
    assert present.status == "PASS"


def test_check_sample_requires_manifest_and_recording(tmp_path):
    sample = tmp_path / "sample"
    sample.mkdir()
    assert _doctor.check_sample(sample).status == "FAIL"

    (sample / "manifest.json").write_text("{}", encoding="utf-8")
    assert _doctor.check_sample(sample).status == "FAIL"

    (sample / "recording.mp4").write_bytes(b"fake")
    result = _doctor.check_sample(sample)
    assert result.status == "PASS"
    assert "record" in result.detail


def test_check_sample_honours_manifest_reference_and_rejects_invalid(tmp_path):
    sample = tmp_path / "sample"
    sample.mkdir()
    (sample / "manifest.json").write_text('{"source_file": "clip.webm"}', encoding="utf-8")
    (sample / "clip.webm").write_bytes(b"fake")
    assert _doctor.check_sample(sample).status == "PASS"

    (sample / "manifest.json").write_text("not json", encoding="utf-8")
    result = _doctor.check_sample(sample)
    assert result.status == "FAIL"
    assert "JSON" in result.detail


def test_check_sample_does_not_mistake_demo_clip_for_recording(tmp_path):
    sample = tmp_path / "sample"
    sample.mkdir()
    (sample / "manifest.json").write_text("{}", encoding="utf-8")
    (sample / "demo.mp4").write_bytes(b"clip")
    assert _doctor.check_sample(sample).status == "FAIL"


def test_check_api_key_info_without_value(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    result = _doctor.check_api_key()
    assert result.status == "INFO"
    assert result.required is False
    assert "not set" in result.detail

    monkeypatch.setenv("GEMINI_API_KEY", "secret-key-value")
    result = _doctor.check_api_key()
    assert result.status == "INFO"
    assert "secret-key-value" not in result.detail
    assert "hidden" in result.detail


def test_check_ffmpeg_failure_paths(monkeypatch):
    monkeypatch.setattr(
        _doctor, "_run", lambda cmd, timeout=20.0: (False, "ffmpeg was not found on PATH")
    )
    result = _doctor.check_ffmpeg()
    assert result.status == "FAIL"
    assert "ffmpeg" in result.detail.lower()
    assert "FFmpeg" in (result.fix or "")


def test_check_ffmpeg_success_and_decode_failure(monkeypatch):
    monkeypatch.setattr(
        _doctor,
        "_run",
        lambda cmd, timeout=20.0: (True, "ffmpeg version 7.1 Copyright (c) 2000-2024"),
    )
    monkeypatch.setattr(
        _doctor.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, "", ""),
    )
    result = _doctor.check_ffmpeg()
    assert result.status == "PASS"
    assert "decode test passed" in result.detail

    monkeypatch.setattr(
        _doctor.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, "", "decode error"),
    )
    result = _doctor.check_ffmpeg()
    assert result.status == "FAIL"
    assert "decode" in result.detail.lower()


def test_check_ffprobe_success_and_failure(monkeypatch):
    monkeypatch.setattr(
        _doctor,
        "_run",
        lambda cmd, timeout=20.0: (True, "ffprobe version 7.1 Copyright (c) 2000-2024"),
    )
    result = _doctor.check_ffprobe()
    assert result.status == "PASS"
    assert "7.1" in result.detail

    monkeypatch.setattr(
        _doctor, "_run", lambda cmd, timeout=20.0: (False, "ffprobe was not found on PATH")
    )
    result = _doctor.check_ffprobe()
    assert result.status == "FAIL"


def test_check_opencv_import_failure(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "cv2":
            raise ImportError("no cv2")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    result = _doctor.check_opencv()
    assert result.status == "FAIL"
    assert "uv sync" in (result.fix or "")
