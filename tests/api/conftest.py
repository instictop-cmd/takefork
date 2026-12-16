"""Fixtures for Agent E API and service tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _util import (  # noqa: E402
    ApiHarness,
    ffmpeg_available,
    make_provider_factory,
    make_transport,
    make_video,
    make_web_dir,
)

from takefork import paths  # noqa: E402
from takefork.service import TakeForkService  # noqa: E402


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory) -> Path:
    if not ffmpeg_available():
        pytest.skip("FFmpeg/ffprobe are required for API media tests")
    directory = tmp_path_factory.mktemp("media")
    make_video(directory / "small.mp4", duration=3.0, width=160, height=120, fps=10)
    make_video(
        directory / "medium.mp4",
        duration=20.0,
        width=160,
        height=120,
        fps=10,
        pattern="smptebars",
    )
    make_video(
        directory / "audio.mp4",
        duration=2.0,
        width=160,
        height=120,
        fps=10,
        pattern="smptebars",
        audio=True,
    )
    return directory


@pytest.fixture(scope="session")
def small_video(media_dir: Path) -> Path:
    return media_dir / "small.mp4"


@pytest.fixture(scope="session")
def medium_video(media_dir: Path) -> Path:
    return media_dir / "medium.mp4"


@pytest.fixture(scope="session")
def audio_video(media_dir: Path) -> Path:
    return media_dir / "audio.mp4"


@pytest.fixture
def sample_dir() -> Path:
    return paths.sample_data_dir()


@pytest.fixture
def service(tmp_path) -> TakeForkService:
    return TakeForkService(data_dir=tmp_path / "data")


@pytest.fixture
def service_factory(tmp_path):
    created: list[TakeForkService] = []

    def make(**kwargs) -> TakeForkService:
        kwargs.setdefault("data_dir", tmp_path / f"data-{len(created)}")
        svc = TakeForkService(**kwargs)
        created.append(svc)
        return svc

    yield make


@pytest.fixture
def web_dir(tmp_path) -> Path:
    return make_web_dir(tmp_path)


@pytest.fixture
def harness_factory(tmp_path, web_dir):
    created: list[ApiHarness] = []
    counter = {"port": 8765}

    def make(
        service: TakeForkService, *, web: Path | None = None, token: str | None = None
    ) -> ApiHarness:
        port = counter["port"]
        counter["port"] += 1
        harness = ApiHarness(
            service, web_dir=web if web is not None else web_dir, port=port, session_token=token
        )
        created.append(harness)
        return harness

    yield make
    for harness in created:
        harness.close()


@pytest.fixture
def harness(service, harness_factory) -> ApiHarness:
    h = harness_factory(service)
    h.login()
    return h


@pytest.fixture
def calls() -> list:
    return []


@pytest.fixture
def fake_provider(calls):
    transport = make_transport(calls=calls)
    return make_provider_factory(transport), transport, calls


@pytest.fixture
def slow_provider(calls):
    transport = make_transport(calls=calls, delay=0.2, probability=lambda det, pts: 0.5)
    return make_provider_factory(transport), transport, calls
