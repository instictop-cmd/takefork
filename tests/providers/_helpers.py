"""Shared helpers for provider contract tests (no network, tiny JPEG bytes)."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx

from takefork.core.detectors import get_default_detectors
from takefork.core.models import DetectorDef
from takefork.providers.gemini import GeminiDecisionClient

# A real 8x8 JPEG generated locally (735 bytes); safe for MockTransport and live tests.
TINY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJBwYGCAsICQoKCgoKBggLDAsKDAkKCgr/"
    "2wBDAQICAgICAgUDAwUKBwYHCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgr/"
    "wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEI"
    "I0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2"
    "t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3"
    "AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImK"
    "kpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD9DP8Aglz/AMEuf+Ha/wDwnP8A"
    "xfP/AITT/hNP7M/5ln+zvsf2P7X/ANPM/mb/ALV/s7dnfdwUUVzYTCYfA4eNChG0Veyu3u79bvdns8QcQZvxTm9XNM0q+0r1OXmlyxjfliorSKjFWjFLRLa71P/Z"
)
TINY_JPEG = base64.b64decode(TINY_JPEG_B64)
assert TINY_JPEG[:2] == b"\xff\xd8"

BASE_URL = "https://mock.takefork.test/v1beta/decisions"
TEST_KEY = "test-key-PLANTED-9f3c7a1e5b2d"
PLANTED_PATH = "/private/planted/sensitive-project/recording.mp4"


def default_detectors() -> list[DetectorDef]:
    return get_default_detectors("Join the waitlist", "Confirmation of joining")


def detector_subset(*ids: str) -> list[DetectorDef]:
    all_detectors = {d.id: d for d in default_detectors()}
    return [all_detectors[item] for item in ids]


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    api_key: str = TEST_KEY,
    base_url: str = BASE_URL,
    model: str = "gemini-decision-2",
    timeout: float = 5.0,
) -> GeminiDecisionClient:
    transport = httpx.MockTransport(handler)
    return GeminiDecisionClient(
        api_key,
        base_url=base_url,
        model=model,
        timeout=timeout,
        transport=transport,
    )


def body_of(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content.decode("utf-8"))


def question_keys(body: Mapping[str, Any]) -> list[str]:
    questions = body.get("questions")
    assert isinstance(questions, Mapping)
    return list(questions.keys())


def ok_json_response(
    body: Mapping[str, Any],
    *,
    probabilities: Mapping[str, float | None] | None = None,
    confidence: float | None = 0.9,
    tokens: int | None = 123,
    extra_answers: Mapping[str, Any] | None = None,
) -> httpx.Response:
    keys = question_keys(body)
    answers: dict[str, Any] = {}
    for key in keys:
        value = None if probabilities is None else probabilities.get(key)
        if value is None:
            value = 0.5
        entry: dict[str, Any] = {"noul": value}
        if confidence is not None:
            entry["confidence"] = confidence
        answers[key] = entry
    if extra_answers:
        answers.update(extra_answers)
    payload: dict[str, Any] = {"answers": answers}
    if tokens is not None:
        payload["usage"] = {"total_input_tokens": tokens}
    return httpx.Response(200, json=payload)


def frame_provider_bytes(
    mapping: Mapping[int, bytes] | None = None,
    default: bytes = TINY_JPEG,
):
    mapping = dict(mapping or {})
    calls: list[tuple[int, int]] = []

    def provider(pts_ms: int, max_width: int) -> bytes:
        calls.append((pts_ms, max_width))
        return mapping.get(pts_ms, default)

    provider.calls = calls  # type: ignore[attr-defined]
    return provider


class SleepRecorder:
    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def make_windows(
    frames_by_window: Sequence[Sequence[int]],
    *,
    step_ms: int = 2000,
    window_ms: int = 6000,
):
    from takefork.providers.pipeline import WindowFrame, WindowSpec

    windows = []
    for idx, pts_list in enumerate(frames_by_window):
        start = idx * step_ms
        windows.append(
            WindowSpec(
                index=idx,
                start_ms=start,
                end_ms=start + window_ms,
                frames=tuple(WindowFrame(pts_ms=pts) for pts in pts_list),
            )
        )
    return windows
