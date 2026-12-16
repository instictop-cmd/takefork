"""Opt-in live Gemini Decisions evaluation test.

Runs ONLY when both ``GEMINI_API_KEY`` is present and ``TAKEFORK_LIVE=1``.
It makes one real outbound HTTPS request to the configured Google endpoint
using a tiny locally generated synthetic JPEG, prints the parsed observations
and usage returned by the provider, and asserts only contract shape (not
accuracy).  It never loads fixture data and never falls back to a fixture.

Run explicitly from the repository root::

    GEMINI_API_KEY=... TAKEFORK_LIVE=1 .venv/bin/pytest -m live tests/live/test_live_gemini.py -s

The suite is skipped by default (including in this build, where no key is
available).  Live accuracy remains UNVERIFIED until this test and the
staged-workflow evaluation in docs/live-evaluation.md are actually run.
"""

from __future__ import annotations

import json
import os

import pytest

from takefork.core.detectors import get_default_detectors
from takefork.providers.errors import ProviderError
from takefork.providers.gemini import GeminiDecisionClient
from takefork.providers.pipeline import WindowFrame, WindowSpec, score_windows

pytestmark = [pytest.mark.live]

_LIVE_ENABLED = bool(os.environ.get("GEMINI_API_KEY")) and os.environ.get("TAKEFORK_LIVE") == "1"


def _tiny_synthetic_jpeg() -> bytes:
    """Generate a small synthetic JPEG (colored rectangle; no real content)."""
    import cv2
    import numpy as np

    image = np.full((64, 96, 3), 245, dtype=np.uint8)
    image[8:56, 8:88] = (235, 245, 247)
    image[16:40, 20:76] = (54, 54, 189)  # BGR vermilion-ish rectangle
    cv2.rectangle(image, (8, 8), (87, 55), (25, 26, 25), 1)
    ok, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    assert ok and buffer is not None
    return bytes(buffer.tobytes())


@pytest.mark.skipif(
    not _LIVE_ENABLED,
    reason="live test requires GEMINI_API_KEY and TAKEFORK_LIVE=1",
)
def test_live_decisions_synthetic_window_round_trip():
    """One real request: checks endpoint shape, parsing and usage reporting."""
    api_key = os.environ["GEMINI_API_KEY"]
    timeout = float(os.environ.get("TAKEFORK_LIVE_TIMEOUT", "60"))
    synthetic_jpeg = _tiny_synthetic_jpeg()

    all_detectors = get_default_detectors(
        task="Join the waitlist on a synthetic test page",
        success_cue="A confirmation message says the test form was accepted",
    )
    detectors = [d for d in all_detectors if d.id in ("success", "error")]
    assert len(detectors) == 2

    window = WindowSpec(
        index=0,
        start_ms=0,
        end_ms=4000,
        frames=(WindowFrame(pts_ms=1000), WindowFrame(pts_ms=3000)),
    )

    def frame_provider(pts_ms: int, max_width: int) -> bytes:
        return synthetic_jpeg

    client = GeminiDecisionClient(api_key, timeout=timeout)
    try:
        result = score_windows(
            [window],
            detectors,
            task="Join the waitlist on a synthetic test page",
            success_cue="A confirmation message says the test form was accepted",
            frame_provider=frame_provider,
            client=client,
            max_requests=1,
            reserve_fraction=0.0,
            concurrency=1,
            run_id="live-pytest-synthetic",
        )
    except ProviderError as exc:
        pytest.fail(f"Live provider call failed ({exc.code}): {exc}")
    finally:
        client.close()

    print("LIVE SYNTHETIC OBSERVATIONS:")
    for observation in result.observations:
        print(
            json.dumps(
                {
                    "pts_ms": observation.pts_ms,
                    "question_id": observation.question_id,
                    "probability": observation.probability,
                    "confidence": observation.confidence,
                    "error": observation.error,
                    "origin": observation.origin.value,
                },
                ensure_ascii=True,
            )
        )
    print("LIVE USAGE:")
    print(json.dumps(result.usage.to_dict(), ensure_ascii=True, sort_keys=True))
    print("LIVE PROVIDER CALLS:")
    for call in result.provider_calls:
        print(json.dumps(call.to_dict(), ensure_ascii=True, sort_keys=True))
    if result.error:
        print(f"LIVE RESULT ERROR: {result.error_code}: {result.error}")

    if result.status != "complete":
        pytest.fail(
            f"Live synthetic window did not complete: status={result.status} "
            f"error={result.error_code}"
        )
    assert len(result.provider_calls) == 1
    call = result.provider_calls[0]
    assert call.status_code == 200
    assert call.outcome == "success"
    assert result.usage.requests == 1
    # Four questions (2 frames x 2 detectors) must each produce an observation.
    assert len(result.observations) == 4
    assert {o.question_id for o in result.observations} == {"success", "error"}
    assert {o.pts_ms for o in result.observations} == {1000, 3000}
    for observation in result.observations:
        assert observation.probability is None or 0.0 <= observation.probability <= 1.0
        assert observation.confidence is None or 0.0 <= observation.confidence <= 1.0
        assert observation.origin.value == "live_gemini"
        if observation.probability is None:
            assert observation.error is not None
    # Usage must be present as a number or explicitly unavailable, never coerced to 0.
    assert result.usage.input_tokens is None or result.usage.input_tokens >= 0
    if result.usage.input_tokens is None:
        assert result.usage.usage_unavailable_count >= 1
