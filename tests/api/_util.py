"""Shared helpers for Agent E's API and service tests (no network, no key)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from takefork.api.server import create_app
from takefork.providers.gemini import GeminiDecisionClient
from takefork.service import TakeForkService

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_SAMPLE = REPO_ROOT / "examples" / "sample"


def sample_available() -> bool:
    root = EXAMPLE_SAMPLE
    required = (
        "recording.mp4",
        "manifest.json",
        "sample_meta.json",
        "fixture_observations.json",
    )
    return all((root / name).is_file() for name in required)


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def make_video(
    destination: Path,
    *,
    duration: float = 3.0,
    width: int = 320,
    height: int = 240,
    fps: int = 15,
    audio: bool = False,
    pattern: str = "testsrc",
) -> Path:
    """Generate a tiny local MP4 with FFmpeg for offline tests."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"{pattern}=size={width}x{height}:rate={fps}:duration={duration}",
    ]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
    if audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [str(destination)]
    proc = subprocess.run(cmd, capture_output=True, timeout=120)
    if proc.returncode != 0 or not destination.is_file():
        raise RuntimeError("ffmpeg test fixture generation failed")
    return destination


def sample_probability(detector: str, pts_ms: int) -> float:
    """Deterministic fake probabilities matching the staged sample timing."""
    if detector == "error":
        return 1.0 if 9200 <= pts_ms <= 13700 else 0.02
    if detector == "success":
        return 1.0 if pts_ms >= 27200 else 0.02
    if detector == "action":
        return 0.99 if (8000 <= pts_ms <= 8300 or 26000 <= pts_ms <= 26500) else 0.1
    if detector == "task_start":
        return 0.95 if (pts_ms < 8000 or 18000 <= pts_ms < 26000) else 0.05
    if detector == "waiting":
        return 0.9 if (8400 <= pts_ms <= 9200 or 26200 <= pts_ms <= 27100) else 0.05
    if detector == "reset":
        return 0.9 if 14000 <= pts_ms <= 17000 else 0.05
    if detector == "clear":
        return 0.95
    return 0.2


def make_transport(
    *,
    probability: Callable[[str, int], float] | None = None,
    calls: list[dict[str, Any]] | None = None,
    delay: float = 0.0,
    status_sequence: list[int] | None = None,
    trailing_status: int | None = None,
    answer_missing: bool = False,
) -> httpx.MockTransport:
    """Fake Gemini Decisions transport. Never touches the network."""
    probability = probability or sample_probability
    lock = threading.Lock()
    counter = {"n": 0}
    statuses = list(status_sequence or [])
    log = calls if calls is not None else []
    captured_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if delay:
            time.sleep(delay)
        body = json.loads(request.content)
        with lock:
            counter["n"] += 1
            index = counter["n"]
            if index - 1 < len(statuses):
                status = statuses[index - 1]
            elif trailing_status is not None:
                status = trailing_status
            else:
                status = 200
            entry = {
                "model": body.get("model"),
                "questions": len(body.get("questions") or {}),
                "images": sum(1 for part in body.get("input", []) if part.get("type") == "image"),
                "texts": [
                    part.get("text", "")
                    for part in body.get("input", [])
                    if part.get("type") == "text"
                ],
                "api_key_header": request.headers.get("x-goog-api-key", ""),
            }
            log.append(entry)
        if status != 200:
            return httpx.Response(status, json={"error": "fake failure body AIzaLEAK1234567890"})
        times: dict[int, int] = {}
        for text in entry["texts"]:
            for match in re.finditer(r"F(\d+) at (\d+) ms", text):
                times[int(match.group(1))] = int(match.group(2))
        answers: dict[str, Any] = {}
        if not answer_missing:
            for key in body.get("questions") or {}:
                match = re.match(r"f(\d+)_([a-z0-9_]+)$", key)
                if not match:
                    continue
                frame_no, detector = int(match.group(1)), match.group(2)
                pts = times.get(frame_no, -1)
                answers[key] = {
                    "noul": float(probability(detector, pts)),
                    "confidence": 0.95,
                }
        return httpx.Response(
            200,
            json={"answers": answers, "usage": {"total_input_tokens": 100}},
        )

    transport = httpx.MockTransport(handler)
    transport.captured_headers = captured_headers  # type: ignore[attr-defined]
    return transport


def make_provider_factory(transport: httpx.MockTransport):
    def factory(api_key: str) -> GeminiDecisionClient:
        return GeminiDecisionClient(api_key, transport=transport)

    return factory


def wait_until(
    predicate: Callable[[], bool], *, timeout: float = 8.0, interval: float = 0.01
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def make_web_dir(root: Path, *, include_assets: bool = True) -> Path:
    web = root / "web"
    assets = web / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (web / "index.html").write_text(
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        "<title>TakeFork review</title>\n"
        '<script type="module" crossorigin src="/assets/index-abc12345.js"></script>\n'
        '<link rel="stylesheet" href="/assets/index-abc12345.css">\n'
        '</head>\n<body><div id="root"></div></body>\n</html>\n',
        encoding="utf-8",
    )
    if include_assets:
        (assets / "index-abc12345.js").write_text("console.log('takefork');\n", encoding="utf-8")
        (assets / "index-abc12345.css").write_text(
            "body{font-family:sans-serif}\n", encoding="utf-8"
        )
        (web / "favicon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8"
        )
    return web


class ApiHarness:
    def __init__(
        self,
        service: TakeForkService,
        *,
        web_dir: Path | None = None,
        port: int = 8765,
        session_token: str | None = None,
    ) -> None:
        self.service = service
        self.port = port
        self.app = create_app(
            service,
            review_web_dir=web_dir,
            port=port,
            session_token=session_token,
        )
        self.token = self.app.state.session_token
        self.base_url = f"http://127.0.0.1:{port}"
        self.client = TestClient(self.app, base_url=self.base_url, raise_server_exceptions=False)
        self.headers = {"X-TakeFork-Token": self.token}
        self.web_dir = web_dir

    def login(self) -> None:
        """Load the SPA shell so the cookie jar has the session cookie."""
        response = self.client.get("/")
        assert response.status_code in (200, 503)

    def close(self) -> None:
        self.client.close()


def parse_sse(text: str) -> list[dict[str, Any]]:
    """Parse SSE text into dicts: {id, event, data}."""
    events: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip("\r")
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith(":"):
            continue
        if line.startswith("id:"):
            current["id"] = int(line.split(":", 1)[1].strip())
        elif line.startswith("event:"):
            current["event"] = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            current["data"] = json.loads(line.split(":", 1)[1].strip())
    if current:
        events.append(current)
    return events


def stream_sse(
    client: TestClient,
    url: str,
    *,
    headers: dict[str, str],
    on_event: Callable[[dict[str, Any]], None] | None = None,
    max_events: int = 1000,
) -> list[dict[str, Any]]:
    """Consume an SSE endpoint until the server closes the stream."""
    events: list[dict[str, Any]] = []
    with client.stream("GET", url, headers=headers) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        current: dict[str, Any] = {}
        for line in response.iter_lines():
            if line == "":
                if current:
                    events.append(current)
                    if on_event:
                        on_event(current)
                    current = {}
                    if len(events) >= max_events:
                        break
                continue
            if line.startswith(":"):
                continue
            if line.startswith("id:"):
                current["id"] = int(line.split(":", 1)[1].strip())
            elif line.startswith("event:"):
                current["event"] = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                current["data"] = json.loads(line.split(":", 1)[1].strip())
    return events


__all__ = [
    "ApiHarness",
    "EXAMPLE_SAMPLE",
    "REPO_ROOT",
    "ffmpeg_available",
    "make_provider_factory",
    "make_transport",
    "make_video",
    "make_web_dir",
    "parse_sse",
    "sample_available",
    "sample_probability",
    "stream_sse",
    "wait_until",
]
