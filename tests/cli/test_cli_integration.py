"""Integration tests for the CLI against the real service, sample and media stack.

No live provider calls are made. Provider network is explicitly blocked in
offline tests.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from takefork import paths

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


def _media_export_ready() -> bool:
    try:
        importlib.import_module("takefork.media.export")
        return True
    except ImportError:
        pass
    try:
        media = importlib.import_module("takefork.media")
        for name in ("render_clip", "render_export_clip", "render_output"):
            if callable(getattr(media, name, None)):
                return True
    except ImportError:
        return False
    return False


def _media_report_ready() -> bool:
    for mod_name in ("takefork.media.report", "takefork.media"):
        try:
            module = importlib.import_module(mod_name)
        except ImportError:
            continue
        for name in (
            "build_report",
            "build_report_markdown",
            "render_report",
            "render_report_markdown",
            "report_markdown",
        ):
            if callable(getattr(module, name, None)):
                return True
    return False


def _ui_ready() -> bool:
    return (paths.review_web_dir() / "index.html").is_file()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("TAKEFORK_DATA_DIR", str(data_dir))
    monkeypatch.delenv("TAKEFORK_SAMPLE_DIR", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    return data_dir


@pytest.fixture
def no_network(monkeypatch):
    real_connect = socket.socket.connect

    def guard_connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            raise AssertionError(f"unexpected network connect to {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guard_connect)
    try:
        import httpx

        def blocked_send(self, request, *args, **kwargs):
            raise AssertionError(f"unexpected HTTP request to {request.url}")

        monkeypatch.setattr(httpx.Client, "send", blocked_send)
    except ImportError:  # pragma: no cover
        pass


@pytest.fixture
def sample_ready(cli, isolated_env, no_network):
    result = cli(["sample", "--project", "sample"])
    assert result.exit_code == 0, result.stderr
    return isolated_env


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def test_doctor_real_environment(cli, isolated_env, no_network, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "doctor-planted-secret-value")
    result = cli(["doctor"])
    combined = result.stdout + result.stderr
    assert "doctor-planted-secret-value" not in combined
    for label in (
        "Python",
        "FFmpeg",
        "ffprobe",
        "OpenCV",
        "Bundled sample",
        "Review UI",
        "Data directory",
        "Gemini API key",
    ):
        assert label in result.stdout, f"doctor output missing {label}"
    assert "PASS" in result.stdout
    assert "INFO" in result.stdout
    probe_files = [p.name for p in isolated_env.iterdir() if p.name.startswith(".takefork-doctor-")]
    assert probe_files == []
    if _ui_ready():
        assert result.exit_code == 0, result.stdout
        assert "All required checks passed." in result.stdout
    else:
        assert result.exit_code == 3
        assert "Review UI" in result.stdout
        assert "FAIL" in result.stdout


# ---------------------------------------------------------------------------
# sample
# ---------------------------------------------------------------------------


def test_sample_real_offline_loads_canonical_project(cli, isolated_env, no_network):
    result = cli(["sample", "--project", "sample"])
    assert result.exit_code == 0, result.stderr
    assert result.stderr == ""
    assert "Sample project 'sample' is ready" in result.stdout
    assert "2 attempt(s)" in result.stdout
    assert "1 pair(s)" in result.stdout
    assert "takefork review sample" in result.stdout
    assert "takefork export sample" in result.stdout
    assert (isolated_env / "takefork.sqlite3").is_file()

    # Re-running is idempotent and offline.
    again = cli(["sample", "--project", "sample"])
    assert again.exit_code == 0
    assert "Sample project 'sample' is ready" in again.stdout


def test_sample_real_custom_project_id_and_missing_sample_assets(
    cli, isolated_env, no_network, tmp_path, monkeypatch
):
    result = cli(["sample", "--project", "trial-sample"])
    assert result.exit_code == 0, result.stderr
    assert "takefork review trial-sample" in result.stdout

    empty = tmp_path / "empty-sample"
    empty.mkdir()
    monkeypatch.setenv("TAKEFORK_SAMPLE_DIR", str(empty))
    missing = cli(["sample", "--project", "other"])
    assert missing.exit_code == 3
    assert missing.stdout == ""
    assert "sample" in missing.stderr.lower()
    assert "Traceback" not in missing.stderr


# ---------------------------------------------------------------------------
# query against real stored observations
# ---------------------------------------------------------------------------


def test_query_real_sample_defaults_zero_padding_json(cli, sample_ready, no_network):
    result = cli(["query", "sample", "--where", "error >= 0.85", "--format", "json"])
    assert result.exit_code == 0, result.stderr
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["project_id"] == "sample"
    assert data["run_id"] == "sample-fixture"
    assert data["query"] == "error >= 0.85"
    assert data["before_ms"] == 0
    assert data["after_ms"] == 0
    assert data["intervals"] == []
    pts = [match["pts_ms"] for match in data["matches"]]
    assert pts == sorted(pts)
    assert 10000 in pts
    for match in data["matches"]:
        assert match["scores"]["error"] >= 0.85
        assert match["run_id"] == "sample-fixture"


def test_query_real_and_expression_with_padding(cli, sample_ready, no_network):
    result = cli(
        [
            "query",
            "sample",
            "--where",
            "error >= 0.85 AND waiting < 0.30",
            "--before",
            "5s",
            "--after",
            "3s",
            "--format",
            "json",
        ]
    )
    assert result.exit_code == 0, result.stderr
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["before_ms"] == 5000
    assert data["after_ms"] == 3000
    assert data["intervals"], "expected expanded intervals"
    pts = [match["pts_ms"] for match in data["matches"]]
    assert 10000 in pts
    for match in data["matches"]:
        assert set(match["scores"]) >= {"error", "waiting"}
        assert match["scores"]["error"] >= 0.85
        assert match["scores"]["waiting"] < 0.30
    assert data["intervals"][0]["start_ms"] == 5000
    assert data["intervals"][-1]["end_ms"] <= 36000
    for interval in data["intervals"]:
        assert interval["end_ms"] > interval["start_ms"]


def test_query_real_table_and_zero_hits(cli, sample_ready, no_network):
    table = cli(["query", "sample", "--where", "error >= 0.85", "--format", "table"])
    assert table.exit_code == 0, table.stderr
    assert table.stderr == ""
    assert "Project: sample" in table.stdout
    assert "Matches: " in table.stdout
    assert "00:10.000" in table.stdout
    assert "error=" in table.stdout

    zero = cli(["query", "sample", "--where", "waiting >= 0.99", "--format", "json"])
    assert zero.exit_code == 0, zero.stderr
    assert zero.stderr == ""
    data = json.loads(zero.stdout)
    assert data["matches"] == []
    assert data["intervals"] == []

    zero_table = cli(["query", "sample", "--where", "waiting >= 0.99"])
    assert zero_table.exit_code == 0
    assert "Matches: 0" in zero_table.stdout


def test_query_real_errors_are_clean_exit_two(cli, sample_ready, no_network):
    cases = [
        ["query", "sample", "--where", "nope >= 0.5", "--format", "json"],
        ["query", "sample", "--where", "error >= >= 0.5", "--format", "json"],
        ["query", "sample", "--where", "confirmation_visible >= 0.85"],
        ["query", "sample", "--where", "error >= 0.85", "--run-id", "missing-run"],
        ["query", "missing-project", "--where", "error >= 0.85"],
        ["query", "sample", "--where", "error >= 0.85", "--before", "nope"],
    ]
    for args in cases:
        result = cli(args)
        assert result.exit_code == 2, (args, result.exit_code, result.stderr)
        assert result.stdout == "", args
        assert result.stderr.strip(), args
        assert "Traceback" not in result.stderr, args


# ---------------------------------------------------------------------------
# analyse / verify-live without a key never send or touch the network
# ---------------------------------------------------------------------------


def test_analyse_real_no_key_exits_three_and_creates_nothing(cli, isolated_env, no_network):
    recording = paths.sample_data_dir() / "recording.mp4"
    result = cli(
        [
            "analyse",
            str(recording),
            "--project",
            "trial",
            "--task",
            "Join the waitlist",
            "--success",
            "A confirmation says I joined",
            "--allow-send",
            "--max-requests",
            "5",
            "--json",
        ]
    )
    assert result.exit_code == 3
    assert result.stdout == ""
    assert "GEMINI_API_KEY" in result.stderr
    assert "No frames were sent" in result.stderr
    assert "Traceback" not in result.stderr

    from takefork.service import TakeForkService

    service = TakeForkService(data_dir=isolated_env)
    assert service.list_projects().projects == []


def test_analyse_real_consent_refusals_before_service(cli, isolated_env, no_network):
    recording = paths.sample_data_dir() / "recording.mp4"
    base = [
        "analyse",
        str(recording),
        "--project",
        "trial",
        "--task",
        "Join the waitlist",
        "--success",
        "A confirmation says I joined",
    ]
    result = cli(base + ["--allow-send"])
    assert result.exit_code == 2
    assert "--max-requests" in result.stderr
    assert result.stdout == ""

    result = cli(base, input="send\n")  # non-TTY
    assert result.exit_code == 2
    assert "interactive" in result.stderr.lower()
    assert result.stdout == ""

    result = cli(base + ["--include", "10s-5s", "--allow-send", "--max-requests", "5"])
    assert result.exit_code == 2

    empty = isolated_env / "empty-sample"
    empty.mkdir(parents=True, exist_ok=True)
    (empty / "manifest.json").write_text("{}", encoding="utf-8")
    detectors = isolated_env / "bad-detectors.yaml"
    detectors.write_text("version: 1\ndetectors:\n  error:\n    question: q\n", encoding="utf-8")
    result = cli(
        base
        + [
            "--allow-send",
            "--max-requests",
            "5",
            "--detectors",
            str(detectors),
        ]
    )
    assert result.exit_code == 2
    assert "detector" in result.stderr.lower()

    from takefork.service import TakeForkService

    service = TakeForkService(data_dir=isolated_env)
    assert service.list_projects().projects == []


def test_verify_live_real_no_key_and_refusals(cli, isolated_env, no_network):
    recording = paths.sample_data_dir() / "recording.mp4"
    flags = ["--allow-send", "--max-requests", "5"]

    refused = cli(["verify-live", str(recording)])
    assert refused.exit_code == 2
    assert refused.stdout == ""

    no_key = cli(["verify-live", str(recording), *flags, "--json"])
    assert no_key.exit_code == 3
    assert no_key.stdout == ""
    assert "GEMINI_API_KEY" in no_key.stderr
    assert "Traceback" not in no_key.stderr

    from takefork.service import TakeForkService

    service = TakeForkService(data_dir=isolated_env)
    assert service.list_projects().projects == []


# ---------------------------------------------------------------------------
# review server lifecycle (real loopback runner)
# ---------------------------------------------------------------------------


def _read_line_with_timeout(stream, timeout: float = 20.0) -> str:
    q: queue.Queue[str] = queue.Queue()

    def reader():
        try:
            q.put(stream.readline())
        except Exception as exc:  # pragma: no cover - defensive
            q.put(f"__ERROR__{exc}")

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        return q.get(timeout=timeout)
    except queue.Empty:
        return ""


@pytest.mark.skipif(not _ui_ready(), reason="review UI build (apps/review/dist) not present yet")
def test_review_real_server_serves_project_and_shuts_down(cli, isolated_env):
    seed = cli(["sample", "--project", "sample"])
    assert seed.exit_code == 0, seed.stderr

    env = dict(os.environ)
    env["TAKEFORK_DATA_DIR"] = str(isolated_env)
    env.pop("TAKEFORK_SAMPLE_DIR", None)
    env.pop("GEMINI_API_KEY", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "takefork", "review", "sample", "--no-open"],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        url = _read_line_with_timeout(proc.stdout, timeout=25).strip()
        assert url.startswith("http://127.0.0.1:"), (
            url,
            proc.stderr.read() if proc.poll() is not None else "",
        )
        assert url.endswith("/p/sample")
        assert "?" not in url and "#" not in url and "token" not in url.lower()
        base = url[: -len("/p/sample")]

        with urllib.request.urlopen(f"{base}/v1/health", timeout=10) as response:
            assert response.status == 200
            assert json.loads(response.read().decode())["status"] == "ok"

        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(url, timeout=10) as response:
            assert response.status == 200
            html = response.read().decode("utf-8")
            assert "TakeFork" in html
            assert "takefork-token" in html
        with opener.open(f"{base}/v1/projects", timeout=10) as response:
            assert response.status == 200
            data = json.loads(response.read().decode())
            assert any(project["id"] == "sample" for project in data["projects"])
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                stdout, stderr = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, stderr = proc.communicate()
                pytest.fail("review server did not exit after SIGINT")
        else:
            stdout, stderr = proc.communicate(timeout=5)
    assert proc.returncode == 0, stderr
    assert "127.0.0.1" in stderr
    assert "?" not in stdout and "#" not in stdout


@pytest.mark.skipif(not _ui_ready(), reason="review UI build (apps/review/dist) not present yet")
def test_review_real_no_project_starts_home_page(cli, isolated_env):
    env = dict(os.environ)
    env["TAKEFORK_DATA_DIR"] = str(isolated_env)
    env.pop("TAKEFORK_SAMPLE_DIR", None)
    env.pop("GEMINI_API_KEY", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "takefork", "review", "--no-open"],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        url = _read_line_with_timeout(proc.stdout, timeout=25).strip()
        assert re.match(r"^http://127\.0\.0\.1:\d+/$", url), url
        base = url.rstrip("/")
        assert "?" not in url and "#" not in url and "token" not in url.lower()
        with urllib.request.urlopen(f"{base}/v1/health", timeout=10) as response:
            assert response.status == 200
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(url, timeout=10) as response:
            assert response.status == 200
            html = response.read().decode("utf-8")
            assert "TakeFork" in html
            assert "takefork-token" in html
        with opener.open(f"{base}/v1/projects", timeout=10) as response:
            assert response.status == 200
            assert json.loads(response.read().decode())["projects"] == []
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                stdout, stderr = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                pytest.fail("review server did not exit after SIGINT")
        else:
            stdout, stderr = proc.communicate(timeout=5)
    assert proc.returncode == 0, stderr
    assert "127.0.0.1" in stderr


def test_review_real_missing_project_exits_two(cli, isolated_env):
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == 2
    assert "does not exist" in result.stderr
    assert "takefork sample" in result.stderr
    assert result.stdout == ""


# ---------------------------------------------------------------------------
# export canonical sample (real FFmpeg + media builders)
# ---------------------------------------------------------------------------


def _ffprobe_json(path: Path) -> dict:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(proc.stdout)


def _decode_ok(path: Path) -> bool:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(path),
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc.returncode == 0


def _markdown_links(text: str) -> list[str]:
    return re.findall(r"\]\(([^)]+)\)", text)


@pytest.mark.skipif(
    not (_media_export_ready() and _media_report_ready()),
    reason="media export/report builders (Agent B) are not available yet",
)
def test_export_real_canonical_sample_end_to_end(cli, isolated_env, tmp_path, monkeypatch):
    seed = cli(["sample", "--project", "sample"])
    assert seed.exit_code == 0, seed.stderr
    source = paths.sample_data_dir() / "recording.mp4"
    source_hash_before = _sha256(source)
    out = tmp_path / "takefork-output"

    # Evidence export without confirmation must refuse and render nothing.
    unconfirmed = cli(
        [
            "export",
            "sample",
            "--demo",
            "--evidence",
            "--report",
            "--out",
            str(out),
        ]
    )
    assert unconfirmed.exit_code == 2
    assert unconfirmed.stdout == ""
    assert "personal data" in unconfirmed.stderr.lower()
    assert "00:03.000" in unconfirmed.stderr and "00:13.000" in unconfirmed.stderr
    assert "--confirm-evidence" in unconfirmed.stderr
    assert not out.exists()

    # Full human export.
    result = cli(
        [
            "export",
            "sample",
            "--demo",
            "--evidence",
            "--report",
            "--confirm-evidence",
            "--out",
            str(out),
        ]
    )
    assert result.exit_code == 0, result.stderr
    assert result.stderr  # warnings/progress on stderr
    assert "personal data" in result.stderr.lower()
    expected = ["demo.mp4", "evidence/attempt-a.mp4", "report.md", "manifest.json"]
    for rel in expected:
        assert (out / rel).is_file(), rel
        assert rel in result.stdout
        assert _sha256(out / rel) in result.stdout
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()) == sorted(
        expected
    )
    assert [p for p in out.iterdir() if p.name.startswith(".takefork")] == []

    # Clips decode; expected ranges and silence.
    demo_info = _ffprobe_json(out / "demo.mp4")
    evidence_info = _ffprobe_json(out / "evidence/attempt-a.mp4")
    demo_duration = float(demo_info["format"]["duration"])
    evidence_duration = float(evidence_info["format"]["duration"])
    assert abs(demo_duration - 14.0) <= 0.25
    assert abs(evidence_duration - 10.0) <= 0.25
    for info in (demo_info, evidence_info):
        stream_types = [s["codec_type"] for s in info["streams"]]
        assert stream_types == ["video"], stream_types
        assert info["streams"][0]["codec_name"] == "h264"
    assert _decode_ok(out / "demo.mp4")
    assert _decode_ok(out / "evidence/attempt-a.mp4")

    # Source is read-only / unchanged.
    assert _sha256(source) == source_hash_before

    # Manifest facts, no absolute paths or secrets.
    manifest_text = (out / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert manifest["schema_version"] == 1
    assert manifest["origin"] == "sample_hand_labeled"
    assert manifest["duration_ms"] == 36000
    assert [a["id"] for a in manifest["attempts"]] == ["a", "b"]
    attempt_a = next(a for a in manifest["attempts"] if a["id"] == "a")
    attempt_b = next(a for a in manifest["attempts"] if a["id"] == "b")
    assert (
        attempt_a["start_ms"],
        attempt_a["end_ms"],
        attempt_a["anchor_ms"],
        attempt_a["outcome_ms"],
        attempt_a["outcome"],
    ) == (0, 14000, 8000, 10000, "error")
    assert (
        attempt_b["start_ms"],
        attempt_b["end_ms"],
        attempt_b["anchor_ms"],
        attempt_b["outcome_ms"],
        attempt_b["outcome"],
    ) == (18000, 32000, 26000, 28000, "success")
    assert manifest["pair"] == {"left": "a", "right": "b", "offset_ms": 2000}
    assert manifest["outputs"] == [
        {"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]},
        {"file": "evidence/attempt-a.mp4", "source": "a", "range_ms": [3000, 13000]},
    ]
    assert str(out) not in manifest_text
    assert str(source) not in manifest_text
    assert "GEMINI_API_KEY" not in manifest_text

    # Report template links resolve relative to exported clips.
    report_text = (out / "report.md").read_text(encoding="utf-8")
    assert "Cause unknown" in report_text
    assert "Join the waitlist" in report_text
    assert "A confirmation says I joined" in report_text
    links = _markdown_links(report_text)
    assert "demo.mp4" in links
    assert "evidence/attempt-a.mp4" in links
    for link in links:
        if link.startswith(("http://", "https://", "#")):
            continue
        assert not Path(link).is_absolute()
        assert (out / link).is_file(), link
    assert str(out) not in report_text
    assert str(source) not in report_text

    # JSON export with overwrite updates files and reports hashes.
    json_result = cli(
        [
            "export",
            "sample",
            "--demo",
            "--evidence",
            "--report",
            "--confirm-evidence",
            "--overwrite",
            "--json",
            "--out",
            str(out),
        ]
    )
    assert json_result.exit_code == 0, json_result.stderr
    data = json.loads(json_result.stdout)
    assert json_result.stdout.strip().startswith("{")
    assert "personal data" in json_result.stderr.lower()
    assert data["project_id"] == "sample"
    assert data["revision"] == 0
    assert data["evidence_confirmed"] is True
    assert Path(data["out_dir"]) == out.resolve()
    summary_files = {item["file"]: item for item in data["files"]}
    assert set(summary_files) == set(expected)
    assert summary_files["demo.mp4"]["kind"] == "demo"
    assert summary_files["evidence/attempt-a.mp4"]["kind"] == "evidence"
    assert summary_files["report.md"]["kind"] == "report"
    assert summary_files["manifest.json"]["kind"] == "manifest"
    for rel, item in summary_files.items():
        assert item["sha256"] == _sha256(out / rel)
        assert item["size_bytes"] == (out / rel).stat().st_size

    # No silent overwrite: existing files block a fresh export.
    before_hashes = {rel: _sha256(out / rel) for rel in expected}
    collision = cli(
        [
            "export",
            "sample",
            "--demo",
            "--evidence",
            "--report",
            "--confirm-evidence",
            "--out",
            str(out),
        ]
    )
    assert collision.exit_code == 2
    assert collision.stdout == ""
    assert "Refusing to overwrite" in collision.stderr
    assert "demo.mp4" in collision.stderr
    assert {rel: _sha256(out / rel) for rel in expected} == before_hashes

    # Stale revision is review-needed and changes nothing.
    stale = cli(
        [
            "export",
            "sample",
            "--demo",
            "--overwrite",
            "--revision",
            "99",
            "--out",
            str(out),
        ]
    )
    assert stale.exit_code == 5
    assert "stale" in stale.stderr.lower() or "revision" in stale.stderr.lower()
    assert {rel: _sha256(out / rel) for rel in expected} == before_hashes


@pytest.mark.skipif(
    not (_media_export_ready() and _media_report_ready()),
    reason="media export/report builders (Agent B) are not available yet",
)
def test_export_real_report_only_and_demo_only(cli, isolated_env, tmp_path):
    seed = cli(["sample", "--project", "sample"])
    assert seed.exit_code == 0, seed.stderr

    report_out = tmp_path / "report-only"
    result = cli(["export", "sample", "--report", "--json", "--out", str(report_out)])
    assert result.exit_code == 0, result.stderr
    data = json.loads(result.stdout)
    assert {item["file"] for item in data["files"]} == {"report.md", "manifest.json"}
    assert (report_out / "report.md").is_file()
    manifest = json.loads((report_out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"] == []
    report_text = (report_out / "report.md").read_text(encoding="utf-8")
    for link in _markdown_links(report_text):
        if link.startswith(("http://", "https://", "#")):
            continue
        assert (report_out / link).is_file(), f"broken report link: {link}"
    assert not (report_out / "demo.mp4").exists()
    assert not (report_out / "evidence").exists()

    no_manifest_out = tmp_path / "no-manifest"
    result = cli(
        [
            "export",
            "sample",
            "--report",
            "--no-manifest",
            "--out",
            str(no_manifest_out),
        ]
    )
    assert result.exit_code == 0, result.stderr
    assert (no_manifest_out / "report.md").is_file()
    assert not (no_manifest_out / "manifest.json").exists()

    demo_out = tmp_path / "demo-only"
    result = cli(["export", "sample", "--demo", "--no-manifest", "--json", "--out", str(demo_out)])
    assert result.exit_code == 0, result.stderr
    demo_data = json.loads(result.stdout)
    assert [item["file"] for item in demo_data["files"]] == ["demo.mp4"]
    assert (demo_out / "demo.mp4").is_file()
    assert not (demo_out / "evidence").exists()
    assert not (demo_out / "report.md").exists()
    assert not (demo_out / "manifest.json").exists()
    assert abs(float(_ffprobe_json(demo_out / "demo.mp4")["format"]["duration"]) - 14.0) <= 0.25
